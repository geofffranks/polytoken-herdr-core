"""Strict live-session views and background launches returning terminal identity.

A view attaches one existing, running Polytoken daemon to one hc terminal
through a direct TUI child with native status reporting. A view never creates,
continues, resumes or reaps a daemon: the child runs `polytoken attach` with
an exact session ID, which fails on the documented surface when the daemon is
not running. Terminal identity (hc address and name) is distinct from daemon
session identity, and hc terminal creation is distinct from attached reporter
readiness, which callers observe through the `reported`/`status`/`ready`
fields of the returned document.

Exact session/registry association is recorded as hc labels at terminal
creation (`polytoken.session`, `polytoken.sessions_dir`, `polytoken.view`),
so a concurrent identical request or a retry after a partial creation reuses
the same terminal instead of opening a duplicate view.
"""
# pattern: Imperative Shell (hc process surface); document building is pure
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from . import launchconfig
from .reporter import session_id

VIEW_LABEL = "polytoken.view"
MANAGED_LABEL = "polytoken.managed"
STARTED_LABEL = "polytoken.view.started"
AGENT_STATES = ("working", "idle", "blocked", "done", "error")
POLL_SECONDS = 0.5
HC_TIMEOUT = 30


class HcError(RuntimeError):
    """The hc command is missing, timed out, or reported an error."""


def hc(arguments, timeout=HC_TIMEOUT):
    """Run one bounded hc command; errors never quote credential-bearing data."""
    try:
        record = subprocess.run(["hc", *arguments], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=timeout,
                                check=False)
    except FileNotFoundError as error:
        raise HcError("the hc command is not available") from error
    except subprocess.TimeoutExpired as error:
        raise HcError(f"hc {arguments[0]} did not answer in time") from error
    if record.returncode != 0:
        detail = (record.stderr or record.stdout or "").strip().splitlines()
        raise HcError("hc " + arguments[0] + " failed" +
                      (f": {detail[0]}" if detail else ""))
    return record.stdout


def terminal_record(target):
    """Return one hc terminal's JSON record, or raise HcError."""
    return json.loads(hc(["get", "--json", target]))


def view_name(session, registry):
    """Deterministic hc terminal name for one session/registry pair.

    hc names allow 1-32 characters of a-z 0-9 - _; a digest of the exact pair
    keeps distinct associations distinct and lets a concurrent or retried
    creation converge on the same name.
    """
    sanitized = re.sub(r"[^a-z0-9_-]", "-", session.lower()).strip("-")[:13] or "session"
    digest = hashlib.sha256((session + "\0" + (registry or "")).encode()).hexdigest()[:8]
    return f"polytoken-{sanitized}-{digest}"


def is_ready(record):
    """Status evidence: hc saw an agent report or a recognized agent status.

    Either a truthy ``reported`` flag or one of the pinned agent statuses
    (working, idle, blocked, done, error) is evidence; no status yet, or an
    unrecognized value, never claims readiness. Readiness evidence alone is
    not attachment: ``attachment_ready`` still requires a live terminal, so
    a finished terminal stays not-ready however its evidence persisted.
    """
    if record.get("reported"):
        return True
    return record.get("status") in AGENT_STATES


def attachment_ready(record):
    """Actual attachment evidence on a live terminal; never a heuristic.

    Only native status evidence proves a TUI attach: hc observed an agent
    report or a recognized status on this terminal. A started marker alone,
    an idle TUI without status, or an agreement-pending first run all stay
    unproven and return False.
    """
    if record.get("state") != "live":
        return False
    return is_ready(record)


def wait_ready(target, seconds):
    """Poll one terminal until reporter evidence, an end state, or the timeout.

    The budget elapses without a claim of attachment when a live terminal has
    only the started marker: that state is reported honestly as a timeout for
    the caller to inspect (a first-run agreement is the typical cause).
    """
    deadline = time.monotonic() + max(float(seconds), 0.0)
    while True:
        record = terminal_record(target)
        if record.get("state") != "live" or is_ready(record):
            return record
        if time.monotonic() >= deadline:
            return record
        time.sleep(POLL_SECONDS)


