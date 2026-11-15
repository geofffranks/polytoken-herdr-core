"""Explicit configuration and hc-managed launch commands."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from .appconfig import app_home, default_launcher, install_app, remove_app
from .config import global_directory, prepare, prepare_global, remove_global
from .launcher import launch_command, launch_selection, run, run_attach
from .reporter import callback, restore_labels
from .view import close_view, start_terminal, view_terminal


def main():
    if sys.argv[1:2] == ["hook"]:
        return 0
    if sys.argv[1:2] == ["pane"]:
        try:
            return callback(sys.argv[2:])
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"polytoken-herdr callback: {error}", file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("prepare", help="Create a config directory or remove obsolete project hooks")
    setup.add_argument("directory", nargs="?")
    setup.add_argument("--global", dest="global_config", action="store_true",
                       help="Remove obsolete global adapter hooks, preserving other entries")
    teardown = commands.add_parser("remove", help="Remove this adapter's hooks from the user configuration")
    teardown.add_argument("--global", dest="global_config", action="store_true",
                          help="Remove the adapter's global hook entries, keeping other entries")
    for name, help_text in (
        ("install-app", "Add the Polytoken program entry and icon to the Herdr app home"),
        ("remove-app", "Remove the adapter's program entry and icon from the Herdr app home"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--home", help="Herdr app home (default: $HERDR_APP_HOME or ~/.config/herdr-app)")
    commands.add_parser("restore", help="Resume the session recorded on this hc terminal")
    for name in ("launch", "run"):
        command = commands.add_parser(name)
        location = command.add_mutually_exclusive_group(required=True)
        location.add_argument("--config")
        location.add_argument("--global", dest="global_config", action="store_true")
        command.add_argument("--model")
        command.add_argument("--prompt")
        command.add_argument("--facet", help="Startup facet for a new session")
        command.add_argument("--storage", choices=("disposable", "native", "explicit"),
                             help="Override the configured storage mode for this session")
        command.add_argument("--sessions-dir", help="Use a caller-owned native registry; it will not be reaped")
        command.add_argument("--launch-config", help="Explicit operator launch.json path for this child")
        if name in ("run", "start"):
            command.add_argument("--reap-owned-on-exit", action="store_true",
                                 help="Stop the associated daemon when this terminal is terminated; normal detach keeps it running")
        if name == "launch":
            command.add_argument("--name", required=True)
            command.add_argument("--cwd", default=".")
        else:
            command.add_argument("--continue", dest="resume", metavar="SESSION_ID",
                                 help="Resume a stored Polytoken session; --model and --prompt are ignored")
    attach = commands.add_parser("attach", help="Strictly attach one exact live session (never resumes)")
    attach.add_argument("--session", required=True)
    attach.add_argument("--sessions-dir", help="Exact registry of the live session")
    location = attach.add_mutually_exclusive_group()
    location.add_argument("--config")
    location.add_argument("--global", dest="global_config", action="store_true")
    attach.add_argument("--launch-config")
    view = commands.add_parser("view", help="Open or reuse a background hc view of one exact live session")
    view.add_argument("--session", required=True, help="Exact live Polytoken session ID")
    view.add_argument("--sessions-dir", help="Exact registry of the live session")
    location = view.add_mutually_exclusive_group()
    location.add_argument("--config")
    location.add_argument("--global", dest="global_config", action="store_true")
    view.add_argument("--launch-config")
    view.add_argument("--name", help="Terminal name (default: derived from the session and registry)")
    view.add_argument("--cwd", default=".")
    view.add_argument("--wait-ready", type=float, metavar="SECONDS",
                      help="Also wait for attached reporter readiness before returning")
    view.add_argument("--json", action="store_true", help="Print the result document as JSON")
    start = commands.add_parser("start", help="Launch a new session in a background hc terminal")
    location = start.add_mutually_exclusive_group(required=True)
    location.add_argument("--config")
    location.add_argument("--global", dest="global_config", action="store_true")
    start.add_argument("--model")
    start.add_argument("--prompt")
    start.add_argument("--facet")
    start.add_argument("--continue", dest="resume", metavar="SESSION_ID",
                       help="Resume one exact stored session in the background terminal")
    start.add_argument("--reap-owned-on-exit", action="store_true",
                       help="Stop the associated daemon when this terminal is terminated; normal detach keeps it running")
    start.add_argument("--storage", choices=("disposable", "native", "explicit"))
    start.add_argument("--sessions-dir")
    start.add_argument("--launch-config")
    start.add_argument("--name")
    start.add_argument("--cwd", default=".")
    start.add_argument("--label", action="append", default=[], metavar="K=V",
                       help="Extra hc terminal label (repeatable)")
    start.add_argument("--wait-ready", type=float, metavar="SECONDS")
    start.add_argument("--json", action="store_true")
    close = commands.add_parser("view-close", help="End one view terminal without touching its daemon")
    close.add_argument("--terminal", required=True, help="hc terminal address or name")
    close.add_argument("--session", help="Refuse unless this exact session label is present")
    close.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            if args.global_config:
                if args.directory:
                    parser.error("prepare --global does not accept a directory; use XDG_CONFIG_HOME")
                prepare_global(global_directory())
            else:
                if not args.directory:
                    parser.error("prepare requires a directory or --global")
                prepare(args.directory)
            return 0
        if args.command == "remove":
            if not args.global_config:
                parser.error("remove requires --global")
            directory = global_directory()
            removed = remove_global(directory)
            print(f"polytoken-herdr: removed {removed} adapter hook(s) from {directory / 'hooks.json'}"
                  if removed else "polytoken-herdr: no adapter hooks found")
            return 0
        if args.command in ("install-app", "remove-app"):
            home = Path(args.home) if args.home else app_home()
            if args.command == "install-app":
                changed = install_app(home, default_launcher())
                print(f"polytoken-herdr: {'updated' if changed else 'already present'}: {home / 'programs.json'}")
            else:
                entry = remove_app(home)
                print(f"polytoken-herdr: removed the Polytoken entry from {home / 'programs.json'}"
                      if entry is not None else "polytoken-herdr: no Polytoken entry found")
            return 0
        if args.command == "restore":
            identifier, sessions = restore_labels()
            return run(None, None, None, identifier, sessions)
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
                                     args.launch_config, args.name, args.cwd,
                                     args.wait_ready)
        elif args.command == "start":
            document = start_terminal(args.cwd, args.config, args.model, args.prompt,
                                      args.storage, args.sessions_dir, args.launch_config,
                                      args.name, args.label, args.wait_ready,
                                      args.resume, args.facet,
                                      reap_owned_on_exit=args.reap_owned_on_exit)
        else:
            record, ended = close_view(args.terminal, args.session)
            if args.json:
                record = dict(record, ended=ended)
                print(json.dumps(record))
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


if __name__ == "__main__":
    raise SystemExit(main())
