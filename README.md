# polytoken-herdr-core

<img src="assets/polytoken.webp" alt="Polytoken icon" width="88">

Recent Polytoken releases have made most of this project obsolete. Polytoken 0.9.9 and later report status directly to Herdr desktop via [OSC 7501](https://docs.polytoken.dev/using-polytoken/tui-orchestrators/); 0.9.11 improves reporting when attaching to a turn already in progress. If you only want status, run `polytoken` directly. No plugin or hooks are needed.

This repo now keeps the **Herdr menu icon**, **disposable-session cleanup**, and **same-terminal restore**. The old status bridge and optional Polytoken panel are gone.

## Install or upgrade

With Python 3 on macOS or Linux and `polytoken` and `hc` on PATH, run `./install.sh` from this checkout. It installs the icon and launcher, updates the Herdr desktop menu entry, and removes the old panel and skill symlinks if they point to this checkout. It does not modify Polytoken hooks or restart Herdr. To remove the menu entry, icon, and launcher, run `./uninstall.sh`.

## Sessions

- **Polytoken** in the Herdr menu starts a normal session. The launcher records the session ID and registry on the terminal; Polytoken itself reports status.
- **`polytoken-herdr disposable`** starts a new session in a private registry, reaps that registry on exit, then deletes it. If reap fails, the directory is retained and its path is printed. The default registry is never reaped.
- **`polytoken-herdr restore`** runs in the same Herdr terminal and resumes the session recorded in its labels. It cannot recover disposable history after cleanup. For ordinary sessions in any terminal, use Polytoken's own `polytoken continue` picker.
