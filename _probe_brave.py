"""Throwaway probe: verify Brave/Chrome window + tab mechanics on this machine."""
import ctypes
import subprocess
import time
import urllib.request
import json

user32 = ctypes.windll.user32
shcore = ctypes.windll.shcore

# DPI awareness so coordinates are physical pixels
try:
    shcore.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception as e:
    print("dpi ctx fail", e)


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def work_area():
    r = RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def brave_pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq brave.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    pids = set()
    for line in out.splitlines():
        parts = line.strip().strip('"').split('","')
        if len(parts) >= 2 and parts[0].lower() == "brave.exe":
            try:
                pids.add(int(parts[1]))
            except ValueError:
                pass
    return pids


def enum_windows():
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in brave_pids_cache and cls.value.startswith("Chrome_WidgetWin"):
                r = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                found.append((hwnd, pid.value, cls.value, buf.value,
                              (r.left, r.top, r.right - r.left, r.bottom - r.top)))
        return True

    user32.EnumWindows(cb, 0)
    return found


brave_pids_cache = brave_pids()
print("pids:", len(brave_pids_cache))
print("work area:", work_area())
before = {w[0] for w in enum_windows()}
print("windows before:", [(w[3][:40], w[4]) for w in enum_windows()])

# --- launch a NEW WINDOW with 3 urls using a throwaway profile ---
urls = ["https://example.com/", "https://example.org/", "https://example.net/"]
args = ["--user-data-dir=C:\\Users\\Chris\\AppData\\Local\\Temp\\brave_probe_profile2",
          "--remote-debugging-port=9444", "--no-first-run", "--no-default-browser-check",
          "--new-window"] + urls
subprocess.Popen(["C:\\Users\\Chris\\AppData\\Local\\BraveSoftware\\Brave-Browser\\Application\\brave.exe"] + args)
time.sleep(8)
brave_pids_cache = brave_pids()
after = enum_windows()
new_hwnds = [w for w in after if w[0] not in before]
print("\nNEW WINDOWS:", len(new_hwnds))
for w in new_hwnds:
    print("  hwnd=%s pid=%s cls=%s title=%r rect=%s" % w)

# --- check debug port + /json/list + /json/new ---
try:
    print("\n/json/version:", urllib.request.urlopen("http://127.0.0.1:9444/json/version", timeout=5).read()[:120])
    targets = json.loads(urllib.request.urlopen("http://127.0.0.1:9444/json/list", timeout=5).read())
    print("targets:", [(t["type"], t["url"][:50]) for t in targets])
except Exception as e:
    print("debug err", e)

# --- try resizing the new window via Win32 ---
if new_hwnds:
    hwnd = new_hwnds[0][0]
    user32.ShowWindow(hwnd, 1)  # SW_RESTORE
    time.sleep(0.5)
    ok = user32.MoveWindow(hwnd, 10, 10, 640, 480, True)
    time.sleep(0.5)
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    print("\nMoveWindow ok=%s -> rect=%s" % (bool(ok), (r.left, r.top, r.right - r.left, r.bottom - r.top)))
    # close it again
    user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    print("closed test window")