import ctypes, time, urllib.request, subprocess, json

user32 = ctypes.windll.user32
ok = None
for fn, args in [("SetProcessDpiAwarenessContext", (-4,)), ("SetProcessDpiAwareness", (2,)), ("SetProcessDPIAware", ())]:
    try:
        f = getattr(ctypes.windll.user32, fn) if fn != "SetProcessDpiAwareness" else getattr(ctypes.windll.shcore, fn)
        f(*args)
        ok = fn
        break
    except Exception as e:
        pass
print("dpi awareness set via:", ok)


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


r = RECT(); user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)
print("work area (this process):", r.left, r.top, r.right - r.left, r.bottom - r.top)
print("SM_CXSCREEN/SM_CYSCREEN:", user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
print("GetDpiForSystem:", ctypes.windll.user32.GetDpiForSystem() if hasattr(ctypes.windll.user32, "GetDpiForSystem") else "n/a")

# Now: does --remote-debugging-port work when launched against the DEFAULT profile while Brave is running?
port = 9555
p = subprocess.Popen(["C:\\Users\\Chris\\AppData\\Local\\BraveSoftware\\Brave-Browser\\Application\\brave.exe",
                      f"--remote-debugging-port={port}", "--no-first-run"])
time.sleep(6)
try:
    v = urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=4).read()
    print("PORT SERVED -> attach to default profile works:", v[:80])
except Exception as e:
    print("PORT NOT served (expected if default profile already running):", type(e).__name__, e)