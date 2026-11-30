# Storage and live-session views

The launcher defaults new sessions to a private disposable registry. To retain new sessions or attach a Herdr terminal to an already-running session, use the options below. Polytoken remains responsible for its native session status and lifecycle.

## Retain session history

The optional operator configuration lives at `~/.config/polytoken-herdr/launch.json`. Set `POLYTOKEN_HERDR_LAUNCH_CONFIG` to use another file. It must be a regular file owned by you with owner-only permissions (`0600`). For example:

```json
{
  "storage": {"mode": "native"},
  "environment": {"POLYTOKEN_BRIDGE_ENABLE": "1"},
  "environment_files": ["~/polytoken-herdr/bridge.env"]
}
```

`storage.mode` selects where new sessions are stored:

- `disposable` (default) uses a private temporary registry and removes it after its scoped cleanup.
- `native` leaves registry selection to Polytoken, retaining sessions in its native history. They appear in `polytoken sessions` and can be resumed with Polytoken's normal continue flow.
- `explicit` uses `storage.sessions_dir`, an absolute path or one beginning with `~`. This caller-owned registry is never reaped or deleted by the launcher.

`run` and `launch` accept `--storage disposable|native|explicit` and `--sessions-dir DIRECTORY`; command-line selections override the configuration. A disposable registry and an explicit sessions directory cannot be selected together. Resuming a session uses its existing registry rather than the configured default for new sessions.

The `environment` object contains literal values. `environment_files` are strict dotenv files read as data, never executed or sourced. Files must be regular, owner-only files owned by you. Inherited variables are overridden by environment files in declaration order, then by `environment` values. Adapter-owned variables cannot be overridden. Keep credentials in an owner-only environment file, not in `launch.json`.

Native storage requires the launch and listing environments to select the same Polytoken data root. If Discord connectivity is enabled, configured bridge registry roots must agree with that native root as well. Already-running sessions are not changed by editing the launch configuration; start or resume them through the launcher with the desired environment.

## Open a live-session view

A view attaches a Herdr terminal to an exact session that is already running; it does not create or resume a session. For example:

```sh
polytoken-herdr view --global --session SESSION_ID
```

Use `--config DIRECTORY` instead of `--global` to select a project configuration. `--sessions-dir DIRECTORY` selects the registry containing the session. `--name` and `--cwd` control the new terminal, and `--wait-ready SECONDS` waits for attachment readiness. The command reuses an existing matching view when possible. `--json` returns the terminal, session, registry, creation and readiness fields; `reported` is hc's raw report flag; when waiting, `ready` and `wait="reported"` combine that flag with working/idle/blocked/done/error status on a live terminal. Polytoken versions earlier than 0.9.9 do not emit native OSC 7501 status: without the removed status bridge, a still-live view may return `wait=timeout` and `reported=false` even when its TUI attached. Use `polytoken-herdr view-close --terminal TERMINAL` to end a view terminal without stopping its Polytoken daemon. `polytoken-herdr attach` attaches to one exact live session in the current terminal.

## Restore in the same terminal

`polytoken-herdr restore` resumes the session recorded in the current terminal's labels. It validates the session and registry labels; it does not execute command text from a label. Disposable session history cannot be restored after its private registry is removed. Native and explicit registries remain available under their owners' lifecycle.
