"""Run disposable Polytoken sessions or restore a labeled session."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

from .reporter import label_environment, restore_labels


def disposable():
    root = Path(tempfile.mkdtemp(prefix="ph-", dir="/tmp")).resolve()
    sessions = str(root / "sessions")
    env = dict(os.environ)
    child_env = label_environment(env, sessions) if env.get("HC_TERMINAL_ID") else env
    signals = (signal.SIGTERM, signal.SIGHUP)
    previous = {number: signal.getsignal(number) for number in signals}

    def terminate(number, _frame):
        for item in signals:
            signal.signal(item, signal.SIG_IGN)
        raise SystemExit(128 + number)

    try:
        for number in signals:
            signal.signal(number, terminate)
        with subprocess.Popen(["polytoken", "new", "--sessions-dir", sessions], env=child_env) as child:
            try:
                return child.wait()
            except BaseException:
                try:
                    child.terminate()
                    child.wait(timeout=5)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                raise
    finally:
        for number in signals:
            signal.signal(number, signal.SIG_IGN)
        try:
            try:
                subprocess.run(["polytoken", "reap", "--force", "--sessions-dir", sessions],
                               env=env, stdout=subprocess.DEVNULL, timeout=20, check=True)
            except (OSError, subprocess.SubprocessError) as error:
                raise RuntimeError(f"Daemon cleanup failed; registry retained at {sessions}") from error
            shutil.rmtree(root)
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
    command = ["polytoken", "continue"]
    if sessions is not None:
        if not Path(sessions).exists():
            raise ValueError("the session registry no longer exists")
        command += ["--sessions-dir", sessions]
    command += ["--", identifier]
    os.execvpe(command[0], command, label_environment(os.environ, sessions))
