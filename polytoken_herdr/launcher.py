"""Launch Polytoken with native status and retained storage and views."""
import json
import os
import re
import signal
import sys
from contextlib import contextmanager
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from urllib.request import ProxyHandler, Request, build_opener

from .reporter import label_environment, restore_labels, session_id
from . import launchconfig


def polytoken_command(config, sessions, model, prompt, resume=None, facet=None):
    """Build native Polytoken argv without splitting caller-supplied operands."""
    command = ["polytoken"]
    if config is not None:
        command += ["--config-dir", str(config)]
    command += ["continue"] if resume is not None else ["new"]
    if sessions is not None:
        command += ["--sessions-dir", str(sessions)]
    if resume is not None:
        return command + ["--", session_id(resume)]
    if facet is not None:
        command += ["--facet", facet]
    if model is not None:
        command += ["--model", model]
    if prompt is not None:
        command += ["--prompt", prompt]
    return command


def entry_argv(subcommand):
    """Absolute interpreter + entrypoint argv for one adapter subcommand."""
    return [sys.executable, str(Path(__file__).with_name("entry.py").resolve()),
            subcommand]


def launch_command(name, cwd, config, model, prompt, mode=None, directory=None,
                   launch_config=None, labels=(), facet=None):
    # Unattended launches must not die with the short-lived launching process
    # or its parent terminal; documented hc lifetime options cover both.
    command = ["hc", "run", "--bg", "--no-parent", "--outlive-parent",
               "--name", name, "--cwd", str(Path(cwd).resolve())]
    for label in labels:
        command += ["--label", label]
    command += entry_argv("run")
    command += ["--global"] if config is None else ["--config", str(Path(config).resolve())]
    if launch_config is not None:
        command += ["--launch-config", str(Path(os.path.expanduser(launch_config)).resolve())]
    if mode is not None:
        command += ["--storage", mode]
    if directory is not None:
        command += ["--sessions-dir", directory]
    if facet is not None:
        command += ["--facet", facet]
    if model is not None:
        command += ["--model", model]
    if prompt is not None:
        command += ["--prompt", prompt]
    return command


def launch_selection(sessions, storage, resume=False, launch_config=None):
    """Resolve and validate storage for a background launch before creating it.

    The resolved selection travels to the child as plain flags; environment
    values never do. The child reads the same configuration and environment
    files locally and re-validates before starting Polytoken.
    """
    settings = launchconfig.load(launch_config)
    mode, directory = launchconfig.resolve_selection(sessions, storage, settings,
                                                     resume=resume)
    effective = launchconfig.merged_environment(settings, dict(os.environ))
    launchconfig.validate_native_roots(mode, effective, dict(os.environ))
    return mode, directory


def cleanup_registry(root, env):
    try:
        subprocess.run(["polytoken", "reap", "--force", "--sessions-dir", str(root / "sessions")],
                       env=env, stdout=subprocess.DEVNULL, timeout=20, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"Daemon cleanup failed; registry retained at {root / 'sessions'}") from error
    shutil.rmtree(root)


def ignore_termination():
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, signal.SIG_IGN)


@contextmanager
def termination_cleanup(on_termination=None, defer=None):
    signals = (signal.SIGTERM, signal.SIGHUP)
    previous = {number: signal.getsignal(number) for number in signals}

    def terminate(number, _frame):
        for item in signals:
            signal.signal(item, signal.SIG_IGN)
        if on_termination is not None:
            on_termination()
        if defer is not None and defer(number):
            return
        raise SystemExit(128 + number)

    try:
        for number in signals:
            signal.signal(number, terminate)
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def create_owned_session(config, sessions, model, prompt, resume, facet, registry, env):
    """Start without attaching, capture the CLI's exact session ID, then return strict attach argv."""
    command = polytoken_command(config, sessions, model, prompt, resume, facet)
    if "--" in command:
        command.insert(command.index("--"), "--no-attach")
    else:
        command.append("--no-attach")
    try:
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=120, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Polytoken could not start the requested session") from error
    matches = re.findall(r"(?m)^\s*session_id=([A-Za-z0-9._][A-Za-z0-9._-]*)\s+port=([0-9]+)\s*$", result.stdout)
    if len(matches) != 1:
        raise RuntimeError("Polytoken did not report one exact session and port; daemon left running")
    identifier, reported_port = matches[0]
    session_id(identifier)
    record = daemon_record(registry, identifier) if registry else None
    if not isinstance(record, dict) or record.get("session_id") != identifier or record.get("port") != int(reported_port):
        raise RuntimeError("Polytoken session identity could not be corroborated; daemon left running")
    ownership = capture_owned_daemon(record, identifier)
    return identifier, attach_command(sessions, config, identifier), ownership


