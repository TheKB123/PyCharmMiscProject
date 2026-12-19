import ctypes
import subprocess
import time
import urllib.request
import json

user32 = ctypes.windll.user32

EXE = r"C:\Users\Chris\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe"
# duplicate the SAME url 3x plus 1 distinct -> how many tabs land in the new window?
urls = ["https://example.com/", "https://example.com/", "https://example.com/", "https://example.org/"]
subprocess.Popen([EXE, "--new-window", "--remote-debugging-port=9222"] + urls)
time.sleep(8)

try:
    targets = json.loads(urllib.request.urlopen("http://127.0.0.1:9222/json/list", timeout=4).read())
except Exception as e:
    print("CDP not reachable:", e)
    targets = []
print("cdp page targets:", [(t.get("url")) for t in targets if t.get("type") == "page"])


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_ssize_t)
found = []


def cb(hwnd, lp):
    if not user32.IsWindowVisible(hwnd):
        return True
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    if cls.value == "Chrome_WidgetWin_1" and "Brave" in buf.value:
        r = RECT()
        user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
        found.append((hwnd, buf.value, (r.left, r.top, r.right, r.bottom)))
    return True


user32.EnumWindows(EnumWindowsProc(cb), 0)
print("visible Brave browser windows:", len(found))
for f in found:
    print("  ", f)