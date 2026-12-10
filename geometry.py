import gi
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib

import settings as settings_mod

# The size the panel opens at. Where it opens is the compositor's call — a
# native Wayland window can't place itself — so only the size is ours: the
# one the user last left it at, or else a share of the monitor it opens on.

# Mutter centers a window being mapped on its current monitor, the one under
# the pointer, and that monitor is the Shell's to know. The Focus Monitor
# extension (focus-monitor@yapmdev, ~/Projects/gnome-focus-monitor) answers
# over D-Bus (GetGeometry) on the Shell's own connection; without it,
# the first monitor GDK lists decides.
SHELL_BUS_NAME = "org.gnome.Shell"
SHELL_OBJECT_PATH = "/org/gnome/Shell/Extensions/FocusMonitor"
SHELL_INTERFACE = "dev.yapm.FocusMonitor1"
SHELL_TIMEOUT_MS = 250


def _monitor_size() -> tuple[int, int]:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            SHELL_BUS_NAME, SHELL_OBJECT_PATH, SHELL_INTERFACE, "GetGeometry",
            None, GLib.VariantType("(iiii)"), Gio.DBusCallFlags.NO_AUTO_START,
            SHELL_TIMEOUT_MS, None,
        )
        _x, _y, w, h = reply.unpack()
        if w > 0 and h > 0:
            return w, h
    except GLib.Error:
        pass
    monitors = Gdk.Display.get_default().get_monitors()
    if monitors.get_n_items():
        geo = monitors.get_item(0).get_geometry()
        return geo.width, geo.height
    return 1920, 1080


def get_target_size() -> tuple[int, int]:
    """(width, height) to open the panel at."""
    prefs = settings_mod.load_settings()
    if prefs["last_width"] and prefs["last_height"]:
        return prefs["last_width"], prefs["last_height"]
    mw, mh = _monitor_size()
    return (int(mw * prefs["width_percent"] / 100),
            int(mh * prefs["height_percent"] / 100))
