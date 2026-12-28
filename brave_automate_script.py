#!/usr/bin/env python3
"""Parse Brave session files, open matching tabs in a separate window, and tile windows side-by-side."""

import os
import time
import shutil
import struct
import ctypes
from ctypes import wintypes
import subprocess
import platform
import tempfile
from urllib.parse import urlparse

# ── Configurare Domenii ─────────────────────────────────────────────────────
DOMAINS = [
    "pbinfo.ro",
    "infoarena.ro",
    "kilonova.ro",
    "codeforces.com",
    "leetcode.com",
    "neetcode.com",
    "algolymp.com",
    "hackerrank.com"
]

# ── Constante Pozitionare Ferestre (Valori intre 0.0 si 1.0 din ecran) ──────
# Fereastra 1 (principala)
WIN1_START_X_RATIO = 0.00   # 0.00 = incepe chiar din marginea stanga a ecranului
WIN1_WIDTH_RATIO   = 0.50   # 0.50 = ocupa 50% din latimea ecranului (ex: 0.35, 0.50, 0.60)

# Fereastra 2 (noua fereastra cu tab-urile filtrate)
WIN2_START_X_RATIO = 0.35   # 0.50 = incepe exact de la jumatatea ecranului (lipita de Fereastra 1)
WIN2_WIDTH_RATIO   = 0.45   # 0.50 = ocupa restul de 50% pana in dreapta

# Margini verticale (in pixeli)
TOP_MARGIN_PX      = 0      # Distanta fata de marginea de sus (0 = lipit de sus)
BOTTOM_MARGIN_PX   = 0      # Distanta fata de bara de taskbar (0 = lipit de taskbar)
COMPENSATE_WIN_SHADOW = True
# ────────────────────────────────────────────────────────────────────────────

# ────────────────────────────────────────────────────────────────────────────

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]

def get_work_area():
    """Returneaza coordonatele ecranului util (fara bara de taskbar)."""
    rect = RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top

def is_brave_process(pid):
    """Verifica daca PID-ul apartine procesului brave.exe."""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h_process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h_process:
        return False
    try:
        buf_size = wintypes.DWORD(260)
        buf = ctypes.create_unicode_buffer(260)
        if kernel32.QueryFullProcessImageNameW(h_process, 0, buf, ctypes.byref(buf_size)):
            return buf.value.lower().endswith("brave.exe")
    finally:
        kernel32.CloseHandle(h_process)
    return False

def get_brave_windows():
    """Gaseste toate ferestrele principale Brave (inclusiv daca sunt minimizate)."""
    hwnds = []

    def enum_cb(hwnd, _):
        # Ignoram ferestrele nevizibile de sistem (dar pastram ferestrele minimizate)
        if not user32.IsWindowVisible(hwnd):
            return True

        class_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_buf, 256)
        if class_buf.value != "Chrome_WidgetWin_1":
            return True

        # Ferestrele principale de browser au intotdeauna un titlu (ex: "New Tab - Brave")
        if user32.GetWindowTextLengthW(hwnd) == 0:
            return True

        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if is_brave_process(pid.value):
            hwnds.append(hwnd)

        return True

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
    return hwnds

def position_window(hwnd, x, y, width, height):
    """Restaureaza fereastra din FullScreen/Minimizat si o fixeaza la coordonatele exacte."""
    SW_RESTORE = 9
    SWP_NOZORDER = 0x0004
    SWP_SHOWWINDOW = 0x0040
    SWP_FRAMECHANGED = 0x0020

    if COMPENSATE_WIN_SHADOW:
        x -= 7
        width += 14
        height += 7

    # Restaureaza fereastra daca este minimizata sau maximizata
    user32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.05)

    user32.SetWindowPos(
        hwnd, 0,
        int(x), int(y), int(width), int(height),
        SWP_NOZORDER | SWP_SHOWWINDOW | SWP_FRAMECHANGED
    )

