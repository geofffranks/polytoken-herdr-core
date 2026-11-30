# polytoken-herdr-core

<img src="assets/polytoken.png" alt="Polytoken icon" width="88">

Recent Polytoken releases report status directly to Herdr desktop via [OSC 7501](https://docs.polytoken.dev/using-polytoken/tui-orchestrators/). If you only want status, run `polytoken` directly. No plugin or hooks are needed.

This repo keeps the **Herdr menu icon**, **disposable-session cleanup**, **same-terminal restore**, and optional **retained storage and live-session views**.

## Install or upgrade

With Python 3 on macOS or Linux and `polytoken` and `hc` on PATH, run `./install.sh` from this checkout. It installs the icon and launcher and updates the Herdr desktop menu entry. It does not modify Polytoken hooks or restart Herdr. To remove the menu entry, icon, and launcher, run `./uninstall.sh`.

## Sessions

- **Polytoken** in the Herdr menu starts a normal session. The launcher records its session ID and registry on the terminal; Polytoken itself reports status.
- **`polytoken-herdr disposable`** starts a session in a private registry, reaps it on exit, then deletes it. If reap fails, the directory is retained and its path is printed. The default registry is never reaped.
- **`polytoken-herdr restore`** resumes the session recorded in the current Herdr terminal's labels. It cannot recover disposable history after cleanup. For ordinary sessions in any terminal, use Polytoken's own `polytoken continue` picker.
- **Optional retained storage** can keep new sessions in Polytoken's native history or a caller-owned registry. Configure it in `~/.config/polytoken-herdr/launch.json`; see [the usage guide](docs/usage.md).
- **Live-session views** attach an existing running Polytoken session to a Herdr terminal without creating or resuming a session. See [the usage guide](docs/usage.md).

## Run from a terminal

```sh
polytoken-herdr run --global
polytoken-herdr run --global --continue SESSION_ID
polytoken-herdr launch --global --name worker --cwd /absolute/project
```

`run` uses the current terminal; `launch` creates a separate `hc` terminal. In the Herdr app, terminal controls are managed automatically. You still decide any agreement, permission, or question.

For storage modes, live-session views, and restore behavior, see [the usage guide](docs/usage.md).
