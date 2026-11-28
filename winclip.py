#!/usr/bin/env python3
"""WinClip — a Windows-style (Win+V) clipboard history for Linux.

Features
  * Clipboard history for text and images, kept across reboots
  * Pin items (pinned items survive "Clear all" and history trimming)
  * Search, plus filters: All / Text / Links / Images / Pinned
  * Auto-paste into the app you were in (needs /dev/uinput access, see enable-autopaste.sh)
  * Tabs: All / Text / Links / Images / Pinned, each with a live count (Ctrl+Tab to switch)
  * Per-item menu: paste as plain text, paste in a terminal, edit, change case, trim,
    join lines, open link, copy without pasting, pin, delete
  * Skips passwords copied from password managers (KeePassXC and others)
  * Keyboard: arrows, Enter, Del, Ctrl+P (pin), Ctrl+F (search), Alt+1..9 (quick paste), Esc
  * Tray icon with pause recording, auto-paste toggle and clear history
  * Follows the system dark/light theme
"""
import os
import sys

# On GNOME Wayland only X11 (XWayland) clients may read the clipboard while unfocused,
# so run under X11. Mutter keeps the X11 and Wayland clipboards in sync.
os.environ["GDK_BACKEND"] = "x11"

import fcntl
import hashlib
import json
import re
import signal
import struct
import subprocess
import time
import uuid

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
from gi.repository import Gdk, GdkPixbuf, GdkX11, Gio, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    AppIndicator = None

APP_ID = "io.github.winclip.app"
APP_NAME = "WinClip"
DATA_DIR = os.path.join(GLib.get_user_data_dir(), "winclip")
IMG_DIR = os.path.join(DATA_DIR, "images")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
CONFIG_FILE = os.path.join(GLib.get_user_config_dir(), "winclip", "config.json")

DEFAULT_CONFIG = {
    "max_items": 200,
    "auto_paste": True,
    "paste_key": "ctrl+v",          # or "shift+insert"
    "hide_on_blur": True,
    "position": "pointer",          # or "center"
    "paused": False,
    "ignore_passwords": True,
    "theme": "system",              # system / dark / light
    "keep_open": False,             # float on top, don't hide after picking
    "last_pos": None,
    "shortcut_done": False,
}

MAX_TEXT = 2_000_000
LINK_RE = re.compile(r"^(https?://|ftp://|www\.)\S+$", re.I)
COLOR_RE = re.compile(r"^#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$", re.I)

# ----------------------------------------------------------------------------- helpers


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def sha(data):
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogatepass")
    return hashlib.sha1(data).hexdigest()


def ago(ts):
    d = time.time() - ts
    if d < 45:
        return "Just now"
    if d < 3600:
        return f"{int(d // 60) or 1} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    if d < 2 * 86400:
        return "Yesterday"
    return time.strftime("%d %b %Y", time.localtime(ts))


def system_dark():
    try:
        s = Gio.Settings.new("org.gnome.desktop.interface")
        if s.get_string("color-scheme") == "prefer-dark":
            return True
        return "dark" in s.get_string("gtk-theme").lower()
    except Exception:
        return False


# ----------------------------------------------------------------------------- Super+V shortcut

KB_BASE = "org.gnome.settings-daemon.plugins.media-keys"
KB_SCHEMA = KB_BASE + ".custom-keybinding"
KB_ROOT = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"
KB_MINE = KB_ROOT + "winclip/"
KB_BACKUP = os.path.join(DATA_DIR, "shortcut-backup.json")


def _has_schema(schema_id):
    src = Gio.SettingsSchemaSource.get_default()
    return src is not None and src.lookup(schema_id, True) is not None


def setup_shortcut():
    """Bind Super+V to WinClip in GNOME, freeing it from anything else (backed up for --remove-shortcut)."""
    if not _has_schema(KB_BASE):
        return False
    command = (os.environ.get("WINCLIP_LAUNCHER") or "winclip") + " --toggle"
    base = Gio.Settings.new(KB_BASE)
    paths = list(base.get_strv("custom-keybindings"))
    backup = load_json(KB_BACKUP, None)
    first = backup is None
    backup = backup or {"custom": [], "message_tray": None}
    for path in paths:
        if "winclip" in path:
            continue
        kb = Gio.Settings.new_with_path(KB_SCHEMA, path)
        if kb.get_string("binding").lower() == "<super>v":
            if first:
                backup["custom"].append([path, kb.get_string("binding")])
            kb.set_string("binding", "")
    if _has_schema("org.gnome.shell.keybindings"):
        shell = Gio.Settings.new("org.gnome.shell.keybindings")
        tray = list(shell.get_strv("toggle-message-tray"))
        if any(k.lower() == "<super>v" for k in tray):
            if first:
                backup["message_tray"] = tray
            shell.set_strv("toggle-message-tray", [k for k in tray if k.lower() != "<super>v"] or ["<Super>m"])
    paths = [p for p in paths if "winclip-emoji" not in p]
    if KB_MINE not in paths:
        paths.append(KB_MINE)
    base.set_strv("custom-keybindings", paths)
    mine = Gio.Settings.new_with_path(KB_SCHEMA, KB_MINE)
    mine.set_string("name", "WinClip")
    mine.set_string("command", command)
    mine.set_string("binding", "<Super>v")
    Gio.Settings.sync()
    if first:
        save_json(KB_BACKUP, backup)
    return True


def remove_shortcut():
    if not _has_schema(KB_BASE):
        return False
    base = Gio.Settings.new(KB_BASE)
    base.set_strv("custom-keybindings", [p for p in base.get_strv("custom-keybindings") if "winclip" not in p])
    backup = load_json(KB_BACKUP, None) or {}
    for path, binding in backup.get("custom", []):
        Gio.Settings.new_with_path(KB_SCHEMA, path).set_string("binding", binding)
    if backup.get("message_tray") and _has_schema("org.gnome.shell.keybindings"):
        Gio.Settings.new("org.gnome.shell.keybindings").set_strv("toggle-message-tray", backup["message_tray"])
    Gio.Settings.sync()
    try:
        os.remove(KB_BACKUP)
    except OSError:
        pass
    return True


# ----------------------------------------------------------------------------- auto paste


