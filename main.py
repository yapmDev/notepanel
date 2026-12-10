#!/usr/bin/env python3
import ctypes
# The process name top, ps and System Monitor show (/proc/<pid>/comm) — "python3"
# otherwise. PR_SET_NAME is 15; the kernel keeps at most 15 bytes. The command
# line is left alone.
ctypes.CDLL(None).prctl(15, b"notepanel", 0, 0, 0)

import os
# GTK4 renders with Vulkan or GL by default, which keeps the whole Mesa stack
# resident in a daemon that spends most of its life hidden. The cairo renderer
# draws the panel without anyone noticing; WebKit renders the preview in its
# own processes either way.
os.environ.setdefault("GSK_RENDERER", "cairo")
# JavaScriptCore claims SIGUSR1 for its GC by default, and the preview's
# WebView is created on demand — long after app.py has hooked SIGUSR1 as the
# toggle — so it would override that handler and the next toggle would
# segfault the process. Read once at JSC init, hence before any GTK import.
os.environ["JSC_SIGNAL_FOR_GC"] = "12"  # SIGUSR2

# The Wayland app_id GDK gives every window comes from the program name, which
# is "main.py" otherwise — so GNOME can't tell this app from any other main.py
# and shows it as an unknown "Main.py". This name is also the .desktop file's
# (dev.yapm.*.desktop), which is how the Shell gives the window its entry, icon
# and dock slot. Set before any window exists.
from gi.repository import GLib
GLib.set_prgname("dev.yapm.NotePanel")

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))

from app import NotesApp

if __name__ == "__main__":
    NotesApp().run()