def find_view(session, registry=None, label=VIEW_LABEL):
    """Return the live view terminal record for the exact session, or None.

    Only terminals labeled at creation with this exact session ID (and, when
    known, the exact registry) match; labels are the association of record,
    not newest-session or process-name guesses.
    """
    output = hc(["ls", "--json", "--label", f"polytoken.session={session}",
                 "--label", f"{label}=1"])
    document = json.loads(output) if output.strip() else {}
    for item in document.get("terminals") or []:
        address = item.get("address")
        if not address or item.get("state") != "live":
            continue
        try:
            record = terminal_record(address)
        except HcError:
            continue
        if record.get("state") != "live":
            continue
        if registry and (record.get("labels") or {}).get("polytoken.sessions_dir") != registry:
            continue
        return record
    return None


def identity(record, session, registry, created, waited):
    """Build the public result document; never includes environment values.

    ``started`` means this view's child asked to attach (its marker label);
    ``reported``/``status`` are actual reporter evidence. With a wait budget,
    ``ready`` is reporter evidence only and ``wait`` classifies the outcome:
    ``reported`` (evidence observed), ``finished`` (the terminal ended, e.g. a
    strict attach of a stopped session), or ``timeout`` (live and started but
    unproven — a first-run agreement or a quiet idle agent both look like
    this; inspect the terminal rather than assuming attachment).
    """
    labels = record.get("labels") or {}
    document = {
        "terminal": record.get("address"),
        "name": record.get("name"),
        "session": session or labels.get("polytoken.session"),
        "sessions_dir": registry,
        "created": created,
        "state": record.get("state"),
        "started": bool(labels.get(STARTED_LABEL)),
        "reported": bool(record.get("reported")),
        "status": record.get("status"),
    }
    if waited:
        # Reporter evidence only counts on a live terminal: hc's reported flag
        # persists after a failed attach ends the terminal.
        document["ready"] = attachment_ready(record)
        document["wait"] = ("reported" if document["ready"]
                            else "finished" if record.get("state") != "live"
                            else "timeout")
    return document


def native_selection(launch_config):
    """Resolve the native registry from the caller environment and launch files."""
    settings = launchconfig.load(launch_config)
    effective = launchconfig.merged_environment(settings, dict(os.environ))
    launchconfig.validate_native_roots("native", effective, dict(os.environ))
    return effective, launchconfig.native_registry(effective)


def resolve_registry(sessions_dir, launch_config):
    """Return (registry_or_None, expanded_launch_config_or_None) for a view.

    An explicit registry travels to the child as a flag, so the exact registry
    is pinned regardless of which environment the hc core provides. Without
    one, the native root comes from the caller environment and launch files;
    the child re-validates the same selection in the terminal.
    """
    if sessions_dir is not None:
        if not sessions_dir or "\0" in sessions_dir:
            raise ValueError("invalid sessions directory")
        return str(Path(os.path.expanduser(sessions_dir)).resolve()), launch_config
    _, registry = native_selection(launch_config)
    return registry, launch_config