# ── Functii Parsare Sesiune Brave ───────────────────────────────────────────
def read_locked_file(path):
    temp_dir = tempfile.gettempdir()
    temp_path = os.path.join(temp_dir, f"brave_session_{int(time.time())}.tmp")
    shutil.copy2(path, temp_path)
    try:
        with open(temp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

def get_brave_profile_dir():
    return os.path.expandvars(
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data\Default"
    )

def find_latest_session_file(profile_dir):
    sessions_dir = os.path.join(profile_dir, "Sessions")
    if os.path.isdir(sessions_dir):
        files = [f for f in os.listdir(sessions_dir) if f.startswith("Session_")]
        if files:
            files.sort(key=lambda f: os.path.getmtime(os.path.join(sessions_dir, f)), reverse=True)
            return os.path.join(sessions_dir, files[0])

    last_session = os.path.join(profile_dir, "Last Session")
    if os.path.isfile(last_session):
        return last_session
    return None

def align4(n):
    return (n + 3) & ~3

def parse_snss(data):
    if data[:4] != b"SNSS":
        raise ValueError(f"Bad magic: {data[:4]!r}")

    offset = 8
    tabs = {}

    while offset + 3 <= len(data):
        cmd_size = struct.unpack_from("<H", data, offset)[0]
        offset += 2

        if cmd_size < 1 or offset + cmd_size > len(data):
            break

        cmd_id = data[offset]
        payload = data[offset + 1: offset + cmd_size]
        offset += cmd_size

        if cmd_id == 16 and len(payload) >= 4:
            closed_tab_id = struct.unpack_from("<I", payload, 0)[0]
            tabs.pop(closed_tab_id, None)
            continue

        if cmd_id == 7 and len(payload) >= 8:
            tab_id, nav_index = struct.unpack_from("<II", payload, 0)
            if tab_id in tabs:
                tabs[tab_id]["current_index"] = nav_index
            continue

        if cmd_id == 6:
            try:
                p = 0
                payload_size = struct.unpack_from("<I", payload, p)[0]; p += 4
                tab_id = struct.unpack_from("<I", payload, p)[0]; p += 4
                nav_index = struct.unpack_from("<I", payload, p)[0]; p += 4

                url_len = struct.unpack_from("<I", payload, p)[0]; p += 4
                if url_len > 500000 or p + url_len > len(payload):
                    continue
                url = payload[p:p + url_len].decode("utf-8", errors="replace")
                p += align4(url_len)

                title_len = struct.unpack_from("<I", payload, p)[0]; p += 4
                title_bytes = title_len * 2
                if p + title_bytes > len(payload):
                    title = ""
                else:
                    title = payload[p:p + title_bytes].decode("utf-16-le", errors="replace")
                    p += align4(title_bytes)

                if tab_id not in tabs:
                    tabs[tab_id] = {"current_index": nav_index, "history": {}}

                tabs[tab_id]["history"][nav_index] = (url, title)
                tabs[tab_id]["current_index"] = nav_index
            except (struct.error, IndexError):
                continue

    active_tabs = []
    for tab_id, info in tabs.items():
        curr_idx = info["current_index"]
        if curr_idx in info["history"]:
            url, title = info["history"][curr_idx]
            if url.startswith("http"):
                active_tabs.append((url, title))
        elif info["history"]:
            last_idx = max(info["history"].keys())
            url, title = info["history"][last_idx]
            if url.startswith("http"):
                active_tabs.append((url, title))

    return active_tabs

def filter_by_domain(tabs, domains):
    out = []
    seen_urls = set()
    for url, title in tabs:
        if url in seen_urls:
            continue
        host = urlparse(url).hostname or ""
        if any(host == d or host.endswith("." + d) for d in domains):
            seen_urls.add(url)
            out.append((url, title))
    return out

def get_brave_executable():
    possible_paths = [
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    ]
    for path in possible_paths:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError("Nu am gasit brave.exe.")

def main():
    if platform.system() != "Windows":
        print("Acest script este optimizat pentru Windows.")
        return

    profile = get_brave_profile_dir()
    session_file = find_latest_session_file(profile)

    if not session_file:
        print(f"Nu am gasit niciun fisier de sesiune in {profile}")
        return

    data = read_locked_file(session_file)
    tabs = parse_snss(data)
    filtered = filter_by_domain(tabs, DOMAINS)

    if not filtered:
        print("Niciun tab nu corespunde domeniilor din lista.")
        return

    urls = [url for url, _ in filtered]
    print(f"Am gasit {len(urls)} pagini:")
    for url, title in filtered:
        print(f"  - [{title}] {url}")

    brave = get_brave_executable()

    # 1. Detectam ferestrele Brave deja deschise
    existing_windows = get_brave_windows()

    # Daca Brave nu era deschis deloc cand ai pornit scriptul, deschidem prima fereastra standard
    if not existing_windows:
        print("\nBrave nu era pornit. Deschid mai intai fereastra principala...")
        subprocess.Popen([brave])
        for _ in range(40):
            time.sleep(0.25)
            existing_windows = get_brave_windows()
            if existing_windows:
                break

    print(f"Ferestre Brave initiale detectate: {len(existing_windows)}")

    # 2. Calculam coordonatele ecranului util pe baza procentelor alese
    work_x, work_y, work_w, work_h = get_work_area()
    win_y = work_y + TOP_MARGIN_PX
    win_h = work_h - TOP_MARGIN_PX - BOTTOM_MARGIN_PX

    left_x = work_x + int(work_w * WIN1_START_X_RATIO)
    left_w = int(work_w * WIN1_WIDTH_RATIO)

    right_x = work_x + int(work_w * WIN2_START_X_RATIO)
    right_w = int(work_w * WIN2_WIDTH_RATIO)

    # 3. Lansam fereastra NOUA separata cu profil dedicat (curatat de sesiuni vechi)
    temp_profile = os.path.join(tempfile.gettempdir(), "BraveSeparateSessionProfile")

    # Stergem fisierele de sesiune vechi din profilul temporar ca sa nu restaureze tab-uri anterioare
    temp_sessions_dir = os.path.join(temp_profile, "Default", "Sessions")
    if os.path.isdir(temp_sessions_dir):
        shutil.rmtree(temp_sessions_dir, ignore_errors=True)

    cmd = [
              brave,
              f"--user-data-dir={temp_profile}",
              "--no-first-run",
              "--no-default-browser-check",
              "--hide-crash-restore-bubble",
              "--new-window"
          ] + urls
    subprocess.Popen(cmd)

    # 4. Asteptam aparitia noii ferestre (maxim 10 secunde)
    new_hwnd = None
    existing_set = set(existing_windows)
    for _ in range(50):
        time.sleep(0.2)
        current_windows = get_brave_windows()
        diff = [w for w in current_windows if w not in existing_set]
        if diff:
            new_hwnd = diff[0]
            break

    # 5. Pozitionam prima fereastra (stanga) si noua fereastra (dreapta)
    if existing_windows:
        print(f"Pozitionez fereastra 1 (Stanga): X={left_x}, Y={win_y}, W={left_w}, H={win_h}")
        position_window(existing_windows[0], left_x, win_y, left_w, win_h)
    else:
        print("Atentie: Nu am gasit prima fereastra Brave pentru pozitionare.")

    if new_hwnd:
        time.sleep(0.4)
        print(f"Pozitionez fereastra 2 (Dreapta): X={right_x}, Y={win_y}, W={right_w}, H={win_h}")
        position_window(new_hwnd, right_x, win_y, right_w, win_h)
        print("\nSucces: Ambele ferestre au fost deschise si pozitionate!")
    else:
        print("\nEroare: Nu am detectat noua fereastra Brave in timpul alocat.")

if __name__ == "__main__":
    main()