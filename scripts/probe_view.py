#!/usr/bin/env python3
"""Exercise strict attach views against an owned private core and daemon.

Creates a headless daemon (`polytoken new --no-attach`, the automation surface),
opens an adapter view terminal for its exact session, and verifies the required
lifecycle: attachment through real reporter evidence, working/idle/blocked
transitions through the attached view, close of a genuinely attached view
preserving its daemon, same-project session isolation and reuse, an exact
daemon stop retiring only its own view, a stop racing view creation, and a
stopped session never being resumed by a view.

With a fresh profile the first-run agreement blocks attachment; the probe then
reports a barrier and never answers it. `--interactive` attaches a human to
decide the agreement in the opened view; the decision is retained by the
profile in place and later runs need no human.
"""
# pattern: Imperative Shell
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mock_provider import Provider
from probe_capture import Capture
from probe_cleanup import shutdown_registry, shutdown_session, cleanup_actions
from probe_profile import prepare_profile
from probe_reporter import unchanged_default
from polytoken_herdr.launcher import wait_for_tui

ENTRY = str(ROOT / "polytoken_herdr" / "entry.py")
READY_SECONDS = "30"
HUMAN_STATE = {"app": "polytoken", "state": "working"}


def announce(text: str) -> None:
    """Print human instructions to stderr so a TUI cannot hide them."""
    print(text, file=sys.stderr, flush=True)


def strict_environment(session, root, home):
    env = {key: value for key, value in os.environ.items()
           if key in ("PATH", "LANG", "SHELL", "TMPDIR")}
    env.update(HOME=str(home), HC_SESSION=session, HC_SOCKET=str(root / "core.sock"),
               TERM="xterm-256color")
    for kind in ("CONFIG", "DATA", "CACHE", "STATE", "RUNTIME"):
        path = (root if kind == "RUNTIME" else home) / kind.lower()
        path.mkdir(mode=0o700, exist_ok=True)
        env[f"XDG_{kind}_HOME" if kind != "RUNTIME" else "XDG_RUNTIME_DIR"] = str(path)
    return env


def default_capture_dir():
    base = os.environ.get("POLYTOKEN_DELIVERY_SCRATCH_DIR")
    if base:
        return str(Path(base) / "probe-recovery")
    return None


