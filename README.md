<div align="center">

<img src="packaging/winclip.svg" width="96" alt="WinClip icon">

# WinClip

**Windows-style clipboard history for Linux.** Press <kbd>Super</kbd> + <kbd>V</kbd>, pick anything you copied, and it's pasted.

![Linux](https://img.shields.io/badge/Linux-GTK3-4a86cf?logo=linux&logoColor=white)
![Python](https://img.shields.io/badge/Python-3-3776ab?logo=python&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-22c55e)

<img src="docs/screenshots/history-dark.png" width="400" alt="WinClip clipboard history, dark theme">
&nbsp;&nbsp;
<img src="docs/screenshots/history-light.png" width="400" alt="WinClip clipboard history, light theme">

</div>

---

## ✨ Features

| | |
|---|---|
| 📋 **Text and image history** | Everything you copy is kept, even after a reboot |
| 📌 **Pinning** | Pinned items survive *Clear all* and history trimming |
| 🔎 **Search and tabs** | Filter by **All / Text / Links / Images / Pinned**, each with a live count |
| ⚡ **Auto-paste** | Picks the item *and* pastes it into the app you were in |
| 🛠 **Per-item actions** | Paste as plain text, paste in a terminal, edit, change case, trim, join lines, open link |
| 🔒 **Password-safe** | Skips secrets copied from password managers such as KeePassXC |
| 🎨 **Smart previews** | Colour swatches for `#hex` codes, thumbnails for images, link badges |
| 🌗 **Follows your theme** | Dark and light, matching the system setting |
| 🧭 **Tray icon** | Pause recording, toggle auto-paste and clear history from the panel |

<div align="center">
<img src="docs/screenshots/pinned-light.png" width="400" alt="Pinned items tab">
&nbsp;&nbsp;
<img src="docs/screenshots/pinned-dark.png" width="400" alt="Pinned items tab, dark theme">
<br><sub>The <b>Pinned</b> tab keeps your everyday snippets one keystroke away.</sub>
</div>

## 🚀 Install

```sh
git clone https://github.com/Harivignesh-33/win-clip.git
cd win-clip
./install.sh                 # per-user install, binds Super+V
sudo ./enable-autopaste.sh   # optional: lets WinClip paste for you
```

Needs Python 3 with GTK 3 bindings (`python3-gi`, preinstalled on Ubuntu/GNOME).
For the tray icon also install `gir1.2-ayatanaappindicator3-0.1`.

**Prefer a package?** Run `./build-deb.sh`, then install the `.deb` from `dist/`.

## ⌨️ Keyboard

| Key | Action |
|---|---|
| <kbd>Super</kbd> + <kbd>V</kbd> | Open / close WinClip |
| <kbd>↑</kbd> <kbd>↓</kbd> + <kbd>Enter</kbd> | Paste the selected item |
| <kbd>Alt</kbd> + <kbd>1</kbd>…<kbd>9</kbd> | Quick-paste item 1–9 |
| <kbd>Ctrl</kbd> + <kbd>F</kbd> | Search |
| <kbd>Ctrl</kbd> + <kbd>Tab</kbd> | Next tab |
| <kbd>Ctrl</kbd> + <kbd>P</kbd> | Pin / unpin |
| <kbd>Del</kbd> | Remove item |
| <kbd>Esc</kbd> | Close |

## 💻 Command line

```sh
winclip --toggle            # what Super+V runs
winclip --show | --hide | --quit
winclip --setup-shortcut    # re-bind Super+V
winclip --remove-shortcut
```

## ⚙️ Where things live

| | |
|---|---|
| History and images | `~/.local/share/winclip/` |
| Settings | `~/.config/winclip/config.json` (also editable from the ⚙ menu) |

## 🧹 Uninstall

```sh
./uninstall.sh
```

## 📄 License

MIT. See [LICENSE](LICENSE).
