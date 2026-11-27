#!/bin/bash
# Lets the logged-in desktop user use /dev/uinput, so WinClip can press Ctrl+V for you.
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo: sudo $0"; exit 1; }
echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' > /etc/udev/rules.d/70-winclip-uinput.rules
modprobe uinput || true
echo uinput > /etc/modules-load.d/winclip-uinput.conf
udevadm control --reload-rules
udevadm trigger --name-match=uinput || udevadm trigger
echo "Done. Restart WinClip:  winclip --quit; winclip --daemon &"