def probe() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="New or probe-marked private profile retaining human choices")
    parser.add_argument("--interactive", action="store_true",
                        help="Attach a human to decide a first-run agreement in the opened view")
    parser.add_argument("--capture-dir", type=Path, help="Append-only evidence directory "
                        f"(default: {default_capture_dir() or 'a private /tmp directory'})")
    args = parser.parse_args()
    if args.interactive and not sys.stdin.isatty():
        parser.error("--interactive requires a human terminal")
    with unchanged_default(), tempfile.TemporaryDirectory(prefix="phv-", dir="/tmp") as directory:
        root = Path(directory)
        home = prepare_profile(args.profile) if args.profile else root / "home"
        home.mkdir(exist_ok=True)
        session = "phc-view-" + uuid.uuid4().hex[:12]
        capture = Capture(session, args.capture_dir or default_capture_dir())
        env = strict_environment(session, root, home)
        registry = (root / "sessions").resolve()
        registry.mkdir()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        config_dir = Path(env["XDG_CONFIG_HOME"]) / "polytoken"
        config_dir.mkdir(exist_ok=True)
        config = json.loads((ROOT / "tests/fixtures/polytoken/config.json").read_text())
        config["updates"] = {"automatic_check": False}
        config["providers"]["local-probe"]["url"] = f"http://127.0.0.1:{server.server_port}/v1"
        (config_dir / "config.json").write_text(json.dumps(config))
        owned = set()
        started = False

        def hc(*arguments, check=True, timeout=30):
            if not env.get("HC_SESSION", "").startswith("phc-view-"):
                raise RuntimeError("lost private hc session binding")
            if arguments[0] in ("kill", "rm") and (not arguments[1:] or arguments[1] not in owned):
                raise RuntimeError("refusing to drive an unowned terminal")
            return subprocess.run(["hc", *arguments], env=env, cwd=root, text=True,
                                  capture_output=True, timeout=timeout, check=check)

        def adapter(*arguments, timeout=120):
            """Run the adapter CLI against this probe's private core only."""
            if not env.get("HC_SESSION", "").startswith("phc-view-"):
                raise RuntimeError("lost private hc session binding")
            return subprocess.run([sys.executable, ENTRY, *arguments], env=env, cwd=root,
                                  text=True, capture_output=True, timeout=timeout, check=False)

        def polytoken(*arguments, timeout=60):
            return subprocess.run(["polytoken", *arguments], env=env, cwd=root, text=True,
                                  capture_output=True, timeout=timeout, check=False)

        def open_view(identifier, extra=()):
            arguments = ["view", "--session", identifier, "--global",
                         "--sessions-dir", str(registry), "--wait-ready", READY_SECONDS,
                         "--json", *extra]
            return json.loads(adapter(*arguments).stdout)

        def live_sessions():
            return polytoken("sessions", "--sessions-dir", str(registry)).stdout

        def observe(terminal, expected, budget=20, required=True):
            """Poll one terminal until its status shows the expected agent state."""
            deadline = time.monotonic() + budget
            last = None
            while time.monotonic() < deadline:
                record = json.loads(hc("get", terminal).stdout)
                last = record.get("status")
                if last == expected:
                    capture.write("observed", terminal=terminal, status=expected)
                    return record
                time.sleep(0.2)
            if required:
                raise AssertionError(f"status {expected} not observed; last={last!r}")
            return None

        def wait_finished(terminal, budget=15):
            """Allow the view's watchdog to retire the terminal after a stop."""
            deadline = time.monotonic() + budget
            while True:
                record = json.loads(hc("get", terminal).stdout)
                if record["state"] != "live":
                    return record
                if time.monotonic() >= deadline:
                    raise AssertionError(f"view {terminal} did not retire; "
                                         f"screen={hc('read', terminal, '--lines', '3').stdout[-200:]!r}")
                time.sleep(0.5)

        try:
            started = True
            hc("server", "start")
            # 1. Headless creation through the documented automation surface.
            created = polytoken("new", "--no-attach", "--sessions-dir", str(registry),
                                "--model", "local-probe", "--prompt", "Reply OK")
            print("new:", created.returncode, created.stdout.strip()[:200], flush=True)
            match = re.search(r"session_id[= ](\S+)", created.stdout)
            assert match, "no session id from --no-attach creation"
            identifier = match.group(1)
            capture.write("created", session=identifier)

            # 2. Background strict-attach view of that exact live session.
            document = open_view(identifier)
            print("view:", json.dumps(document), flush=True)
            capture.write("view", **document)
            assert document["created"] is True, document
            terminal = document["terminal"]
            assert terminal and document["session"] == identifier, document
            assert document["sessions_dir"] == str(registry), document
            owned.add(terminal)
            record = json.loads(hc("get", terminal).stdout)
            assert record["labels"].get("polytoken.session") == identifier, record
            assert record["labels"].get("polytoken.sessions_dir") == str(registry), record
            assert record["labels"].get("polytoken.view.started") == "1", record
            assert document["started"] is True, document

            # 3. Concurrent identical request: reuse, never a duplicate terminal.
            with ThreadPoolExecutor(max_workers=2) as pool:
                retries = list(pool.map(lambda _: adapter("view", "--session", identifier,
                                                          "--global", "--sessions-dir",
                                                          str(registry), "--json"), range(2)))
            documents = [json.loads(result.stdout) for result in retries]
            assert all(item["created"] is False for item in documents), documents
            assert {item["terminal"] for item in documents} == {terminal}, documents
            print("PASS: concurrent retries reused terminal", terminal, flush=True)
            capture.write("reused", terminal=terminal)

            if not document["ready"]:
                screen = hc("read", terminal, "--lines", "12").stdout.lower()
                assert document["wait"] == "timeout" and not document["ready"], document
                print("PASS: creation, started marker and labels are reported without "
                      "claiming attachment (ready=false, wait=timeout)", flush=True)
                if "agree" in screen or "reject" in screen:
                    announce("BARRIER: the attaching TUI shows Polytoken's first-run "
                             "agreement. Only a human may decide it; the probe did not.")
                    if args.interactive:
                        announce("You are about to attach to the probe's view terminal.\n"
                                 "  - Decide the agreement yourself (Accept).\n"
                                 "  - DETACH with Ctrl+backslash (Ctrl+\\) when the TUI is interactive.\n"
                                 "  - Do NOT press Ctrl+C here: it ends the daemon and aborts the checks.")
                        input("Press Enter to open the view terminal... ")
                        wait_for_tui(["hc", "attach", terminal], env)
                        announce("Detached. Waiting briefly for reporter evidence...")
                        deadline = time.monotonic() + 30
                        while time.monotonic() < deadline:
                            record = json.loads(hc("get", terminal).stdout)
                            if record.get("reported") or record.get("status"):
                                break
                            time.sleep(0.5)
                        document = json.loads(hc("get", terminal).stdout)
                if not (record.get("reported") or record.get("status")):
                    capture.write("blocked", reason="agreement barrier")
                    print("BLOCKER: strict-attach view could not be proven attached "
                          "through reporter evidence. Required validations NOT run: "
                          "attached reporter transitions, close of a genuinely attached "
                          "view, exact daemon stop retiring its attached view, stop "
                          "racing view creation, and same-project isolation. Run this "
                          "probe with --profile <new-or-marked-dir> --interactive; no "
                          "acceptance may be copied or synthesized.", flush=True)
                    closed = json.loads(adapter("view-close", "--terminal", terminal,
                                                "--session", identifier, "--json").stdout)
                    assert closed["ended"] is True, closed
                    assert identifier in live_sessions(), "daemon died with the view TUI"
                    print("PASS: closing a started (unproven) view left the daemon live",
                          flush=True)
                    shutdown_registry(root)
                    stopped = open_view(identifier)
                    owned.add(stopped["terminal"])
                    assert stopped["state"] == "finished" and not stopped["ready"], stopped
                    assert identifier not in live_sessions(), "a view resumed the stopped daemon"
                    print("PASS: strict attach of a stopped session failed without "
                          "resuming it", flush=True)
                    return 2
            print("PASS: attachment proven through reporter evidence:",
                  json.dumps(document.get("status") or record.get("status")), flush=True)
            capture.write("attached", status=record.get("status"))

            # 4. Real reporter transitions through the attached view:
            # working -> idle on one turn, then blocked on a provider question.
            # The mock provider completes instantly, so working is caught by
            # polling right after the send; idle is required.
            hc("send", terminal, "Reply OK", "--if", "idle")
            caught_working = observe(terminal, HUMAN_STATE, budget=10,
                                     required=False) is not None
            observe(terminal, {"app": "polytoken", "state": "idle"})
            print(f"PASS: working caught={caught_working}; idle observed through the "
                  "attached view after one real turn", flush=True)
            server.ask_question = True
            hc("send", terminal, "Ask the isolated test question", "--if", "idle")
            observe(terminal, {"app": "polytoken", "state": "blocked"})
            print("PASS: blocked observed through the attached view; the question "
                  "stays pending and is never answered", flush=True)

            # 5. Same-project isolation: a second session in the same project
            # and registry gets its own view; reuse still matches per session.
            created_b = polytoken("new", "--no-attach", "--sessions-dir", str(registry),
                                  "--model", "local-probe")
            match_b = re.search(r"session_id[= ](\S+)", created_b.stdout)
            assert match_b, "no session id for the second same-project daemon"
            identifier_b = match_b.group(1)
            document_b = open_view(identifier_b)
            terminal_b = document_b["terminal"]
            owned.add(terminal_b)
            assert terminal_b != terminal and document_b["created"], document_b
            assert document_b["session"] == identifier_b, document_b
            assert document_b["ready"], document_b
            again = open_view(identifier)
            assert again["terminal"] == terminal and not again["created"], again
            print("PASS: two same-project sessions hold distinct, correctly "
                  "associated view terminals; reuse matched the exact session",
                  flush=True)
            capture.write("isolated", first=terminal, second=terminal_b)

            # 5b. A background start binds its session identity without waiting
            # for a human; an exact view of that identity reuses the terminal.
            started = json.loads(adapter("start", "--global", "--storage", "explicit",
                                         "--sessions-dir", str(registry),
                                         "--model", "local-probe",
                                         "--wait-ready", "20", "--json").stdout)
            owned.add(started["terminal"])
            assert started["created"] and started["sessions_dir"] == str(registry), started
            assert started["session"], "start did not bind a session identity"
            assert started["session"] in live_sessions(), "bound identity is not the live session"
            reuse = open_view(started["session"])
            assert reuse["created"] is False and reuse["terminal"] == started["terminal"], reuse
            print("PASS: background start bound its exact session identity; an exact "
                  "view reused the started terminal", flush=True)
            capture.write("start_binding", session=started["session"],
                          terminal=started["terminal"])

            # 6. Close a genuinely attached view; its daemon must survive and
            # the other session's view must be untouched.
            closed = json.loads(adapter("view-close", "--terminal", terminal,
                                        "--session", identifier, "--json").stdout)
            assert closed["ended"] is True, closed
            assert identifier in live_sessions(), "daemon died with an attached view"
            record_b = json.loads(hc("get", terminal_b).stdout)
            assert record_b["state"] == "live", record_b
            print("PASS: attached view closed without killing the daemon; the other "
                  "session's view stayed live", flush=True)
            capture.write("attached_close", terminal=terminal)

            # 7. Reopen, then an exact daemon stop must retire only its own view.
            document = open_view(identifier)
            terminal = document["terminal"]
            owned.add(terminal)
            assert document["ready"], document
            shutdown_session(root, identifier)
            record = wait_finished(terminal)
            assert identifier not in live_sessions(), "daemon survived exact stop"
            assert identifier_b in live_sessions(), "exact stop hit the wrong daemon"
            record_b = json.loads(hc("get", terminal_b).stdout)
            assert record_b["state"] == "live", record_b
            print("PASS: exact daemon stop retired its own view terminal, left the "
                  "other session's daemon and view live", flush=True)
            capture.write("exact_stop", terminal=terminal)

            # 8. Stop racing view creation on the remaining daemon.
            closed = json.loads(adapter("view-close", "--terminal", terminal_b,
                                        "--session", identifier_b, "--json").stdout)
            assert closed["ended"] is True, closed
            race = subprocess.Popen([sys.executable, ENTRY, "view", "--session", identifier_b,
                                     "--global", "--sessions-dir", str(registry),
                                     "--wait-ready", "10", "--json"],
                                    env=env, cwd=root, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            time.sleep(0.8)
            shutdown_session(root, identifier_b)
            race_out, _ = race.communicate(timeout=60)
            race_document = json.loads(race_out) if race_out.strip() else None
            if race_document:
                owned.add(race_document["terminal"])
                wait_finished(race_document["terminal"])
            assert identifier_b not in live_sessions(), "the stop race resurrected the daemon"
            print("PASS: daemon stop racing view creation left no live session and "
                  "no live view terminal", flush=True)

            # 9. A view request after the stop must fail strictly.
            stopped = open_view(identifier_b)
            owned.add(stopped["terminal"])
            assert stopped["state"] == "finished" and not stopped["ready"], stopped
            assert identifier_b not in live_sessions(), "a view resumed the stopped daemon"
            print("PASS: strict attach of a stopped session failed without resuming it",
                  flush=True)
            capture.write("complete")
            return 0
        finally:
            # cleanup_actions runs the list in order; the HTTP loop stops
            # before the join and a failing step cannot cancel the rest.
            execution = [server.shutdown]
            for terminal in owned:
                execution += [lambda terminal=terminal: hc("kill", terminal, check=False),
                              lambda terminal=terminal: hc("rm", terminal, check=False)]
            execution += [lambda: shutdown_registry(root)]
            if started:
                execution += [lambda: hc("server", "stop")]
            execution += [server.server_close, thread.join]
            try:
                cleanup_actions(execution)
            except Exception as error:
                print("CLEANUP ERROR:", repr(error), file=sys.stderr, flush=True)
                raise
            finally:
                capture.write("cleanup_complete")
                print("Cleanup complete for", session,
                      "— evidence:", capture.path, flush=True)


if __name__ == "__main__":
    raise SystemExit(probe())
