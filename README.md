# win-clip

Windows-style clipboard history for Linux (GTK3), opened with **Super+V**.

- Text and image history, pinning, search
- Skips passwords copied from password managers
- Optional auto-paste via `/dev/uinput`

## Install
```sh
./install.sh                 # per-user install, binds Super+V
sudo ./enable-autopaste.sh   # optional: auto-paste on select
```
Uninstall with `./uninstall.sh`. Build a `.deb` with `./build-deb.sh` (output in `dist/`).

## License
MIT — see [LICENSE](LICENSE).