class UInputPaster:
    """Types Ctrl+V into whatever window has focus through a virtual keyboard (/dev/uinput).

    This works for both Wayland and X11 apps, unlike xdotool.
    """

    UI_SET_EVBIT = 0x40045564
    UI_SET_KEYBIT = 0x40045565
    UI_DEV_CREATE = 0x5501
    UI_DEV_DESTROY = 0x5502
    EV_SYN, EV_KEY = 0, 1
    KEY_LEFTCTRL, KEY_LEFTSHIFT, KEY_V, KEY_INSERT = 29, 42, 47, 110

    def __init__(self):
        self.fd = None
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return
        try:
            fcntl.ioctl(fd, self.UI_SET_EVBIT, self.EV_KEY)
            fcntl.ioctl(fd, self.UI_SET_EVBIT, self.EV_SYN)
            for key in (self.KEY_LEFTCTRL, self.KEY_LEFTSHIFT, self.KEY_V, self.KEY_INSERT):
                fcntl.ioctl(fd, self.UI_SET_KEYBIT, key)
            name = b"WinClip virtual keyboard"
            dev = struct.pack("80sHHHHI", name, 0x03, 0x1209, 0x0C1B, 1, 0) + b"\0" * (4 * 64 * 4)
            os.write(fd, dev)
            fcntl.ioctl(fd, self.UI_DEV_CREATE)
            self.fd = fd
        except OSError:
            os.close(fd)

    @property
    def available(self):
        return self.fd is not None

    def _emit(self, etype, code, value):
        os.write(self.fd, struct.pack("llHHi", 0, 0, etype, code, value))

    def _key(self, code, value):
        self._emit(self.EV_KEY, code, value)
        self._emit(self.EV_SYN, 0, 0)
        time.sleep(0.008)

    def send(self, combo):
        if not self.available:
            return False
        keys = {
            "ctrl+v": (self.KEY_LEFTCTRL, self.KEY_V),
            "ctrl+shift+v": (self.KEY_LEFTCTRL, self.KEY_LEFTSHIFT, self.KEY_V),
            "shift+insert": (self.KEY_LEFTSHIFT, self.KEY_INSERT),
        }.get(combo, (self.KEY_LEFTCTRL, self.KEY_V))
        try:
            for k in keys:
                self._key(k, 1)
            for k in reversed(keys):
                self._key(k, 0)
            return True
        except OSError:
            return False

    def close(self):
        if self.fd is not None:
            try:
                fcntl.ioctl(self.fd, self.UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None


# ----------------------------------------------------------------------------- storage


class History:
    def __init__(self, config):
        self.config = config
        os.makedirs(IMG_DIR, exist_ok=True)
        data = load_json(HISTORY_FILE, {"items": []})
        self.items = [i for i in data.get("items", []) if self._valid(i)]
        self._save_id = 0
        self.listeners = []

    @staticmethod
    def _valid(item):
        if item.get("kind") == "image":
            return os.path.exists(os.path.join(IMG_DIR, item.get("image", "")))
        return isinstance(item.get("text"), str)

    def changed(self):
        if self._save_id:
            GLib.source_remove(self._save_id)
        self._save_id = GLib.timeout_add(400, self.save)
        for cb in self.listeners:
            cb()

    def save(self):
        self._save_id = 0
        save_json(HISTORY_FILE, {"version": 1, "items": self.items})
        return False

    def flush(self):
        if self._save_id:
            GLib.source_remove(self._save_id)
            self.save()

    def find(self, h):
        return next((i for i in self.items if i["hash"] == h), None)

    def _push(self, item):
        existing = self.find(item["hash"])
        if existing:
            self.items.remove(existing)
            existing["ts"] = time.time()
            item = existing
        self.items.insert(0, item)
        self.trim()
        self.changed()
        return item

    def add_text(self, text):
        if not text or not text.strip() or len(text) > MAX_TEXT:
            return None
        return self._push({
            "id": uuid.uuid4().hex, "kind": "text", "text": text,
            "hash": sha("t:" + text), "pinned": False, "ts": time.time(),
        })

    def add_image(self, pixbuf):
        raw = pixbuf.get_pixels()
        h = sha(b"i:%dx%d:" % (pixbuf.get_width(), pixbuf.get_height()) + raw)
        fname = h + ".png"
        path = os.path.join(IMG_DIR, fname)
        if not os.path.exists(path):
            pixbuf.savev(path, "png", [], [])
        return self._push({
            "id": uuid.uuid4().hex, "kind": "image", "image": fname,
            "w": pixbuf.get_width(), "h": pixbuf.get_height(),
            "hash": h, "pinned": False, "ts": time.time(),
        })

    def _drop_files(self, item):
        if item.get("kind") == "image":
            try:
                os.remove(os.path.join(IMG_DIR, item["image"]))
            except OSError:
                pass

    def trim(self):
        limit = max(10, int(self.config.get("max_items", 200)))
        kept, count = [], 0
        for item in self.items:
            if item["pinned"]:
                kept.append(item)
                continue
            count += 1
            if count <= limit:
                kept.append(item)
            else:
                self._drop_files(item)
        self.items = kept

    def remove(self, item):
        if item in self.items:
            self.items.remove(item)
            self._drop_files(item)
            self.changed()

    def clear(self):
        for item in [i for i in self.items if not i["pinned"]]:
            self._drop_files(item)
        self.items = [i for i in self.items if i["pinned"]]
        self.changed()

    def set_pinned(self, item, pinned):
        item["pinned"] = pinned
        self.changed()

    def update_text(self, item, text):
        item["text"] = text
        item["hash"] = sha("t:" + text)
        dup = next((i for i in self.items if i is not item and i["hash"] == item["hash"]), None)
        if dup:
            item["pinned"] = item["pinned"] or dup["pinned"]
            self.items.remove(dup)
        self.changed()


# ----------------------------------------------------------------------------- styling

CSS = """
@define-color wc_bg {bg};
@define-color wc_card {card};
@define-color wc_card_hover {card_hover};
@define-color wc_border {border};
@define-color wc_fg {fg};
@define-color wc_dim {dim};
@define-color wc_accent {accent};

window.wc-window {{ background-color: transparent; }}
.wc-root {{
  background-color: @wc_bg; border-radius: 12px; border: 1px solid @wc_border;
  padding: 10px 10px 6px 10px;
}}
.wc-root label {{ color: @wc_fg; text-shadow: none; }}
.wc-root .wc-dim, .wc-root label.wc-dim {{ color: @wc_dim; font-size: 8.5pt; }}
.wc-title {{ font-weight: 600; font-size: 11pt; }}

.wc-root button {{
  background-color: transparent; background-image: none; border: none; box-shadow: none;
  color: @wc_fg; border-radius: 6px; padding: 4px 8px; min-height: 0; min-width: 0;
  text-shadow: none; -gtk-icon-shadow: none;
}}
.wc-root button:hover {{ background-color: @wc_card_hover; }}
.wc-root button:active {{ background-color: @wc_card; }}
.wc-root button label {{ color: @wc_fg; }}

.wc-tab {{ font-size: 12pt; padding: 4px 11px; border-bottom: 2px solid transparent; }}
.wc-tab:checked {{ background-color: @wc_card_hover; border-bottom: 2px solid @wc_accent; border-radius: 6px 6px 2px 2px; }}

.wc-chip {{ font-size: 8.5pt; padding: 2px 10px; border: 1px solid @wc_border; border-radius: 12px; }}
.wc-chip:checked {{ background-color: @wc_accent; border-color: @wc_accent; }}
.wc-chip:checked label {{ color: {on_accent}; }}

.wc-root button.wc-link-btn label {{ color: @wc_accent; }}

.wc-root entry {{
  background-color: @wc_card; background-image: none; color: @wc_fg; caret-color: @wc_fg;
  border: 1px solid @wc_border; border-bottom: 2px solid @wc_border; border-radius: 6px;
  box-shadow: none; min-height: 30px; padding: 0 8px;
}}
.wc-root entry:focus {{ border-bottom-color: @wc_accent; }}
.wc-root entry image {{ color: @wc_dim; }}

.wc-root scrolledwindow, .wc-root viewport, .wc-root list, .wc-root flowbox {{
  background-color: transparent; border: none;
}}
.wc-root list row.wc-item {{
  background-color: @wc_card; border-radius: 8px; margin: 3px 2px; padding: 8px 6px 8px 12px;
  border: 1px solid transparent; outline: none; box-shadow: none;
}}
.wc-root list row.wc-item:hover {{ background-color: @wc_card_hover; }}
.wc-root list row.wc-item:focus {{ border: 1px solid @wc_accent; }}
.wc-root list row.wc-item.wc-pinned {{ border-left: 3px solid @wc_accent; }}

.wc-preview {{ font-size: 10pt; }}
.wc-mono {{ font-family: monospace; font-size: 9.5pt; }}
.wc-thumb {{ border-radius: 6px; }}
.wc-iconbtn {{ padding: 2px 6px; font-size: 10pt; }}
.wc-iconbtn label {{ color: @wc_dim; }}
.wc-iconbtn.wc-on label {{ color: @wc_accent; }}

.wc-glyph {{ font-size: 18pt; padding: 2px; min-width: 38px; min-height: 38px; }}
.wc-sym {{ font-size: 14pt; padding: 2px; min-width: 34px; min-height: 34px; }}
.wc-kao {{ font-size: 10pt; padding: 6px 8px; background-color: @wc_card; }}
.wc-cat {{ font-size: 8.5pt; padding: 2px 8px; }}
.wc-cat:checked {{ background-color: @wc_card_hover; }}
.wc-cat:checked label {{ color: @wc_accent; }}
.wc-section {{ font-weight: 600; font-size: 9pt; color: @wc_dim; margin: 6px 4px 2px 4px; }}
.wc-empty {{ font-size: 32pt; }}
.wc-footer {{ border-top: 1px solid @wc_border; padding-top: 5px; margin-top: 4px; }}

.wc-toast {{
  background-color: @wc_accent; border-radius: 6px; padding: 4px 10px;
}}
.wc-toast label {{ color: {on_accent}; font-size: 9pt; }}
"""

THEMES = {
    "dark": dict(bg="rgba(32,32,32,0.97)", card="rgba(255,255,255,0.055)",
                 card_hover="rgba(255,255,255,0.10)", border="rgba(255,255,255,0.09)",
                 fg="#f3f3f3", dim="rgba(255,255,255,0.58)", accent="#4cc2ff", on_accent="#000000"),
    "light": dict(bg="rgba(249,249,249,0.98)", card="rgba(255,255,255,1.0)",
                  card_hover="rgba(0,0,0,0.045)", border="rgba(0,0,0,0.09)",
                  fg="#1b1b1b", dim="rgba(0,0,0,0.55)", accent="#005fb8", on_accent="#ffffff"),
}


def label(text="", css=None, xalign=0.0, **kw):
    lbl = Gtk.Label(label=text, xalign=xalign, **kw)
    for c in (css or "").split():
        lbl.get_style_context().add_class(c)
    return lbl


def add_css(widget, *classes):
    ctx = widget.get_style_context()
    for c in classes:
        ctx.add_class(c)
    return widget


# ----------------------------------------------------------------------------- main UI


class WinClip:
    W, H = 400, 540
    PAGE = 40   # rows laid out at once; more load while scrolling (keeps opening instant)
    CATEGORIES = (("all", "All"), ("text", "Text"), ("link", "🔗 Links"),
                  ("image", "🖼 Images"), ("pinned", "📌 Pinned"))

    def __init__(self, app):
        self.app = app
        self.config = {**DEFAULT_CONFIG, **load_json(CONFIG_FILE, {})}
        self.history = History(self.config)
        self.history.listeners.append(self._on_history_changed)
        self.paster = UInputPaster()
        self.thumbs = {}
        self.ignore_hash = None
        self.modal = 0
        self.last_hide = 0.0
        self._last_xy = None
        self.filter = "all"
        self.visible_items = []
        self._has_more = False
        self.rows = {}
        self._dirty = True
        self._sync_id = 0
        self._query = ""
        self._limit = self.PAGE
        self._shown = set()
        self.css_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), self.css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 10)
        self.apply_theme()

        self.cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self.cb.connect("owner-change", self.on_owner_change)

        self.build_window()
        self.build_tray()
        if not self.config.get("shortcut_done"):
            try:
                if setup_shortcut():
                    self.config["shortcut_done"] = True
                    self.save_config()
            except Exception as exc:  # never block startup on a settings problem
                print("WinClip: could not set Super+V:", exc, file=sys.stderr)
        # warm up while idle so the very first Super+V is instant too
        self.win.realize()
        self._sync_id = GLib.idle_add(self._sync_rows, priority=GLib.PRIORITY_LOW)
        GLib.idle_add(self.on_owner_change, None, None)

    # ------------------------------------------------------------------ config / theme

    def save_config(self):
        save_json(CONFIG_FILE, self.config)

    def is_dark(self):
        t = self.config.get("theme", "system")
        return system_dark() if t == "system" else t == "dark"

    def apply_theme(self):
        self.css_provider.load_from_data(
            CSS.format(**THEMES["dark" if self.is_dark() else "light"]).encode())

    # ------------------------------------------------------------------ clipboard capture

    def on_owner_change(self, _cb, _event):
        if not self.config["paused"]:
            self.cb.request_targets(self.on_targets)
        return False

    def on_targets(self, _cb, atoms, *_rest):
        if not atoms:
            return
        names = [a.name() for a in atoms]
        if self.config["ignore_passwords"] and any(
                "passwordmanagerhint" in n.lower() or n == "x-kde-passwordManagerHint" for n in names):
            return
        plain = any(n in ("UTF8_STRING", "STRING", "TEXT", "text/plain", "text/plain;charset=utf-8")
                    for n in names)
        if plain:
            self.cb.request_text(self.on_text)
        elif Gtk.targets_include_image(atoms, True):
            self.cb.request_image(self.on_image)
        elif Gtk.targets_include_text(atoms):
            self.cb.request_text(self.on_text)

    def _ignored(self, h):
        if self.ignore_hash and self.ignore_hash == h:
            self.ignore_hash = None
            return True
        return False

    def on_text(self, _cb, text, *_rest):
        if text and not self._ignored(sha("t:" + text)):
            self.history.add_text(text)

    def on_image(self, _cb, pixbuf, *_rest):
        if pixbuf is None:
            return
        h = sha(b"i:%dx%d:" % (pixbuf.get_width(), pixbuf.get_height()) + pixbuf.get_pixels())
        if not self._ignored(h):
            self.history.add_image(pixbuf)

    # ------------------------------------------------------------------ putting things back

    def _set_clipboard_item(self, item, plain_text=None):
        if item["kind"] == "image":
            pix = GdkPixbuf.Pixbuf.new_from_file(os.path.join(IMG_DIR, item["image"]))
            self.ignore_hash = item["hash"]
            self.cb.set_image(pix)
        else:
            text = item["text"] if plain_text is None else plain_text
            self.ignore_hash = sha("t:" + text)
            self.cb.set_text(text, -1)
        self.cb.store()

    def paste_item(self, item, text=None, combo=None, paste=True):
        """Put item (or a transformed text) on the clipboard and paste into the previous app."""
        self._set_clipboard_item(item, text)
        if text is not None and text != item.get("text"):
            # a transformed text is worth remembering too
            self.ignore_hash = None
            self.history.add_text(text)
            self.ignore_hash = sha("t:" + text)
        if self.config["keep_open"]:
            if paste and self._auto_paste(combo, float_back=True):
                self.hide()
            else:
                self.toast("Copied — click where you want it, then Ctrl+V")
            return
        self.hide()
        if paste:
            self._auto_paste(combo)
        else:
            self.toast("Copied to clipboard")

    def _auto_paste(self, combo=None, float_back=False):
        if not (self.config["auto_paste"] and self.paster.available):
            return False
        combo = combo or self.config["paste_key"]

        def go():
            self.paster.send(combo)
            if float_back:
                GLib.timeout_add(250, self.show_passive)
            return False
        # give the compositor time to give focus back to the previous window
        GLib.timeout_add(160, go)
        return True

    # ------------------------------------------------------------------ floating / moving

    def on_float_toggled(self, btn):
        self.config["keep_open"] = btn.get_active()
        self.save_config()
        self.toast("Floating: stays open on top" if btn.get_active() else "Closes after picking")

    def on_drag_press(self, _w, ev):
        if ev.button == 1 and ev.type == Gdk.EventType.BUTTON_PRESS:
            self._dragging = True
            self.win.begin_move_drag(1, int(ev.x_root), int(ev.y_root), ev.time)
            return True
        return False

    def on_configure(self, _w, _ev):
        if self._dragging and self.win.get_visible():
            self.config["last_pos"] = list(self.win.get_position())
            if self.config["position"] != "remember":
                self.config["position"] = "remember"
                for value, mi in getattr(self, "radios", {}).get("position", []):
                    if value == "remember":
                        mi.set_active(True)
            if self._cfg_save_id:
                GLib.source_remove(self._cfg_save_id)
            self._cfg_save_id = GLib.timeout_add(500, lambda: (self.save_config(),
                                                               setattr(self, "_cfg_save_id", 0), False)[2])
        return False

    def show_passive(self):
        """Re-show the floating panel without stealing focus from the app we just pasted into."""
        if self.win.get_visible():
            return False
        if self._last_xy:
            self.win.move(*self._last_xy)
        self.win.set_focus_on_map(False)
        self.win.show()
        self.refresh()
        GLib.timeout_add(300, lambda: (self.win.set_focus_on_map(True), False)[1])
        return False

    # ------------------------------------------------------------------ window

    def build_window(self):
        win = self.win = Gtk.ApplicationWindow(application=self.app, title=APP_NAME)
        add_css(win, "wc-window")
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_keep_above(True)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        win.set_default_size(self.W, self.H)
        win.set_size_request(self.W, self.H)
        win.set_icon_name("edit-paste")
        visual = win.get_screen().get_rgba_visual()
        if visual:
            win.set_visual(visual)
        win.set_app_paintable(True)
        win.connect("delete-event", lambda *_: (self.hide(), True)[1])
        win.connect("focus-out-event", self.on_focus_out)
        win.connect("key-press-event", self.on_key)
        # drag the panel by any empty spot (title, header, footer, margins)
        win.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        win.connect("button-press-event", self.on_drag_press)
        win.connect("configure-event", self.on_configure)
        self._dragging = False
        self._cfg_save_id = 0

        overlay = Gtk.Overlay()
        win.add(overlay)
        root = add_css(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "wc-root")
        overlay.add(root)

        # tabs
        tabs = Gtk.Box(spacing=2)
        root.pack_start(tabs, False, False, 0)
        self.stack = Gtk.Stack()
        tabs.pack_start(label("📋  Clipboard", "wc-title"), False, False, 4)
        tabs.pack_end(self.build_settings_button(), False, False, 0)
        self.float_btn = Gtk.ToggleButton()
        self.float_btn.add(label("📌", xalign=0.5))
        self.float_btn.set_tooltip_text("Keep open: float on top of other windows (drag empty space to move)")
        add_css(self.float_btn, "wc-tab")
        self.float_btn.set_active(self.config["keep_open"])
        self.float_btn.connect("toggled", self.on_float_toggled)
        tabs.pack_end(self.float_btn, False, False, 0)
        grip = label("⠿", "wc-dim", xalign=0.5)
        grip.set_tooltip_text("Drag to move")
        tabs.pack_end(grip, False, False, 6)
        clear = add_css(Gtk.Button(label="Clear all"), "wc-link-btn")
        clear.set_tooltip_text("Remove everything except pinned items")
        clear.connect("clicked", lambda *_: self.clear_all())
        tabs.pack_end(clear, False, False, 0)

        root.pack_start(self.stack, True, True, 0)
        self.stack.add_named(self.build_clipboard_page(), "clipboard")

        # footer
        foot = add_css(Gtk.Box(spacing=6), "wc-footer")
        self.status = label("", "wc-dim")
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        foot.pack_start(self.status, True, True, 0)
        root.pack_end(foot, False, False, 0)

        # toast
        self.toast_box = add_css(Gtk.Box(), "wc-toast")
        self.toast_label = label("")
        self.toast_box.add(self.toast_label)
        self.toast_box.set_halign(Gtk.Align.CENTER)
        self.toast_box.set_valign(Gtk.Align.END)
        self.toast_box.set_margin_bottom(40)
        self.toast_box.set_no_show_all(True)
        overlay.add_overlay(self.toast_box)
        self._toast_id = 0

        overlay.show_all()
        self.stack.set_visible_child_name("clipboard")
        self.update_status()

    def build_settings_button(self):
        btn = Gtk.MenuButton()
        btn.add(label("⚙", xalign=0.5))
        btn.set_tooltip_text("Settings")
        add_css(btn, "wc-tab")
        btn.set_popup(self.build_settings_menu())
        return btn

    def _check_item(self, menu, text, key, on_change=None, sensitive=True):
        mi = Gtk.CheckMenuItem(label=text)
        mi.set_active(bool(self.config[key]))
        mi.set_sensitive(sensitive)

        def toggled(w):
            self.config[key] = w.get_active()
            self.save_config()
            self.update_status()
            if on_change:
                on_change()
        mi.connect("toggled", toggled)
        menu.append(mi)
        return mi

    def _radio_items(self, menu, title, key, choices, on_change=None):
        sub = Gtk.Menu()
        group = None
        self.__dict__.setdefault("radios", {}).setdefault(key, [])
        for value, text in choices:
            mi = Gtk.RadioMenuItem.new_with_label_from_widget(group, text)
            group = group or mi
            mi.set_active(self.config[key] == value)
            self.radios[key].append((value, mi))

            def toggled(w, v=value):
                if w.get_active():
                    self.config[key] = v
                    self.save_config()
                    self.update_status()
                    if on_change:
                        on_change()
            mi.connect("toggled", toggled)
            sub.append(mi)
        top = Gtk.MenuItem(label=title)
        top.set_submenu(sub)
        menu.append(top)

    def build_settings_menu(self):
        m = Gtk.Menu()
        self._wire_menu(m)
        self.menu_pause = self._check_item(m, "Pause recording", "paused")
        self._check_item(m, "Auto-paste after picking" + ("" if self.paster.available else "  (run enable-autopaste.sh)"),
                         "auto_paste", sensitive=self.paster.available)
        self._radio_items(m, "Paste with", "paste_key",
                          [("ctrl+v", "Ctrl+V"), ("shift+insert", "Shift+Insert (works in terminals too)")])
        self._check_item(m, "Hide when focus is lost", "hide_on_blur")
        self._check_item(m, "Skip passwords from password managers", "ignore_passwords")
        self._radio_items(m, "Open at", "position", [("pointer", "Mouse pointer"), ("center", "Screen center"),
                                                         ("remember", "Where I last moved it")])
        self._radio_items(m, "Theme", "theme", [("system", "Follow system"), ("dark", "Dark"), ("light", "Light")],
                          on_change=self.apply_theme)
        self._radio_items(m, "Keep history of", "max_items",
                          [(25, "25 items (like Windows)"), (100, "100 items"), (200, "200 items"),
                           (500, "500 items"), (1000, "1000 items")],
                          on_change=lambda: (self.history.trim(), self.history.changed()))
        m.append(Gtk.SeparatorMenuItem())
        for text, fn in (("Open history folder", lambda *_: Gio.AppInfo.launch_default_for_uri(
                             GLib.filename_to_uri(DATA_DIR), None)),
                         ("Clear history (keeps pinned)", lambda *_: self.clear_all()),
                         ("Quit WinClip", lambda *_: self.app.quit())):
            mi = Gtk.MenuItem(label=text)
            mi.connect("activate", fn)
            m.append(mi)
        m.show_all()
        return m

    def _wire_menu(self, menu):
        menu.connect("show", lambda *_: setattr(self, "modal", self.modal + 1))
        menu.connect("hide", lambda *_: setattr(self, "modal", max(0, self.modal - 1)))

    # ---- clipboard page

    def build_clipboard_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        self.search = Gtk.SearchEntry(placeholder_text="Search clipboard history")
        self.search.connect("search-changed", lambda *_: (setattr(self, "_limit", self.PAGE), self.refresh()))
        self.search.connect("activate", lambda *_: self.activate_index(0))
        self.search.connect("key-press-event", self.on_search_key)
        page.pack_start(self.search, False, False, 0)

        chips = Gtk.Box(spacing=3, homogeneous=False)
        group = None
        self.cat_buttons, self.cat_labels = {}, {}
        for key, text in self.CATEGORIES:
            chip = Gtk.RadioButton.new_from_widget(group)
            group = group or chip
            chip.set_mode(False)
            lbl = label(text, xalign=0.5)
            chip.add(lbl)
            add_css(chip, "wc-chip")
            chip.connect("toggled", self.on_filter, key)
            chips.pack_start(chip, True, True, 0)
            self.cat_buttons[key], self.cat_labels[key] = chip, (lbl, text)
        page.pack_start(chips, False, False, 0)

        self.list_stack = Gtk.Stack()
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.listbox.set_activate_on_single_click(True)
        self.listbox.connect("row-activated", lambda _lb, row: self.paste_item(row.item))
        self.listbox.set_filter_func(lambda row: row.item["id"] in self._shown)
        sw.get_vadjustment().connect("value-changed", self.on_scroll)
        sw.add(self.listbox)
        self.list_scroller = sw
        self.list_stack.add_named(sw, "list")

        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER)
        empty.pack_start(label("📋", "wc-empty", xalign=0.5), False, False, 0)
        self.empty_title = label("Nothing here yet", "wc-title", xalign=0.5)
        self.empty_sub = label("", "wc-dim", xalign=0.5, justify=Gtk.Justification.CENTER)
        self.empty_sub.set_line_wrap(True)
        empty.pack_start(self.empty_title, False, False, 0)
        empty.pack_start(self.empty_sub, False, False, 0)
        self.list_stack.add_named(empty, "empty")
        page.pack_start(self.list_stack, True, True, 0)
        return page

    def make_row(self, item):
        row = add_css(Gtk.ListBoxRow(), "wc-item")
        if item["pinned"]:
            add_css(row, "wc-pinned")
        row.item = item
        box = Gtk.Box(spacing=6)
        row.add(box)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(body, True, True, 0)
        meta = []
        if item["kind"] == "image":
            pix = self.thumbs.get(item["hash"])
            if pix is None:
                try:
                    pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        os.path.join(IMG_DIR, item["image"]), self.W - 110, 130, True)
                except GLib.Error:
                    pix = None
                self.thumbs[item["hash"]] = pix
            img = add_css(Gtk.Image.new_from_pixbuf(pix) if pix else Gtk.Image.new_from_icon_name(
                "image-missing", Gtk.IconSize.DIALOG), "wc-thumb")
            img.set_halign(Gtk.Align.START)
            body.pack_start(img, False, False, 0)
            meta.append(f"Image · {item.get('w', '?')}×{item.get('h', '?')}")
        else:
            text = item["text"]
            stripped = text.strip()
            preview = stripped[:600]
            top = Gtk.Box(spacing=8)
            if COLOR_RE.match(stripped):
                top.pack_start(self.color_swatch(stripped), False, False, 0)
            lbl = label(preview, "wc-preview")
            lbl.set_line_wrap(True)
            lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            lbl.set_lines(4)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_max_width_chars(40)
            if self._looks_like_code(stripped):
                add_css(lbl, "wc-mono")
            top.pack_start(lbl, True, True, 0)
            body.pack_start(top, False, False, 0)
            if LINK_RE.match(stripped):
                meta.append("🔗 Link")
            elif COLOR_RE.match(stripped):
                meta.append("🎨 Color")
            lines = text.count("\n") + 1
            meta.append(f"{len(text):,} chars" + (f" · {lines} lines" if lines > 1 else ""))
        row.static_meta = meta
        row.meta_lbl = label("", "wc-dim")
        row.meta_text = None
        body.pack_start(row.meta_lbl, False, False, 0)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.START)
        more = add_css(Gtk.Button(), "wc-iconbtn")
        more.add(label("⋯", xalign=0.5))
        more.set_tooltip_text("More")
        more.set_can_focus(False)
        more.connect("clicked", lambda b: self.popup_item_menu(item, b))
        side.pack_start(more, False, False, 0)
        pin = add_css(Gtk.Button(), "wc-iconbtn")
        if item["pinned"]:
            add_css(pin, "wc-on")
        pin.add(label("📌" if item["pinned"] else "📍", xalign=0.5))
        pin.set_tooltip_text("Unpin" if item["pinned"] else "Pin (keeps it after Clear all)")
        pin.set_can_focus(False)
        pin.connect("clicked", lambda *_: self.history.set_pinned(item, not item["pinned"]))
        side.pack_start(pin, False, False, 0)
        box.pack_end(side, False, False, 0)
        row.show_all()
        return row

    def update_meta(self, row, index):
        text = "  ·  ".join(row.static_meta + [ago(row.item["ts"])] + ([f"Alt+{index + 1}"] if index < 9 else []))
        if text != row.meta_text:
            row.meta_text = text
            row.meta_lbl.set_text(text)

    def popup_item_menu(self, item, widget, event=None):
        # menus are built on demand: building one per row made opening slow
        self._menu = self.item_menu(item)
        self._menu.attach_to_widget(widget, None)
        self._menu.popup_at_widget(widget, Gdk.Gravity.SOUTH_EAST, Gdk.Gravity.NORTH_EAST, event)

    @staticmethod
    def _looks_like_code(text):
        return bool(re.search(r"[{};]\s*$|^\s*(def |class |import |SELECT |<\w+|\$ )", text, re.M | re.I))

    @staticmethod
    def color_swatch(spec):
        rgba = Gdk.RGBA()
        rgba.parse(spec if len(spec) != 9 else spec[:7])
        area = Gtk.DrawingArea()
        area.set_size_request(22, 22)
        area.set_valign(Gtk.Align.START)

        def draw(_w, cr):
            cr.arc(11, 11, 10, 0, 6.2832)
            cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, 1)
            cr.fill_preserve()
            cr.set_source_rgba(0.5, 0.5, 0.5, 0.6)
            cr.set_line_width(1)
            cr.stroke()
        area.connect("draw", draw)
        return area

    def item_menu(self, item):
        m = Gtk.Menu()
        self._wire_menu(m)

        def add(text, fn):
            mi = Gtk.MenuItem(label=text)
            mi.connect("activate", lambda *_: fn())
            m.append(mi)

        add("Paste", lambda: self.paste_item(item))
        if item["kind"] == "text":
            t = item["text"]
            add("Paste in terminal (Ctrl+Shift+V)", lambda: self.paste_item(item, combo="ctrl+shift+v"))
            add("Copy only (don't paste)", lambda: self.paste_item(item, paste=False))
            if LINK_RE.match(t.strip()):
                url = t.strip() if "://" in t else "https://" + t.strip()
                add("Open link", lambda: (self.hide(), Gio.AppInfo.launch_default_for_uri(url, None)))
            sub = Gtk.Menu()
            for text, fn in (("UPPERCASE", str.upper), ("lowercase", str.lower), ("Title Case", str.title),
                             ("Trim spaces", str.strip),
                             ("Join into one line", lambda s: " ".join(s.split())),
                             ("Remove empty lines", lambda s: "\n".join(x for x in s.splitlines() if x.strip()))):
                mi = Gtk.MenuItem(label=text)
                mi.connect("activate", lambda _w, f=fn: self.paste_item(item, text=f(item["text"])))
                sub.append(mi)
            top = Gtk.MenuItem(label="Paste transformed")
            top.set_submenu(sub)
            m.append(top)
            add("Edit…", lambda: self.edit_item(item))
        else:
            add("Copy only (don't paste)", lambda: self.paste_item(item, paste=False))
            add("Save image as…", lambda: self.save_image(item))
        m.append(Gtk.SeparatorMenuItem())
        add("Unpin" if item["pinned"] else "Pin", lambda: self.history.set_pinned(item, not item["pinned"]))
        add("Delete", lambda: self.history.remove(item))
        m.show_all()
        return m

    def edit_item(self, item):
        self.modal += 1
        dlg = Gtk.Dialog(title="Edit clip", transient_for=self.win, modal=True)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK,
                        "Save & paste", Gtk.ResponseType.APPLY)
        dlg.set_default_size(460, 320)
        sw = Gtk.ScrolledWindow()
        tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, monospace=True)
        tv.get_buffer().set_text(item["text"])
        sw.add(tv)
        dlg.get_content_area().pack_start(sw, True, True, 0)
        dlg.show_all()
        resp = dlg.run()
        buf = tv.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
        dlg.destroy()
        self.modal -= 1
        if resp in (Gtk.ResponseType.OK, Gtk.ResponseType.APPLY) and text.strip():
            self.history.update_text(item, text)
            if resp == Gtk.ResponseType.APPLY:
                self.paste_item(item)
                return
        self.win.present_with_time(self._server_time())

    def save_image(self, item):
        self.modal += 1
        dlg = Gtk.FileChooserDialog(title="Save image", transient_for=self.win,
                                    action=Gtk.FileChooserAction.SAVE)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK)
        dlg.set_do_overwrite_confirmation(True)
        dlg.set_current_name(time.strftime("clip-%Y%m%d-%H%M%S.png", time.localtime(item["ts"])))
        pics = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
        if pics:
            dlg.set_current_folder(pics)
        if dlg.run() == Gtk.ResponseType.OK:
            import shutil
            shutil.copyfile(os.path.join(IMG_DIR, item["image"]), dlg.get_filename())
            self.toast("Image saved")
        dlg.destroy()
        self.modal -= 1

    def clear_all(self):
        n = sum(1 for i in self.history.items if not i["pinned"])
        self.history.clear()
        self.thumbs.clear()
        self.toast(f"Cleared {n} item{'s' if n != 1 else ''}" if n else "Nothing to clear")

    def on_filter(self, btn, key):
        if btn.get_active():
            self.filter = key
            self._limit = self.PAGE
            self.refresh()

    def _matches(self, item, query):
        return self._cat_ok(item, self.filter) and self._query_ok(item, query)

    @staticmethod
    def _query_ok(item, query):
        if not query:
            return True
        if item["kind"] == "image":
            return query in "image picture screenshot"
        return query in item["text"].lower()

    @staticmethod
    def _cat_ok(item, f):
        kind = item["kind"]
        if f == "pinned" and not item["pinned"]:
            return False
        if f == "image" and kind != "image":
            return False
        if f == "text" and kind != "text":
            return False
        if f == "link" and not (kind == "text" and LINK_RE.match(item["text"].strip())):
            return False
        if f == "text" and LINK_RE.match(item["text"].strip()):
            return False
        return True

    def _sync_rows(self):
        """Create rows only for new/changed items and put them in history order."""
        self._sync_id = 0
        wanted = []
        for item in self.history.items:
            sig = (item["hash"], item["pinned"])
            row = self.rows.get(item["id"])
            if row is None or row.sig != sig:
                row = self.make_row(item)
                row.sig = sig
                self.rows[item["id"]] = row
            wanted.append(row)
        for i, row in enumerate(wanted):
            if self.listbox.get_row_at_index(i) is not row:
                if row.get_parent() is not None:
                    self.listbox.remove(row)
                self.listbox.insert(row, i)
        keep = set(wanted)
        for child in self.listbox.get_children():
            if child not in keep:
                self.listbox.remove(child)
        live = {i["id"] for i in self.history.items}
        for key in [k for k in self.rows if k not in live]:
            del self.rows[key]
        self._dirty = False
        return False

    def refresh(self):
        if self._dirty:
            self._sync_rows()
        if not self.win.get_visible():
            return
        self._query = self.search.get_text().strip().lower()
        matches = [i for i in self.history.items if self._matches(i, self._query)]
        self._has_more = len(matches) > self._limit
        self.visible_items = matches[:self._limit]
        self._shown = {i["id"] for i in self.visible_items}
        self.listbox.invalidate_filter()
        for idx, item in enumerate(self.visible_items):
            row = self.rows.get(item["id"])
            if row is not None:
                self.update_meta(row, idx)
        query_only = [i for i in self.history.items if self._query_ok(i, self._query)]
        for key, (lbl, text) in self.cat_labels.items():
            n = sum(1 for i in query_only if self._cat_ok(i, key))
            lbl.set_text(f"{text} {n}" if n else text)
        if self.visible_items:
            self.list_stack.set_visible_child_name("list")
        else:
            self.list_stack.set_visible_child_name("empty")
            if self.config["paused"]:
                self.empty_title.set_text("Recording is paused")
                self.empty_sub.set_text("Turn it back on from ⚙ or the tray icon.")
            elif self._query or self.filter != "all":
                self.empty_title.set_text("No matches")
                self.empty_sub.set_text("Try another search or filter.")
            else:
                self.empty_title.set_text("Nothing here yet")
                self.empty_sub.set_text("Copy text or images and they'll show up here.\n"
                                        "Press Super+V any time to open this.")
        self.update_status()

    def on_scroll(self, adj):
        if self._has_more and adj.get_value() + adj.get_page_size() > adj.get_upper() - 300:
            self._limit += self.PAGE
            self.refresh()

    def _on_history_changed(self):
        live = {i["hash"] for i in self.history.items}
        for h in [h for h in self.thumbs if h not in live]:
            del self.thumbs[h]
        self._dirty = True
        if self.win.get_visible():
            focused = self._focused_index()
            self.refresh()
            if focused is not None and self.visible_items:
                self.focus_index(min(focused, len(self.visible_items) - 1))
        elif not self._sync_id:
            # prepare rows in the background so the next open is instant
            self._sync_id = GLib.idle_add(self._sync_rows, priority=GLib.PRIORITY_LOW)

    # ------------------------------------------------------------------ status / toast

    def update_status(self):
        if not hasattr(self, "status"):
            return
        bits = []
        if self.config["paused"]:
            bits.append("⏸ Paused")
        bits.append("↵ paste · Del remove · Ctrl+P pin · Ctrl+Tab switch")
        if not (self.config["auto_paste"] and self.paster.available):
            bits.append("then Ctrl+V")
        self.status.set_text("   ".join(bits))
        if hasattr(self, "menu_pause") and self.menu_pause.get_active() != self.config["paused"]:
            self.menu_pause.set_active(self.config["paused"])
        if hasattr(self, "tray_pause") and self.tray_pause.get_active() != self.config["paused"]:
            self.tray_pause.set_active(self.config["paused"])

    def toast(self, text):
        self.toast_label.set_text(text)
        self.toast_box.show()
        self.toast_label.show()
        if self._toast_id:
            GLib.source_remove(self._toast_id)

        def done():
            self._toast_id = 0
            self.toast_box.hide()
            return False
        self._toast_id = GLib.timeout_add(1600, done)

    # ------------------------------------------------------------------ keyboard

    def _focused_index(self):
        w = self.win.get_focus()
        while w is not None and not isinstance(w, Gtk.ListBoxRow):
            w = w.get_parent()
        if w is None or not hasattr(w, "item"):
            return None
        return next((i for i, it in enumerate(self.visible_items) if it is w.item), None)

    def focus_index(self, idx):
        if idx is None or idx < 0:
            return
        if idx < len(self.visible_items):
            row = self.rows.get(self.visible_items[idx]["id"])
            if row:
                row.grab_focus()

    def activate_index(self, idx):
        if 0 <= idx < len(self.visible_items):
            self.paste_item(self.visible_items[idx])

    def on_search_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Down:
            self.focus_index(0)
            return True
        return False

    def on_key(self, _w, ev):
        key, state = ev.keyval, ev.state & Gtk.accelerator_get_default_mod_mask()
        ctrl, alt = state & Gdk.ModifierType.CONTROL_MASK, state & Gdk.ModifierType.MOD1_MASK
        if key == Gdk.KEY_Escape:
            if self.search.get_text():
                self.search.set_text("")
            else:
                self.hide()
            return True
        if ctrl and key in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Page_Down, Gdk.KEY_Page_Up):
            order = [k for k, _ in self.CATEGORIES]
            step = -1 if key in (Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Page_Up) else 1
            self.cat_buttons[order[(order.index(self.filter) + step) % len(order)]].set_active(True)
            return True
        if alt and Gdk.KEY_1 <= key <= Gdk.KEY_9:
            self.activate_index(key - Gdk.KEY_1)
            return True
        if ctrl and key == Gdk.KEY_f:
            self.search.grab_focus()
            return True
        idx = self._focused_index()
        if idx is not None and idx < len(self.visible_items):
            item = self.visible_items[idx]
            if key == Gdk.KEY_Delete:
                self.history.remove(item)
                return True
            if ctrl and key == Gdk.KEY_p:
                self.history.set_pinned(item, not item["pinned"])
                return True
            if ctrl and key == Gdk.KEY_c:
                self.paste_item(item, paste=False)
                return True
            if key in (Gdk.KEY_Menu,) or (state & Gdk.ModifierType.SHIFT_MASK and key == Gdk.KEY_F10):
                self.popup_item_menu(item, self.listbox.get_row_at_index(idx), ev)
                return True
            # typing while a row is focused starts a search
            ch = Gdk.keyval_to_unicode(key)
            if ch and not ctrl and not alt and chr(ch).isprintable() and key != Gdk.KEY_space:
                self.search.grab_focus_without_selecting()
                return False
        return False

    # ------------------------------------------------------------------ show / hide

    def _server_time(self):
        gw = self.win.get_window()
        try:
            return GdkX11.x11_get_server_time(gw) if gw else Gdk.CURRENT_TIME
        except TypeError:
            return Gdk.CURRENT_TIME

    def _place(self):
        display = Gdk.Display.get_default()
        mon = None
        x = y = None
        try:
            _screen, x, y = display.get_default_seat().get_pointer().get_position()
            mon = display.get_monitor_at_point(x, y)
        except Exception:
            pass
        mon = mon or display.get_primary_monitor() or display.get_monitor(0)
        geo = mon.get_workarea()
        w, h = self.W, self.H
        if self.config["position"] == "remember" and self.config.get("last_pos"):
            nx, ny = self.config["last_pos"]
            mon = display.get_monitor_at_point(nx + w // 2, ny + 20) or mon
            geo = mon.get_workarea()
        elif self.config["position"] == "pointer" and x is not None:
            nx, ny = x - w // 2, y + 16
            if ny + h > geo.y + geo.height:
                ny = y - h - 16
        else:
            nx, ny = geo.x + (geo.width - w) // 2, geo.y + (geo.height - h) // 2
        nx = max(geo.x + 8, min(nx, geo.x + geo.width - w - 8))
        ny = max(geo.y + 8, min(ny, geo.y + geo.height - h - 8))
        self.win.move(nx, ny)

    def show(self, page=None):
        if not self.win.get_visible():
            self._limit = self.PAGE
            self.search.set_text("")
            self._place()
        self.win.show()
        self.refresh()
        self.win.present_with_time(self._server_time())
        if self.stack.get_visible_child_name() == "clipboard":
            if self.visible_items:
                self.list_scroller.get_vadjustment().set_value(0)
                self.focus_index(0)
            else:
                self.search.grab_focus()

    def hide(self):
        if self.win.get_visible():
            self.last_hide = time.monotonic()
            self._last_xy = self.win.get_position()
            self._dragging = False
            self.win.hide()

    def toggle(self):
        # pressing the hotkey while open first loses focus (which hides) — don't reopen
        if self.win.get_visible() and self.config["keep_open"] and not self.win.is_active():
            self.win.present_with_time(self._server_time())   # floating in the background: bring it forward
            self.focus_index(0)
        elif self.win.get_visible():
            self.hide()
        elif time.monotonic() - self.last_hide > 0.35:
            self.show()

    def on_focus_out(self, *_):
        if self.config["hide_on_blur"] and not self.config["keep_open"]:
            GLib.timeout_add(120, self._maybe_hide)
        return False

    def _maybe_hide(self):
        if self.modal == 0 and not self.win.is_active() and self.win.get_visible():
            self.hide()
        return False

    # ------------------------------------------------------------------ tray

    def build_tray(self):
        if AppIndicator is None:
            return
        ind = AppIndicator.Indicator.new("winclip", "edit-paste-symbolic",
                                         AppIndicator.IndicatorCategory.APPLICATION_STATUS)
        ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        ind.set_title(APP_NAME)
        m = Gtk.Menu()
        show = Gtk.MenuItem(label="Show clipboard  (Super+V)")
        show.connect("activate", lambda *_: GLib.timeout_add(150, lambda: (self.show("clipboard"), False)[1]))
        m.append(show)
        m.append(Gtk.SeparatorMenuItem())
        self.tray_pause = self._check_item(m, "Pause recording", "paused")
        clear = Gtk.MenuItem(label="Clear history (keeps pinned)")
        clear.connect("activate", lambda *_: self.clear_all())
        m.append(clear)
        m.append(Gtk.SeparatorMenuItem())
        q = Gtk.MenuItem(label="Quit WinClip")
        q.connect("activate", lambda *_: self.app.quit())
        m.append(q)
        m.show_all()
        ind.set_menu(m)
        ind.set_secondary_activate_target(show)
        self.indicator = ind

    def shutdown(self):
        self.history.flush()
        self.paster.close()


# ----------------------------------------------------------------------------- application


def print_command_output(cmdline, message):
    if hasattr(cmdline, "print_literal"):
        cmdline.print_literal(message)
    else:
        # Older GLib exposes only the virtual method through PyGObject.
        cmdline.do_print_literal(cmdline, message)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.ui = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()
        self.ui = WinClip(self)
        for name, fn in (("toggle", self.ui.toggle), ("show", self.ui.show), ("hide", self.ui.hide),
                         ("quit", self.quit)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda *_a, f=fn: f())
            self.add_action(act)
        for sig in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda *_: (self.quit(), True)[1])

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        cmd = args[0] if args else "--toggle"
        ui = self.ui
        if cmd in ("--daemon", "--background"):
            pass
        elif cmd == "--show":
            ui.show("clipboard")
        elif cmd == "--hide":
            ui.hide()
        elif cmd == "--setup-shortcut":
            print_command_output(cmdline, "Super+V set.\n" if setup_shortcut() else "GNOME not found.\n")
        elif cmd == "--remove-shortcut":
            remove_shortcut()
            ui.config["shortcut_done"] = True   # don't re-add on next start
            ui.save_config()
            print_command_output(cmdline, "Super+V shortcut removed.\n")
        elif cmd == "--quit":
            self.quit()
        elif cmd in ("-h", "--help"):
            print_command_output(cmdline, "usage: winclip [--toggle|--show|--hide|--daemon|--quit|--setup-shortcut|--remove-shortcut]\n")
        else:
            ui.toggle()
        return 0

    def do_shutdown(self):
        if self.ui:
            self.ui.shutdown()
        Gtk.Application.do_shutdown(self)


def main():
    return App().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
