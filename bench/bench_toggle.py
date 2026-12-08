"""Latency from SIGUSR1 to the panel's X window being mapped/unmapped.

Usage: python3 -I bench/bench_toggle.py PID RUNS
  PID: $(systemctl --user show -p MainPID --value notepanel)
The panel must have been shown at least once (its window has to exist); it
toggles on screen RUNS times. Waits on X events via libX11, no polling.
"""
import ctypes, os, select, signal, statistics, subprocess, sys, time
pid = int(sys.argv[1]); runs = int(sys.argv[2])
x = ctypes.CDLL("libX11.so.6")
x.XOpenDisplay.restype = ctypes.c_void_p
x.XOpenDisplay.argtypes = [ctypes.c_char_p]
for f in ("XSelectInput", "XNextEvent", "XPending", "XConnectionNumber", "XFlush"):
    getattr(x, f).argtypes = [ctypes.c_void_p] + ([ctypes.c_ulong, ctypes.c_long] if f == "XSelectInput" else [ctypes.c_void_p] if f == "XNextEvent" else [])
dpy = x.XOpenDisplay(None)

# Find the panel's top-level client window via _NET_WM_PID.
out = subprocess.run(["xprop", "-root", "_NET_CLIENT_LIST"], capture_output=True, text=True).stdout
wins = [int(w.strip().rstrip(","), 16) for w in out.split("#")[1].split(",")] if "#" in out else []
win = None
for w in wins:
    p = subprocess.run(["xprop", "-id", hex(w), "_NET_WM_PID"], capture_output=True, text=True).stdout
    if p.strip().endswith(str(pid)):
        win = w
if win is None:
    # Hidden windows aren't in _NET_CLIENT_LIST: search the tree for one with that pid.
    tree = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True).stdout
    for line in tree.splitlines():
        tok = line.strip().split()
        if tok and tok[0].startswith("0x") and "main.py" in line.lower():
            w = int(tok[0], 16)
            p = subprocess.run(["xprop", "-id", hex(w), "_NET_WM_PID"], capture_output=True, text=True).stdout
            if p.strip().endswith(str(pid)):
                win = w; break
if win is None:
    sys.exit("panel window not found (show it once first)")

x.XSelectInput(dpy, win, 1 << 17)  # StructureNotifyMask
x.XFlush(dpy)
fd = x.XConnectionNumber(dpy)
ev = ctypes.create_string_buffer(192)

def wait_for(evtype, t0, timeout=3.0):
    while True:
        while x.XPending(dpy):
            x.XNextEvent(dpy, ev)
            if ctypes.c_int.from_buffer(ev).value == evtype:
                return (time.perf_counter() - t0) * 1000
        left = timeout - (time.perf_counter() - t0)
        if left <= 0:
            return None
        select.select([fd], [], [], left)

def is_mapped():
    o = subprocess.run(["xwininfo", "-id", hex(win)], capture_output=True, text=True).stdout
    return "IsViewable" in o

if is_mapped():  # start from hidden
    os.kill(pid, signal.SIGUSR1); time.sleep(0.8)
    while x.XPending(dpy): x.XNextEvent(dpy, ev)

show, hide = [], []
for _ in range(runs):
    t0 = time.perf_counter(); os.kill(pid, signal.SIGUSR1)
    show.append(wait_for(19, t0))           # MapNotify
    time.sleep(0.6)                          # let it settle, past the 80ms re-geometry
    t0 = time.perf_counter(); os.kill(pid, signal.SIGUSR1)
    hide.append(wait_for(18, t0))           # UnmapNotify
    time.sleep(0.6)                          # past the 300ms show cooldown

def rep(name, xs):
    ok = [v for v in xs if v is not None]
    print(f"{name}: n={len(ok)}/{len(xs)} median={statistics.median(ok):.1f}ms "
          f"min={min(ok):.1f} max={max(ok):.1f} p90={sorted(ok)[int(len(ok)*.9)-1]:.1f}")
print(f"window {hex(win)}")
rep("show (SIGUSR1 -> MapNotify)", show)
rep("hide (SIGUSR1 -> UnmapNotify)", hide)
