"""Record and read Polytoken restore labels; never report pane status."""
import json
import os
from pathlib import Path
import re
import subprocess


def session_id(value):
    if not re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._-]*", value):
        raise ValueError("invalid Polytoken session ID")
    return value


def label_environment(original, sessions):
    terminal = original["HC_TERMINAL_ID"]
    launcher = Path(__file__).resolve().parents[1] / "bin" / "polytoken-herdr"
    return dict(original, HERDR_ENV="1", HERDR_PANE_ID=terminal,
                HERDR_BIN_PATH=str(launcher), POLYTOKEN_HERDR_REPORTER="labels-only",
                POLYTOKEN_HERDR_SESSIONS_DIR=sessions or "")


def callback(arguments):
    terminal = os.environ.get("HC_TERMINAL_ID")
    if (not terminal or os.environ.get("HERDR_PANE_ID") != terminal
            or os.environ.get("POLYTOKEN_HERDR_REPORTER") not in {"labels-only", "1"}):
        raise ValueError("restore labels require a bound polytoken-herdr terminal")
    if arguments[:1] != ["report-agent"]:
        return
    fields = arguments[1:]
    if "--" in fields:
        fields = fields[:fields.index("--")]
    flag = "--agent-session-id"
    if flag not in fields:
        return
    index = fields.index(flag) + 1
    if index == len(fields):
        raise ValueError("missing Polytoken session ID")
    identifier = session_id(fields[index])
    subprocess.run(["hc", "label", terminal, "polytoken.session=" + identifier,
                    "polytoken.sessions_dir=" + os.environ.get("POLYTOKEN_HERDR_SESSIONS_DIR", "")],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=1, check=True)


def restore_labels():
    terminal = os.environ.get("HC_TERMINAL_ID")
    if not terminal:
        raise ValueError("restore requires an hc terminal")
    record = subprocess.run(["hc", "get", "--json", terminal], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=5, check=True)
    document = json.loads(record.stdout)
    labels = document.get("labels") if isinstance(document, dict) else None
    if not isinstance(labels, dict) or not isinstance(labels.get("polytoken.session"), str):
        raise ValueError("missing Polytoken session label")
    identifier = session_id(labels["polytoken.session"])
    directory = labels.get("polytoken.sessions_dir", "")
    if not isinstance(directory, str) or "\0" in directory or (directory and not Path(directory).is_absolute()):
        raise ValueError("invalid Polytoken sessions directory label")
    return identifier, directory or None
