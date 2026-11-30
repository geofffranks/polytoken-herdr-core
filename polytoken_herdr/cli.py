"""Disposable sessions, labeled restore, and the Polytoken icon for Herdr."""
import argparse
from pathlib import Path
import subprocess
import sys

from .appconfig import app_home, install_app, remove_app
from .launcher import disposable, record, restore
from .reporter import callback


def main():
    if sys.argv[1:2] == ["pane"]:
        try:
            callback(sys.argv[2:])
            return 0
        except (OSError, ValueError, subprocess.SubprocessError):
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new", help="Start a normal session and record its restore labels")
    commands.add_parser("disposable", help="Run Polytoken with a temporary session registry")
    commands.add_parser("restore", help="Resume the session labeled on this Herdr terminal")
    for name in ("install-app", "remove-app"):
        commands.add_parser(name).add_argument("--home", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "new":
            return record()
        if args.command == "disposable":
            return disposable()
        if args.command == "restore":
            return restore()
        home = args.home or app_home()
        if args.command == "install-app":
            install_app(home)
        else:
            remove_app(home)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"polytoken-herdr: {error}", file=sys.stderr)
        return 1