def view_terminal(session, config=None, sessions_dir=None, launch_config=None,
                  name=None, cwd=".", wait_ready_seconds=None):
    """Attach one live daemon session to a background hc view terminal.

    Reuses an existing matching live view terminal when one exists, including
    after a concurrent identical request won the deterministic terminal name.
    The returned document distinguishes creation (`created`) from attached
    reporter readiness (`reported`/`status`, and `ready` when a wait budget
    was requested).
    """
    session = session_id(session)
    waited = wait_ready_seconds is not None
    registry, launch_config = resolve_registry(sessions_dir, launch_config)
    # The session's own managed terminal is a live representation of it; a
    # view must reuse that terminal instead of opening a second TUI on the
    # same daemon. A dedicated view terminal is preferred when one exists.
    for label in (VIEW_LABEL, MANAGED_LABEL):
        existing = find_view(session, registry, label=label)
        if existing is not None:
            record = (wait_ready(existing["address"], wait_ready_seconds)
                      if waited else existing)
            return identity(record, session, registry, False, waited)
    name = name or view_name(session, registry)
    labels = [f"polytoken.session={session}", f"{VIEW_LABEL}=1"]
    if registry:
        labels.append(f"polytoken.sessions_dir={registry}")
    from .launcher import entry_argv
    child = entry_argv("attach") + ["--session", session]
    if registry:
        # Pin the exact registry in the child; the hc core's environment is
        # not the caller's, so a derived native root must travel as data.
        child += ["--sessions-dir", registry]
    child += ["--global"] if config is None else ["--config", str(Path(config).resolve())]
    if launch_config:
        child += ["--launch-config", str(Path(os.path.expanduser(launch_config)).resolve())]
    command = ["run", "--bg", "--json", "--no-parent", "--outlive-parent",
               "--name", name, "--cwd", str(Path(cwd).resolve())]
    for label in labels:
        command += ["--label", label]
    command += child
    try:
        created = json.loads(hc(command))
    except (HcError, ValueError):
        # A concurrent identical request may have created the terminal first.
        for label in (VIEW_LABEL, MANAGED_LABEL):
            existing = find_view(session, registry, label=label)
            if existing is not None:
                record = (wait_ready(existing["address"], wait_ready_seconds)
                          if waited else existing)
                return identity(record, session, registry, False, waited)
        raise
    address = created.get("address") if isinstance(created, dict) else None
    if not address:
        raise HcError("hc run did not report the created terminal address")
    try:
        record = wait_ready(address, wait_ready_seconds) if waited else terminal_record(address)
        return identity(record, session, registry, True, waited)
    except Exception:
        # A request error after creation must not silently leak a terminal
        # that already failed to attach; a live terminal stays recoverable by
        # an exact-label retry.
        discard_finished_terminal(address)
        raise


def discard_finished_terminal(address):
    """Best-effort removal of a view terminal that already ended.

    Used when a request error follows a successful creation: a finished
    terminal is a failed attach with nothing to lose, while a live terminal
    is left in place for an exact-label retry to reuse.
    """
    try:
        record = terminal_record(address)
        if record.get("state") != "live":
            hc(["rm", address])
    except Exception:
        pass


def close_view(target, session=None):
    """End one view terminal without touching its daemon or any registry.

    Refuses terminals that are not adapter view terminals — including the
    session's own managed terminal, whose TUI belongs to its session — or
    that carry a different session label than requested. An already-finished
    terminal is reported, not killed: a daemon stop race ends the view on its
    own, and a close must never resurrect or reap anything.
    """
    record = terminal_record(target)
    labels = record.get("labels") or {}
    if labels.get(MANAGED_LABEL) and not labels.get(VIEW_LABEL):
        raise ValueError(f"{target} is a managed session terminal; end it through "
                         "its session, not view-close")
    if not labels.get(VIEW_LABEL):
        raise ValueError(f"{target} is not a polytoken-herdr view terminal")
    if session is not None:
        session = session_id(session)
        if labels.get("polytoken.session") != session:
            raise ValueError(f"{target} does not carry the session label for {session}")
    address = record.get("address") or target
    if record.get("state") != "live":
        return record, False
    hc(["kill", address])
    return terminal_record(address), True


def _label_arguments(labels):
    arguments = []
    for label in labels:
        if not isinstance(label, str) or "=" not in label:
            raise ValueError("labels must be key=value strings")
        arguments += ["--label", label]
    return arguments


