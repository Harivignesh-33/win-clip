#!/bin/bash
# Builds dist/winclip_<version>_all.deb
set -e
umask 022
VERSION="${VERSION:-1.0.0}"
SRC="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(mktemp -d)"; trap 'rm -rf "$ROOT"' EXIT
P="$ROOT/winclip"
mkdir -p "$P/DEBIAN" "$P/usr/bin" "$P/usr/share/winclip" "$P/usr/share/applications" \
         "$P/etc/xdg/autostart" "$P/usr/lib/udev/rules.d" "$P/usr/lib/modules-load.d" \
         "$P/usr/share/icons/hicolor/scalable/apps" "$P/usr/share/doc/winclip"

install -m 644 "$SRC/winclip.py" "$P/usr/share/winclip/winclip.py"
install -m 644 "$SRC/packaging/winclip.svg" "$P/usr/share/icons/hicolor/scalable/apps/winclip.svg"

cat > "$P/usr/bin/winclip" <<'SH'
#!/bin/sh
# Fast path: tell the running instance over D-Bus (instant); otherwise start WinClip.
case "${1:---toggle}" in
  --toggle|--show|--hide)
    act=${1:---toggle}; act=${act#--}
    gdbus call --session --dest io.github.winclip.app --object-path /io/github/winclip/app \
      --method org.gtk.Actions.Activate "$act" '[]' '{}' >/dev/null 2>&1 && exit 0 ;;
esac
export WINCLIP_LAUNCHER=/usr/bin/winclip
exec /usr/bin/python3 /usr/share/winclip/winclip.py "$@"
SH
chmod 755 "$P/usr/bin/winclip"

cat > "$P/usr/share/applications/winclip.desktop" <<'D'
[Desktop Entry]
Type=Application
Name=WinClip
GenericName=Clipboard History
Comment=Windows-style clipboard history (Super+V)
Exec=/usr/bin/winclip --show
Icon=winclip
Terminal=false
Categories=Utility;
Keywords=clipboard;history;paste;copy;
StartupNotify=false
D
cat > "$P/etc/xdg/autostart/winclip.desktop" <<'D'
[Desktop Entry]
Type=Application
Name=WinClip
Comment=Clipboard history in the background
Exec=/usr/bin/winclip --daemon
Icon=winclip
NoDisplay=true
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=2
D

# auto-paste: let the logged-in desktop user use /dev/uinput
echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' \
  > "$P/usr/lib/udev/rules.d/70-winclip-uinput.rules"
echo uinput > "$P/usr/lib/modules-load.d/winclip.conf"

cat > "$P/usr/share/doc/winclip/copyright" <<'D'
WinClip - clipboard history for Linux. Provided as-is.
D

SIZE=$(du -sk "$P" | cut -f1)
cat > "$P/DEBIAN/control" <<D
Package: winclip
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Installed-Size: $SIZE
Depends: python3 (>= 3.8), python3-gi, gir1.2-gtk-3.0, libglib2.0-bin
Recommends: gir1.2-ayatanaappindicator3-0.1, gnome-shell-extension-appindicator
Maintainer: WinClip <winclip@localhost>
Description: Windows-style clipboard history (Win+V) for Linux
 Press Super+V to open your clipboard history: text and images, kept
 across reboots, with tabs for Text, Links, Images and Pinned items,
 search, pinning, auto-paste, a floating movable panel, and a tray icon.
D
cat > "$P/DEBIAN/conffiles" <<'D'
/etc/xdg/autostart/winclip.desktop
D
cat > "$P/DEBIAN/postinst" <<'SH'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
  modprobe uinput 2>/dev/null || true
  if command -v udevadm >/dev/null; then
    udevadm control --reload-rules 2>/dev/null || true
    udevadm trigger --subsystem-match=misc --action=change 2>/dev/null || true
  fi
  command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
  command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
  echo "WinClip installed. Open it from the app menu or log out/in; then press Super+V."
fi
exit 0
SH
cat > "$P/DEBIAN/prerm" <<'SH'
#!/bin/sh
set -e
# stop running copies so the new/removed files take effect
[ "$1" = remove ] && pkill -f /usr/share/winclip/winclip.py 2>/dev/null || true
exit 0
SH
cat > "$P/DEBIAN/postrm" <<'SH'
#!/bin/sh
set -e
if [ "$1" = remove ] || [ "$1" = purge ]; then
  command -v udevadm >/dev/null && udevadm control --reload-rules 2>/dev/null || true
  echo "WinClip removed. To give Super+V back to GNOME, users can run this before removing: winclip --remove-shortcut"
fi
exit 0
SH
chmod 755 "$P/DEBIAN/postinst" "$P/DEBIAN/prerm" "$P/DEBIAN/postrm"

mkdir -p "$SRC/dist"
OUT="$SRC/dist/winclip_${VERSION}_all.deb"
fakeroot dpkg-deb --build -Zxz "$P" "$OUT" >/dev/null
echo "$OUT"