def saved_terminal_title(env):
    """Capture the owning terminal title before the TUI changes it."""
    terminal = env.get("HC_TERMINAL_ID")
    if not terminal:
        return None
    try:
        record = subprocess.run(["hc", "get", terminal, "--json"], env=env,
                                capture_output=True, text=True, timeout=1, check=True)
        title = json.loads(record.stdout).get("title")
        if isinstance(title, str):
            return "".join(c for c in title[:4096] if ord(c) >= 32 and not 127 <= ord(c) <= 159)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def restore_terminal_title(title):
    if title is not None:
        try:
            with open("/dev/tty", "wb", buffering=0) as terminal:
                terminal.write(("\x1b]0;" + title + "\x1b\\").encode())
        except (OSError, ValueError):
            pass


def wait_for_tui(command, env, supervise=None, after_exit=None):
    title = saved_terminal_title(env)
    child = None
    stop = None
    watcher = None
    normal_exit = False
    try:
        child = subprocess.Popen(command, env=env)
        stop = threading.Event()
        if supervise is not None:
            watcher = threading.Thread(target=supervise, args=(child, stop), daemon=True)
            watcher.start()
        result = child.wait()
        normal_exit = True
        return result
    except BaseException:
        if child is not None:
            try:
                child.terminate()
            except ProcessLookupError:
                pass
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        raise
    finally:
        if stop is not None:
            stop.set()
        if watcher is not None:
            watcher.join(timeout=2)
        try:
            if normal_exit and after_exit is not None:
                after_exit()
        finally:
            restore_terminal_title(title)


def run(config, model, prompt, resume=None, sessions=None, storage=None,
        launch_config=None, facet=None, reap_owned_on_exit=False):
    state = {"terminated": False, "starting": False, "signal": None}
    def mark_terminated():
        state["terminated"] = True
    def defer_start(number):
        if state["starting"]:
            state["signal"] = number
            return True
        return False
    with termination_cleanup(mark_terminated, defer_start):
        return _run(config, model, prompt, resume, sessions, storage, launch_config,
                    facet, reap_owned_on_exit, state)


def _run(config, model, prompt, resume, sessions, storage, launch_config, facet,
         reap_owned_on_exit, state):
    if resume is not None:
        session_id(resume)
    # Manual sessions preserve native history and stop their associated daemon
    # on terminal termination. Normal TUI exit retains native quit/detach behavior.
    if not os.environ.get("HC_TERMINAL_ID"):
        if not reap_owned_on_exit:
            settings = launchconfig.load(launch_config)
            mode, directory = launchconfig.resolve_selection(
                sessions, storage, settings, resume=sessions is None and resume is not None)
            effective = launchconfig.merged_environment(settings, dict(os.environ))
            launchconfig.validate_native_roots(mode, effective, dict(os.environ))
            if mode == "disposable":
                root = Path(tempfile.mkdtemp(prefix="ph-", dir="/tmp"))
                directory = str(root / "sessions")
                try:
                    return wait_for_tui(polytoken_command(config, directory, model, prompt, resume, facet),
                                        effective)
                finally:
                    ignore_termination()
                    cleanup_registry(root, effective)
            return wait_for_tui(polytoken_command(config, directory, model, prompt, resume, facet),
                                effective)
        settings = launchconfig.load(launch_config)
        mode, directory = launchconfig.resolve_selection(
            sessions, storage, settings, resume=sessions is None and resume is not None)
        if mode == "disposable":
            mode, directory = launchconfig.resolve_selection(
                sessions, "native", settings, resume=resume is not None)
        effective = launchconfig.merged_environment(settings, dict(os.environ))
        launchconfig.validate_native_roots(mode, effective, dict(os.environ))
        registry = directory or (launchconfig.native_registry(effective) if mode == "native" else None)
        if not registry:
            raise ValueError("owned-session cleanup requires a pinned session registry")
        owned_daemon = None
        try:
            state["starting"] = True
            identifier, attach, owned_daemon = create_owned_session(
                config, directory, model, prompt, resume, facet, registry, effective)
            state["starting"] = False
            if state["terminated"]:
                raise SystemExit(128 + state["signal"])
            return wait_for_tui(attach, effective)
        finally:
            state["starting"] = False
            if state["terminated"]:
                reap_owned_session(owned_daemon)
    settings = launchconfig.load(launch_config)
    mode, sessions = launchconfig.resolve_selection(
        sessions, storage, settings, resume=sessions is None and resume is not None)
    if reap_owned_on_exit and mode == "disposable":
        mode, sessions = launchconfig.resolve_selection(
            sessions, "native", settings, resume=resume is not None)
    effective = launchconfig.merged_environment(settings, dict(os.environ))
    launchconfig.validate_native_roots(mode, effective, dict(os.environ))
    root = None
    if mode == "disposable":
        root = Path(tempfile.mkdtemp(prefix="ph-", dir="/tmp"))
        sessions = str(root / "sessions")
    # Explicit registries (including restore) belong to their original caller.
    # Never reap those registries or the user's default registry.
    registry = sessions
    if registry is None and mode == "native":
        # Polytoken omits the CLI registry in native mode; the derived value
        # records the same root the validated environment selects.
        registry = launchconfig.native_registry(effective)
    env = label_environment(effective, registry)
    ownership = {} if reap_owned_on_exit else None
    command = polytoken_command(config, sessions, model, prompt, resume, facet)
    try:
        mark_terminal(["polytoken.managed=1"])
        if reap_owned_on_exit:
            state["starting"] = True
            identifier, command, owned_daemon = create_owned_session(
                config, sessions, model, prompt, resume, facet, registry or "", env)
            ownership["daemon"] = owned_daemon
            state["starting"] = False
            if state["terminated"]:
                raise SystemExit(128 + state["signal"])
            mark_terminal([f"polytoken.session={identifier}",
                           f"polytoken.sessions_dir={registry or ''}"])
        elif resume is not None:
            mark_terminal([f"polytoken.session={resume}", f"polytoken.sessions_dir={registry or ''}"])
        return wait_for_tui(command, env, supervise=(bind_new_session_identity(registry, ownership)
                            if registry and resume is None and not reap_owned_on_exit else None))
    finally:
        state["starting"] = False
        if reap_owned_on_exit and state["terminated"]:
            reap_owned_session(ownership.get("daemon"))
        if root is not None:
            ignore_termination()
            cleanup_registry(root, env)


