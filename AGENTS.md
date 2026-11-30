# Working on polytoken-herdr-core

## Project scope

This repository is a small Python standard-library adapter for Polytoken's Herdr integration. Polytoken reports status natively. This project provides a Herdr menu icon, disposable-session cleanup, same-terminal restore, optional retained storage, and live-session views. Do not restore the retired status bridge, plugin/panel, or hook-based setup.

## Safety

Read `hc --skill` before runtime work. Runtime checks must use a unique `HC_SESSION`, private HOME/XDG paths and a private registry; never touch live hooks, the user's core, existing terminals or their daemons. Humans decide first-run agreements and permissions; never synthesize acceptance records or use `hc send --force`. Keep environment credentials out of test output and context. Managed `run` and `attach` launch a direct TUI child, not a PTY proxy; SIGTERM/SIGHUP must stop the child before title restoration or owned cleanup. Reap only a registry this invocation created, never a caller-owned or global registry.

## Commands

Run the unit suite with:

```sh
python3 -m unittest discover -s tests -v
```

The installer and uninstaller are shell scripts. They install or remove only this checkout's launcher and Polytoken entry/icon in the Herdr app configuration. Preserve unrelated programs, match aliases, and user data. The transparent icon source is `assets/polytoken.png`; `polytoken_herdr/appconfig.py` installs it.

## Implementation map

- `polytoken_herdr/launcher.py` owns scoped disposable-session cleanup, caller-owned/native storage selection, exact session attachment, and managed terminal launches.
- `polytoken_herdr/launchconfig.py` parses optional operator storage/environment settings and validates native data-root consistency.
- `polytoken_herdr/view.py` opens or reuses a Herdr terminal for an existing live session; closing a view must not stop that session's daemon.
- `polytoken_herdr/reporter.py` records and validates session/registry terminal labels used by restore.
- `polytoken_herdr/appconfig.py` installs the app menu entry and icon while preserving other program entries.

Keep README.md for concise human-facing project purpose and setup. Put storage, view, attach, and restore details in `docs/usage.md`. Keep user-facing prose free of retired bridge, proxy, hook, and plugin/panel instructions.
