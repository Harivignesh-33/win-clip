#!/bin/bash
# Installs WinClip for the current user and binds Super+V.
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
APPDIR="$HOME/.local/share/winclip"
mkdir -p "$APPDIR" "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.config/autostart"
install -m 755 "$SRC/winclip.py" "$APPDIR/winclip.py"

cat > "$HOME/.local/bin/winclip" <<'SH'
#!/bin/sh
# Fast path: ask the running instance over D-Bus (instant), else start it.
case "${1:---toggle}" in
  --toggle|--show|--hide)
    act=$(echo "${1:---toggle}" | sed 's/^--//')
    gdbus call --session --dest io.github.winclip.app --object-path /io/github/winclip/app \
      --method org.gtk.Actions.Activate "$act" '[]' '{}' >/dev/null 2>&1 && exit 0 ;;
esac
export WINCLIP_LAUNCHER="$HOME/.local/bin/winclip"
exec /usr/bin/python3 "$HOME/.local/share/winclip/winclip.py" "$@"
SH
chmod 755 "$HOME/.local/bin/winclip"

cat > "$HOME/.local/share/applications/winclip.desktop" <<D
[Desktop Entry]
Type=Application
Name=WinClip
Comment=Clipboard history (Super+V)
Exec=$HOME/.local/bin/winclip --show
Icon=edit-paste
Categories=Utility;
Keywords=clipboard;history;paste;
D
cat > "$HOME/.config/autostart/winclip.desktop" <<D
[Desktop Entry]
Type=Application
Name=WinClip
Exec=$HOME/.local/bin/winclip --daemon
Icon=edit-paste
X-GNOME-Autostart-enabled=true
NoDisplay=true
D

# ---- Super+V hotkey (GNOME)
if command -v gsettings >/dev/null; then
  BASE=org.gnome.settings-daemon.plugins.media-keys
  KP=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings
  BACKUP="$APPDIR/keybinding-backup.txt"; : > "$BACKUP"
  # free <Super>v from any other custom shortcut (e.g. CopyQ) and remember it
  for p in $(gsettings get $BASE custom-keybindings | tr -d "[]',"); do
    [ "$p" = "$KP/winclip/" ] && continue
    b=$(gsettings get $BASE.custom-keybinding:$p binding)
    if [ "$(echo "$b" | tr A-Z a-z)" = "'<super>v'" ]; then
      echo "$p $b" >> "$BACKUP"
      gsettings set $BASE.custom-keybinding:$p binding ''
    fi
  done
  # GNOME's own Super+V (notification list)
  mt=$(gsettings get org.gnome.shell.keybindings toggle-message-tray)
  echo "message-tray $mt" >> "$BACKUP"
  gsettings set org.gnome.shell.keybindings toggle-message-tray "['<Super>m']"
  list=$(gsettings get $BASE custom-keybindings)
  if ! echo "$list" | grep -q "$KP/winclip/"; then
    list=$(/usr/bin/python3 -c "import ast,sys; l=ast.literal_eval(sys.argv[1].replace('@as ','')); l.append('$KP/winclip/'); print(l)" "$list")
    gsettings set $BASE custom-keybindings "$list"
  fi
  gsettings set $BASE.custom-keybinding:$KP/winclip/ name 'WinClip'
  gsettings set $BASE.custom-keybinding:$KP/winclip/ command "$HOME/.local/bin/winclip --toggle"
  gsettings set $BASE.custom-keybinding:$KP/winclip/ binding '<Super>v'
  # remove the emoji shortcut older versions added
  list=$(/usr/bin/python3 -c "import ast,sys; l=ast.literal_eval(sys.argv[1].replace('@as ','')); print([x for x in l if 'winclip-emoji' not in x])" "$(gsettings get $BASE custom-keybindings)")
  gsettings set $BASE custom-keybindings "$list"
fi

# start it now
"$HOME/.local/bin/winclip" --quit >/dev/null 2>&1 || true
sleep 0.5
nohup "$HOME/.local/bin/winclip" --daemon >/dev/null 2>&1 &
echo "WinClip installed. Press Super+V to open your clipboard history."
[ -w /dev/uinput ] || echo "Optional: run 'sudo ./enable-autopaste.sh' so picking an item pastes it automatically."
