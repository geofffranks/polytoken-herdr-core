"""Stop only authenticated daemons created in a probe's private session tree."""
# pattern: Imperative Shell
from collections.abc import Callable
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import urllib.error
from urllib.request import Request, ProxyHandler, build_opener


def process_identity(pid: int) -> str | None:
    """Read an immediate process identity without signalling any process group."""
    result = subprocess.run(["ps", "-p", str(pid), "-o", "stat=,lstart=,command="],
                            capture_output=True, text=True, timeout=5, check=False)
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        raise RuntimeError("cannot verify probe daemon identity")
    value = result.stdout.strip()
    return None if not value or value.startswith("Z") else value.split(None, 1)[1]


def wait_exited(pid: int, identity: str, timeout: float) -> bool:
    """Bound the drain wait and treat a changed identity as the old process exiting."""
    deadline = time.monotonic() + timeout
    while process_identity(pid) == identity:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _authenticated_daemon(record, path, root, launch_path, opener):
    """Validate one owned record and return its authenticated HTTP address.

    Returns None when the daemon already exited. A refused connection while
    the recorded process still exists is rechecked after a short grace so a
    daemon shutting itself down is never mistaken for an unauthenticated one.
    """
    pid, port, identifier = record["pid"], record["port"], record["session_id"]
    if (type(pid) is not int or pid <= 1 or type(port) is not int or not 0 < port < 65536
            or identifier != path.parent.name or Path(record["project_path"]).resolve() != root):
        raise ValueError("probe daemon record does not match its private launch")
    identity = process_identity(pid)
    if identity is None:
        return None
    # The unique scratch path must also be present in the process command.
    if str(root) not in identity and launch_path not in identity:
        raise ValueError("probe daemon command does not name its private tree")
    credential = Path(record["credential_file_path"])
    if credential.is_symlink() or not credential.resolve().is_relative_to(root):
        raise ValueError("refusing a credential outside the owned probe tree")
    token = json.loads(credential.read_text())["token"]
    headers = {"Authorization": "Bearer " + token}
    address = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 5
    while True:
        try:
            with opener.open(Request(address + "/health", headers=headers), timeout=5) as response:
                health = json.load(response)
            break
        except urllib.error.URLError as error:
            # A daemon that is shutting itself down refuses connections while
            # its recorded process still exists; only trust that when the
            # process is gone after a bounded grace.
            if process_identity(pid) is None:
                return None
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"owned probe daemon {identifier} refuses /health while its "
                    f"process {pid} still exists") from error
            time.sleep(0.25)
    if health.get("session_id") != identifier or health.get("pid") != pid:
        raise ValueError("authenticated daemon does not match the private record")
    return address, headers, pid, identity


def _terminate(opener, address, headers, pid, identity, timeout):
    """Terminate one authenticated daemon; escalate only its immediate PID."""
    try:
        with opener.open(Request(address + "/terminate", data=b"", headers=headers,
                                 method="POST"), timeout=5) as response:
            if response.status != 200:
                raise RuntimeError("probe daemon did not accept termination")
    except urllib.error.URLError as error:
        if process_identity(pid) is not None:
            raise RuntimeError(
                "owned probe daemon refused /terminate while its process still "
                "exists") from error
        return
    if wait_exited(pid, identity, timeout):
        return
    for number in (signal.SIGTERM, signal.SIGKILL):
        if process_identity(pid) != identity:
            break
        try:
            os.kill(pid, number)
        except ProcessLookupError:
            break
        if wait_exited(pid, identity, 2):
            break
    else:
        raise RuntimeError("probe daemon did not exit; private registry retained")


def shutdown_registry(root: Path, timeout: float = 10) -> None:
    """Authenticate each owned daemon, terminate it, then verify its disappearance.

    The documented /health and /terminate routes avoid confirmation flags.
    Credential material remains local and is never printed or captured. A
    daemon that already exited (including one ended by its own session) is
    skipped, so cleanup is idempotent.
    """
    launch_path = str(root.absolute())
    root = root.resolve()
    opener = build_opener(ProxyHandler({}))
    paths = sorted((root / "sessions-v1").glob("*/record.json"))
    paths += sorted((root / "sessions").glob("*/record.json"))
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("refusing a registry outside the owned probe tree")
        record = json.loads(path.read_text())
        daemon = _authenticated_daemon(record, path, root, launch_path, opener)
        if daemon is None:
            continue
        _terminate(opener, *daemon, timeout)


def shutdown_session(root: Path, identifier: str, timeout: float = 10) -> None:
    """Terminate exactly one owned daemon by session ID, leaving others live.

    Same record validation and routes as shutdown_registry; the identifier
    must name that session's own record directory.
    """
    launch_path = str(root.absolute())
    root = root.resolve()
    if "/" in identifier or identifier in (".", ".."):
        raise ValueError("invalid probe session identifier")
    opener = build_opener(ProxyHandler({}))
    matches = sorted((root / "sessions-v1").glob(f"{identifier}/record.json"))
    matches += sorted((root / "sessions").glob(f"{identifier}/record.json"))
    if not matches:
        raise ValueError(f"no owned record for probe session {identifier}")
    for path in matches:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("refusing a registry outside the owned probe tree")
        record = json.loads(path.read_text())
        daemon = _authenticated_daemon(record, path, root, launch_path, opener)
        if daemon is not None:
            _terminate(opener, *daemon, timeout)


def cleanup_actions(actions: list[Callable[[], object]]) -> None:
    """Attempt every cleanup action even when earlier ones fail.

    Failures are collected and the first is re-raised afterwards, so one
    broken step can no longer cancel the remaining cleanup.
    """
    numbers = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {number: signal.getsignal(number) for number in numbers}
    failures: list[BaseException] = []
    try:
        for number in numbers:
            signal.signal(number, signal.SIG_IGN)
        for action in actions:
            try:
                action()
            except BaseException as error:  # noqa: BLE001 - reported after the sweep
                failures.append(error)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    if failures:
        raise failures[0]