def daemon_record(registry, identifier):
    """Locate one session's record in a registry, or None when absent.

    Read-only viewer data: the record is used only for liveness watching.
    """
    for candidate in (Path(registry) / identifier / "record.json",
                      Path(str(registry) + "-v1") / identifier / "record.json"):
        try:
            if candidate.is_symlink():
                return None
            return json.loads(candidate.read_text())
        except (OSError, ValueError):
            continue
    return None


WATCHDOG_SECONDS = 1.0


def daemon_process_gone(record):
    """True only when the recorded daemon process no longer exists.

    Conservative on purpose: an unknown or unreadable record keeps the view,
    so a busy or restarting daemon never loses its viewer.
    """
    pid = record.get("pid") if isinstance(record, dict) else None
    if type(pid) is not int or pid <= 1:
        return False
    try:
        result = subprocess.run(["ps", "-p", str(pid), "-o", "stat="],
                                capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    state = result.stdout.strip()
    return result.returncode != 0 or not state or state.startswith("Z")


def watch_daemon(record, child, stop):
    """Retire the view TUI once its daemon is gone; never touch the daemon.

    The strict-attach TUI outlives a terminated daemon, which would leave a
    live view terminal with frozen agent status. This watcher runs beside the
    direct child, signals only this view's TUI, and exits with the child.
    """
    while not stop.wait(WATCHDOG_SECONDS):
        if daemon_process_gone(record):
            try:
                child.terminate()
            except (ProcessLookupError, OSError):
                pass
            return


def attach_command(sessions, config, identifier):
    """Strict attach argv for one exact live session; never continue or new."""
    command = ["polytoken", "attach"]
    if sessions is not None:
        command += ["--sessions-dir", str(sessions)]
    return command + ["--", identifier]


def mark_terminal(labels):
    """Best-effort creation-side labels on this adapter-owned hc terminal.

    A failed label write never kills the session; it only delays exact
    association until the reporter callback binds the same values.
    """
    terminal = os.environ.get("HC_TERMINAL_ID")
    if not terminal:
        return
    try:
        subprocess.run(["hc", "label", terminal, *labels],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=2, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"polytoken-herdr: terminal label failed: {error}", file=sys.stderr)


def mark_view_started(env):
    """Record, at the terminal, that this view's TUI was asked to attach.

    This is an attempt marker only and never proves attachment: readiness
    requires reporter evidence (view.attachment_ready), and a strict-attach
    failure finishes the terminal instead. The label exists so a caller can
    distinguish "attach attempted" from "terminal created".
    """
    mark_terminal(["polytoken.view.started=1"])


def _process_table():
    """One bounded process listing (pid, ppid, elapsed seconds, command)."""
    result = subprocess.run(["ps", "-axo", "pid=,ppid=,etime=,command="],
                            capture_output=True, text=True, timeout=5, check=False)
    rows = []
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 3)
        if len(fields) == 4 and fields[0].isdigit() and fields[1].isdigit():
            try:
                rows.append((int(fields[0]), int(fields[1]),
                             _elapsed_seconds(fields[2]), fields[3]))
            except ValueError:
                continue
    return rows


