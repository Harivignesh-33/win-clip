#!/bin/bash
APPDIR="$HOME/.local/share/winclip"
"$HOME/.local/bin/winclip" --quit >/dev/null 2>&1
BASE=org.gnome.settings-daemon.plugins.media-keys
KP=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings
list=$(gsettings get $BASE custom-keybindings)
list=$(/usr/bin/python3 -c "import ast,sys; l=ast.literal_eval(sys.argv[1].replace('@as ','')); print([x for x in l if '/winclip' not in x])" "$list")
gsettings set $BASE custom-keybindings "$list"
if [ -f "$APPDIR/keybinding-backup.txt" ]; then
  while read -r p b; do
    if [ "$p" = message-tray ]; then gsettings set org.gnome.shell.keybindings toggle-message-tray "$b"
    else gsettings set $BASE.custom-keybinding:$p binding "$b"; fi
  done < "$APPDIR/keybinding-backup.txt"
fi
rm -f "$HOME/.local/bin/winclip" "$HOME/.local/share/applications/winclip.desktop" "$HOME/.config/autostart/winclip.desktop" "$APPDIR/winclip.py"
echo "WinClip removed. History kept in $APPDIR (delete it to wipe)."
