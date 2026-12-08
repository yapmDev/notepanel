"""End-to-end latency of the Super+N path: toggle_panel_trigger.sh -> window on screen.

Usage: python3 -I bench/bench_trigger.py RUNS
Works the same against either mode, so the two numbers are comparable:
  daemon:  systemctl --user start notepanel   (trigger sends SIGUSR1)
  --once:  systemctl --user stop notepanel    (trigger spawns main.py --once)
"Shown" is the first top-level MapNotify on the root window (the WM frame);
"closed" is the matching UnmapNotify plus, in --once mode, the process exiting.
Also samples the panel process's PSS while it's open. The panel toggles on
screen RUNS times; any other window mapping meanwhile would be counted instead.
"""
import ctypes, select, statistics, subprocess, sys, time
from pathlib import Path

runs = int(sys.argv[1])
TRIGGER = str(Path(__file__).resolve().parent.parent / "toggle_panel_trigger.sh")
MAP, UNMAP = 19, 18

x = ctypes.CDLL("libX11.so.6")
x.XOpenDisplay.restype = ctypes.c_void_p; x.XOpenDisplay.argtypes = [ctypes.c_char_p]
x.XDefaultRootWindow.restype = ctypes.c_ulong; x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
x.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
x.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
x.XPending.argtypes = x.XFlush.argtypes = x.XConnectionNumber.argtypes = [ctypes.c_void_p]
dpy = x.XOpenDisplay(None)
x.XSelectInput(dpy, x.XDefaultRootWindow(dpy), 1 << 19)  # SubstructureNotifyMask
x.XFlush(dpy)
fd = x.XConnectionNumber(dpy)
ev = ctypes.create_string_buffer(192)

def drain():
    while x.XPending(dpy):
        x.XNextEvent(dpy, ev)

def wait_for(evtype, t0, timeout=5.0):
    while True:
        while x.XPending(dpy):
            x.XNextEvent(dpy, ev)
            if ctypes.c_int.from_buffer(ev).value == evtype:
                return (time.perf_counter() - t0) * 1000
        left = timeout - (time.perf_counter() - t0)
        if left <= 0:
            return None
        select.select([fd], [], [], left)

def panel_pid():
    out = subprocess.run(["pgrep", "-f", r"^(/usr/bin/)?python3 [^ ]*notepanel/main\.py"],
                         capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else None

def pss_kb(pid):
    try:
        for line in open(f"/proc/{pid}/smaps_rollup"):
            if line.startswith("Pss:"):
                return int(line.split()[1])
    except OSError:
        return None

def trigger():
    # Popen, not run: the clock covers the script's own startup, as Super+N does.
    return subprocess.Popen([TRIGGER])

once = subprocess.run(["systemctl", "--user", "is-active", "-q", "notepanel"]).returncode != 0
print(f"mode: {'--once' if once else 'daemon'}")
if panel_pid() and once:
    sys.exit("a --once panel is already open; close it first")

show, close, gone, pss = [], [], [], []
for _ in range(runs):
    drain()
    t0 = time.perf_counter(); p = trigger()
    show.append(wait_for(MAP, t0))
    p.wait()
    time.sleep(0.7)  # past the 80ms re-geometry and the first paint
    pid = panel_pid()
    pss.append(pss_kb(pid) if pid else None)
    drain()
    t0 = time.perf_counter(); p = trigger()
    close.append(wait_for(UNMAP, t0))
    p.wait()
    if once:
        while panel_pid() and time.perf_counter() - t0 < 5:
            time.sleep(0.002)
        gone.append((time.perf_counter() - t0) * 1000)
    time.sleep(0.6)  # past the daemon's 300ms show cooldown

def rep(name, xs, unit="ms"):
    ok = sorted(v for v in xs if v is not None)
    if not ok:
        print(f"{name}: no data"); return
    print(f"{name}: n={len(ok)}/{len(xs)} median={statistics.median(ok):.1f}{unit} "
          f"min={ok[0]:.1f} max={ok[-1]:.1f}")

rep("show  (trigger -> MapNotify)", show)
rep("close (trigger -> UnmapNotify)", close)
if once:
    rep("close (trigger -> process exited)", gone)
rep("PSS while open", [v / 1024 if v else None for v in pss], "MB")
if not once:
    pid = panel_pid()
    print(f"PSS idle (daemon, hidden): {pss_kb(pid) / 1024:.1f}MB")
