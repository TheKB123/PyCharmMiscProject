import json, time, urllib.request, subprocess, sys
import ctypes
from ctypes import wintypes

EXE = r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"
PORT = 9222

def cdp_http(path):
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=5) as r:
        return json.loads(r.read().decode())

# Count windows before
user32 = ctypes.windll.user32
EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

def count_brave_windows():
    result = []
    def cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if "Brave" in cls.value or "Chrome_WidgetWin" in cls.value:
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            result.append((hwnd, cls.value, buf.value, (r.left, r.top, r.right, r.bottom)))
        return True
    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return result

print("=== windows BEFORE ===")
for w in count_brave_windows():
    print("  ", w)

# Q1: pass duplicate URLs on command line while browser is running
dup_urls = ["https://example.com/", "https://example.com/", "https://example.org/"]
subprocess.Popen([EXE, "--new-window"] + dup_urls)
time.sleep(5)

print("=== windows AFTER --new-window with dups ===")
for w in count_brave_windows():
    print("  ", w)

pages = cdp_http("/json/list")
print("page targets now:", len(pages))
example_tabs = [p for p in pages if "example" in p.get("url","")]
print("example tabs:", len(example_tabs))
for p in example_tabs:
    print("   ", p.get("url"), "| type:", p.get("type"), "| attached:", p.get("webSocketDebuggerUrl","")[:60])
