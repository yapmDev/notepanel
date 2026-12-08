"""SIGUSR1 -> first top-level MapNotify on the root (the WM frame of a never-shown window).

Usage: python3 -I bench/first_show.py PID
Run right after `systemctl --user restart notepanel`, before the panel is
ever shown: it measures the first show, when the window is still unrealized.
Any other top-level window mapping meanwhile would be counted instead.
"""
import ctypes, os, select, signal, sys, time
pid = int(sys.argv[1])
x = ctypes.CDLL("libX11.so.6")
x.XOpenDisplay.restype = ctypes.c_void_p; x.XOpenDisplay.argtypes = [ctypes.c_char_p]
x.XDefaultRootWindow.restype = ctypes.c_ulong; x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
x.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
x.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
x.XPending.argtypes = x.XFlush.argtypes = x.XConnectionNumber.argtypes = [ctypes.c_void_p]
dpy = x.XOpenDisplay(None); root = x.XDefaultRootWindow(dpy)
x.XSelectInput(dpy, root, 1 << 19)  # SubstructureNotifyMask
x.XFlush(dpy); fd = x.XConnectionNumber(dpy); ev = ctypes.create_string_buffer(192)
while x.XPending(dpy): x.XNextEvent(dpy, ev)
t0 = time.perf_counter(); os.kill(pid, signal.SIGUSR1)
while time.perf_counter() - t0 < 5:
    select.select([fd], [], [], 0.05)
    while x.XPending(dpy):
        x.XNextEvent(dpy, ev)
        if ctypes.c_int.from_buffer(ev).value == 19:
            print(f"first show (SIGUSR1 -> MapNotify): {(time.perf_counter()-t0)*1000:.1f}ms"); sys.exit()
print("no map seen")
