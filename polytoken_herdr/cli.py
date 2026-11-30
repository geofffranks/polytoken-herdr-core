"""Launch Polytoken in Herdr with native status, retained storage and views."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from .appconfig import app_home, install_app, remove_app
from .launcher import (disposable, launch_command, launch_selection, record,
                       restore, run, run_attach)
from .reporter import callback
from .view import close_view, start_terminal, view_terminal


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
    for name in ("launch", "run"):
        command = commands.add_parser(name)
        location = command.add_mutually_exclusive_group(required=True)
        location.add_argument("--config")
        location.add_argument("--global", dest="global_config", action="store_true")
        command.add_argument("--model")
        command.add_argument("--prompt")
        command.add_argument("--facet")
        command.add_argument("--storage", choices=("disposable", "native", "explicit"))
        command.add_argument("--sessions-dir")
        command.add_argument("--launch-config")
        if name == "launch":
            command.add_argument("--name", required=True)
            command.add_argument("--cwd", default=".")
        else:
            command.add_argument("--continue", dest="resume", metavar="SESSION_ID")
            command.add_argument("--reap-owned-on-exit", action="store_true")
    attach = commands.add_parser("attach", help="Strictly attach one exact live session")
    attach.add_argument("--session", required=True)
    attach.add_argument("--sessions-dir")
    location = attach.add_mutually_exclusive_group()
    location.add_argument("--config")
    location.add_argument("--global", dest="global_config", action="store_true")
    attach.add_argument("--launch-config")
    view = commands.add_parser("view", help="Open or reuse a background hc view")
    view.add_argument("--session", required=True)
    view.add_argument("--sessions-dir")
    location = view.add_mutually_exclusive_group()
    location.add_argument("--config")
    location.add_argument("--global", dest="global_config", action="store_true")
    view.add_argument("--launch-config")
    view.add_argument("--name")
    view.add_argument("--cwd", default=".")
    view.add_argument("--wait-ready", type=float, metavar="SECONDS")
    view.add_argument("--json", action="store_true")
    start = commands.add_parser("start", help="Launch a new session in a background hc terminal")
    location = start.add_mutually_exclusive_group(required=True)
    location.add_argument("--config")
    location.add_argument("--global", dest="global_config", action="store_true")
    for flag in ("model", "prompt", "facet", "storage", "sessions-dir", "launch-config", "name"):
        if flag == "storage":
            start.add_argument("--storage", choices=("disposable", "native", "explicit"))
        else:
            start.add_argument("--" + flag)
    start.add_argument("--continue", dest="resume", metavar="SESSION_ID")
    start.add_argument("--reap-owned-on-exit", action="store_true")
    start.add_argument("--cwd", default=".")
    start.add_argument("--label", action="append", default=[], metavar="K=V")
    start.add_argument("--wait-ready", type=float, metavar="SECONDS")
    start.add_argument("--json", action="store_true")
    close = commands.add_parser("view-close", help="End one view terminal without touching its daemon")
    close.add_argument("--terminal", required=True)
    close.add_argument("--session")
    close.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "new":
            return record()
        if args.command == "disposable":
            return disposable()
        if args.command == "restore":
            return restore()
        if args.command in ("install-app", "remove-app"):
            home = args.home or app_home()
            (install_app if args.command == "install-app" else remove_app)(home)
            return 0
        if args.command == "launch":
            mode, directory = launch_selection(args.sessions_dir, args.storage,
                                               launch_config=args.launch_config)
            return subprocess.call(launch_command(args.name, args.cwd, args.config,
                                                  args.model, args.prompt, mode, directory,
                                                  args.launch_config, facet=args.facet))
        if args.command == "run":
            positional = (args.config, args.model, args.prompt, args.resume, args.sessions_dir,
                          args.storage, args.launch_config, args.facet)
            if args.reap_owned_on_exit:
                return run(*positional, reap_owned_on_exit=True)
            return run(*positional)
        if args.command == "attach":
            return run_attach(args.session, args.config, args.sessions_dir, args.launch_config)
        if args.command == "view":
            document = view_terminal(args.session, args.config, args.sessions_dir,
                                     args.launch_config, args.name, args.cwd, args.wait_ready)
        elif args.command == "start":
            document = start_terminal(args.cwd, args.config, args.model, args.prompt,
                                      args.storage, args.sessions_dir, args.launch_config,
                                      args.name, args.label, args.wait_ready,
                                      args.resume, args.facet,
                                      reap_owned_on_exit=args.reap_owned_on_exit)
        else:
            record, ended = close_view(args.terminal, args.session)
            if args.json:
                print(json.dumps(dict(record, ended=ended)))
            else:
                print(f"polytoken-herdr: {'ended' if ended else 'already finished'}: "
                      f"view terminal {record.get('address')}")
            return 0
        if args.json:
            print(json.dumps(document))
        else:
            print(f"polytoken-herdr: {args.command} terminal {document['terminal']} "
                  f"(session {document.get('session')}, "
                  f"{'created' if document['created'] else 'existing'})")
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"polytoken-herdr: {error}", file=sys.stderr)
        return 1