def _elapsed_seconds(text):
    """Parse ps etime ([[dd-]hh:]mm:ss) into seconds; raises on unknown shapes."""
    days = 0
    if "-" in text:
        days, text = text.split("-", 1)
        days = int(days)
    parts = [int(part) for part in text.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return days * 86400 + parts[-3] * 3600 + parts[-2] * 60 + parts[-1]


def _descendants(root_pid, rows):
    """PIDs descending from one root in the given snapshot."""
    parents = {pid: ppid for pid, ppid, _, _ in rows}
    descendants = set()
    frontier = [root_pid]
    while frontier:
        current = frontier.pop()
        for pid, ppid in parents.items():
            if ppid == current and pid not in descendants:
                descendants.add(pid)
                frontier.append(pid)
    return descendants


def _candidate_session_ids(commands):
    """Collect --session-id shaped tokens from descendant arguments as hints.

    These are never trusted alone: a prompt may contain daemon-shaped words
    or a fake session id, so every candidate must clear exact registry
    corroboration before any label is written.
    """
    candidates = set()
    for command in commands:
        for match in re.finditer(r"--session-id[ =]([A-Za-z0-9._][A-Za-z0-9._-]*)", command):
            candidates.add(match.group(1))
    return candidates


def _argv_tokens(command):
    return command.split()


def _daemon_matches_record(command, candidate, registry):
    """Conservative token checks that one process may be the session's daemon.

    ps flattens argv into one string, so these token checks cannot promise the
    process's true argv boundary; they are deliberately conservative in the
    no-bind direction: any doubt fails here and the reporter callback remains
    the binding authority. Requires the invocation to start with a `polytoken
    daemon` pair, the exact session id as the --session-id operand, and the
    registry path as the immediate --sessions-dir operand.
    """
    tokens = _argv_tokens(command)
    if len(tokens) < 2 or not tokens[0].endswith("polytoken") or tokens[1] != "daemon":
        return False
    for index, token in enumerate(tokens):
        if token == f"--session-id={candidate}":
            break
        if token == "--session-id" and index + 1 < len(tokens) \
                and tokens[index + 1] == candidate:
            break
    else:
        return False
    real = os.path.realpath(registry)
    for index, token in enumerate(tokens):
        if token == "--sessions-dir" and index + 1 < len(tokens) \
                and tokens[index + 1] in (str(registry), real):
            break
        if token in (f"--sessions-dir={registry}", f"--sessions-dir={real}"):
            break
    else:
        return False
    return True


def _session_id_from_tree(root_pid, rows, registry):
    """Bind the exact session id of this TUI's own daemon, or wait.

    Descendant text is only a hint. A candidate is corroborated only when the
    registry record for that exact session exists, its recorded daemon PID is
    one of the validated descendants of this terminal's own TUI, that PID runs
    an invocation passing the conservative daemon token checks for exactly
    this session and registry, and the daemon did not start before the TUI
    (process start token). Multiple corroborated candidates stay unbound; the
    reporter callback remains the final validating authority.
    """
    by_pid = {pid: (ppid, elapsed, command) for pid, ppid, elapsed, command in rows}
    own = by_pid.get(root_pid)
    if own is None:
        return None
    tui_elapsed = own[1]
    descendants = _descendants(root_pid, rows)
    commands = [by_pid[pid][2] for pid in descendants if pid in by_pid]
    corroborated = []
    for candidate in sorted(_candidate_session_ids(commands)):
        record = daemon_record(registry, candidate)
        if not isinstance(record, dict) or record.get("session_id") != candidate:
            continue
        pid = record.get("pid")
        if type(pid) is not int or pid <= 1 or pid not in descendants:
            continue
        _, elapsed, command = by_pid[pid]
        if not _daemon_matches_record(command, candidate, registry):
            continue
        if type(elapsed) is not int or type(tui_elapsed) is not int \
                or elapsed > tui_elapsed + 2:
            continue
        corroborated.append(candidate)
    return corroborated[0] if len(corroborated) == 1 else None


IDENTITY_BIND_SECONDS = 30.0


def capture_owned_daemon(record, identifier):
    """Capture the original daemon's credential before the session can be resumed."""
    try:
        pid, port = record["pid"], record["port"]
        if type(pid) is not int or pid <= 1 or type(port) is not int or not 0 < port < 65536:
            raise ValueError("invalid daemon record")
        credential = json.loads(Path(record["credential_file_path"]).read_text())
        token = credential["token"]
        if not isinstance(token, str) or not token or not token.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise ValueError("invalid credential")
        return identifier, pid, port, token
    except (KeyError, OSError, ValueError, TypeError):
        raise RuntimeError("Polytoken daemon credential unavailable; daemon left running") from None


def reap_owned_session(ownership):
    """Request shutdown using the original daemon's captured credential, never an ID lookup."""
    if ownership is None:
        return
    identifier, pid, port, token = ownership
    opener = build_opener(ProxyHandler({}))
    address = f"http://127.0.0.1:{port}"
    headers = {"Authorization": "Bearer " + token}
    try:
        with opener.open(Request(address + "/health", headers=headers), timeout=5) as response:
            health = json.load(response)
        if health.get("session_id") != identifier or health.get("pid") != pid:
            raise ValueError("daemon identity changed")
        with opener.open(Request(address + "/terminate", data=b"", headers=headers, method="POST"), timeout=5) as response:
            if response.status != 200:
                raise ValueError("shutdown was not accepted")
    except (OSError, ValueError, TypeError, AttributeError):
        print("polytoken-herdr: owned daemon shutdown could not be confirmed; daemon may remain running", file=sys.stderr)


def bind_new_session_identity(registry, ownership=None):
    """Supervise a managed new-session TUI and bind its exact session labels.

    The binding uses only this adapter's own process tree as the hint surface
    and the registry record as the authority, never a registry scan,
    newest-session or cwd inference, and long before the first reporter
    callback. Ambiguous candidates keep waiting; the callback binds instead.
    """

    def supervise(child, stop):
        deadline = time.monotonic() + IDENTITY_BIND_SECONDS
        while time.monotonic() < deadline and not stop.is_set():
            identifier = _session_id_from_tree(child.pid, _process_table(), registry)
            if identifier is not None:
                if ownership is not None:
                    ownership["session"] = identifier
                mark_terminal([f"polytoken.session={identifier}",
                               f"polytoken.sessions_dir={registry}"])
                return
            stop.wait(0.5)

    return supervise


def run_attach(identifier, config=None, sessions=None, launch_config=None):
    """View one exact live session through a direct TUI child.

    The child owns no registry: there is no creation, no resume, no reap and
    no cleanup, so ending the view cannot affect the daemon. Outside an hc
    terminal this is a plain strict attach with no reporter environment.
    """
    session_id(identifier)
    if not os.environ.get("HC_TERMINAL_ID"):
        with termination_cleanup():
            return wait_for_tui(attach_command(sessions, config, identifier), dict(os.environ))
    settings = launchconfig.load(launch_config)
    effective = launchconfig.merged_environment(settings, dict(os.environ))
    if sessions is not None:
        registry = str(Path(os.path.expanduser(sessions)).resolve())
    else:
        launchconfig.validate_native_roots("native", effective, dict(os.environ))
        registry = launchconfig.native_registry(effective)
    env = label_environment(effective, registry)
    supervisor = None
    if registry is not None:
        record = daemon_record(registry, identifier)
        if record is not None:
            def supervisor(child, stop, record=record):
                watch_daemon(record, child, stop)
    with termination_cleanup():
        mark_view_started(env)
        return wait_for_tui(attach_command(registry if sessions is not None else None,
                                           config, identifier), env, supervise=supervisor)


def disposable():
    root = Path(tempfile.mkdtemp(prefix="ph-", dir="/tmp")).resolve()
    sessions = str(root / "sessions")
    env = dict(os.environ)
    child_env = label_environment(env, sessions) if env.get("HC_TERMINAL_ID") else env
    previous = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        with termination_cleanup():
            return wait_for_tui(["polytoken", "new", "--sessions-dir", sessions], child_env)
    finally:
        ignore_termination()
        try:
            cleanup_registry(root, env)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)


def record():
    """Start a normal session; record its ID when launched inside Herdr."""
    command = ["polytoken", "new"]
    env = label_environment(os.environ, None) if os.environ.get("HC_TERMINAL_ID") else os.environ
    os.execvpe(command[0], command, env)


def restore():
    identifier, sessions = restore_labels()
    if sessions is not None and not Path(sessions).exists():
        raise ValueError("the session registry no longer exists")
    # Re-enter the retained launch path so file-backed environment settings
    # accompany a resumed daemon, while pinning the exact labeled registry.
    return run(None, None, None, identifier, sessions)