def start_terminal(cwd=".", config=None, model=None, prompt=None, storage=None,
                   sessions_dir=None, launch_config=None, name=None, labels=(),
                   wait_ready_seconds=None, resume=None, facet=None,
                   reap_owned_on_exit=False):
    """Launch a session in a background hc terminal and return its identity.

    New sessions receive the supported native launch arguments (model, prompt,
    facet, storage, registry); ``resume`` continues one exact stored session
    and never accepts launch-only arguments. Storage selection is resolved and
    validated before the terminal exists. The child receives only flags and
    file-backed configuration, so explicit paths and credential-safe
    environment selection work without a core restart and without secrets in
    argv. A resumed session reuses its existing live managed or view terminal
    instead of resuming twice.
    """
    from .launcher import entry_argv, launch_selection
    waited = wait_ready_seconds is not None
    if resume is not None:
        # An empty or malformed --continue is diagnosed, never treated as a
        # new session; session_id rejects it before any terminal is created.
        resume = session_id(resume)
        if facet is not None:
            raise ValueError("a facet cannot be combined with resuming a stored session")
    mode, directory = launch_selection(sessions_dir, storage, resume=resume is not None,
                                       launch_config=launch_config)
    if reap_owned_on_exit and mode == "disposable":
        mode, directory = launch_selection(sessions_dir, "native", resume=resume is not None,
                                           launch_config=launch_config)
    # Exact registry ownership at creation: native selection is derived here
    # so the terminal carries polytoken.sessions_dir before any callback, and
    # the child re-validates the same root inside the terminal.
    registry_label = directory
    if mode == "native" and directory is None:
        _, registry_label = native_selection(launch_config)
    if resume is not None:
        for label in (MANAGED_LABEL, VIEW_LABEL):
            existing = find_view(resume, registry_label, label=label)
            if existing is not None:
                record = (wait_ready(existing["address"], wait_ready_seconds)
                          if waited else existing)
                return identity(record, resume, registry_label, False, waited)
        # A deterministic name makes two concurrent exact continuations
        # converge: the loser's hc run fails on the taken name and reuses
        # the winner's terminal instead of duplicating the session.
        name = name or view_name(resume, registry_label or "")
    if launch_config:
        launch_config = str(Path(os.path.expanduser(launch_config)).resolve())
    child = entry_argv("run")
    child += ["--global"] if config is None else ["--config", str(Path(config).resolve())]
    if launch_config:
        child += ["--launch-config", launch_config]
    if mode is not None:
        child += ["--storage", mode]
    if directory is not None:
        child += ["--sessions-dir", directory]
    if reap_owned_on_exit:
        child += ["--reap-owned-on-exit"]
    if resume is not None:
        child += ["--continue", resume]
    else:
        # Explicit empty values are forwarded literally; native Polytoken owns
        # their validity, and truthiness would silently drop them.
        if facet is not None:
            child += ["--facet", facet]
        if model is not None:
            child += ["--model", model]
        if prompt is not None:
            child += ["--prompt", prompt]
    command = ["run", "--bg", "--json", "--no-parent", "--outlive-parent",
               "--cwd", str(Path(cwd).resolve())]
    if name:
        command += ["--name", name]
    creation_labels = [f"{MANAGED_LABEL}=1", *labels]
    if resume is not None:
        creation_labels.append(f"polytoken.session={resume}")
    if registry_label:
        creation_labels.append(f"polytoken.sessions_dir={registry_label}")
    command += _label_arguments(creation_labels)
    command += child
    try:
        created = json.loads(hc(command))
    except (HcError, ValueError):
        if resume is not None:
            # The concurrent winner created the terminal between the first
            # lookup and this creation; converge on it instead of failing.
            for label in (MANAGED_LABEL, VIEW_LABEL):
                existing = find_view(resume, registry_label, label=label)
                if existing is not None:
                    record = (wait_ready(existing["address"], wait_ready_seconds)
                              if waited else existing)
                    return identity(record, resume, registry_label, False, waited)
        raise
    address = created.get("address") if isinstance(created, dict) else None
    if not address:
        raise HcError("hc run did not report the created terminal address")
    try:
        record = wait_ready(address, wait_ready_seconds) if waited else terminal_record(address)
        return identity(record, resume or None, registry_label, True, waited)
    except Exception:
        discard_finished_terminal(address)
        raise
