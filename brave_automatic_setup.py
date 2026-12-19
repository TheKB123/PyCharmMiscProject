"""Automated Brave Browser window setup for Windows.

What this script does when you run it:

1. Launches Brave (with a dedicated automation profile, so the Chrome DevTools
   Protocol debug port is guaranteed to be available even if your personal Brave
   instance is already running with a different profile).
2. Resizes the FIRST window to a configured resolution and pins it to the LEFT
   corner of the screen, stretched top-to-bottom (full work-area height, i.e.
   covering the screen but not the taskbar).
3. Uses the DevTools Protocol (``/json/list``) to find every open tab whose URL
   matches the configured site tags (domain keywords). Each matched site is
   duplicated ``duplicate_copies`` times and all duplicates are opened grouped
   together in a SECOND, separate top-level window (created via the browser's
   own ``--new-window`` CLI flag - the only reliable way to put tabs into a new
   window; CDP alone cannot move tabs between top-level windows).
4. Moves/resizes the second window adjacent to the first one (or centered / at
   explicit coordinates - see ``SetupConfig.window2_position``), also stretched
   top-to-bottom.

Both windows are brought to the foreground and placed side by side so they do
not overlap each other.

Only the Python standard library is used (ctypes Win32 calls + urllib for the
CDP HTTP endpoints). Windows-only.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


@dataclass
class SetupConfig:
    """All tunables live here. Edit this instance (``CONFIG``) to customize."""

    # --- browser -------------------------------------------------------
    # None -> auto-detect in the common install locations below.
    brave_exe: str | None = None
    # Dedicated profile for the automation so --remote-debugging-port is always
    # honoured (flags are ignored when an existing instance owns the profile).
    profile_dir: str = os.path.join(
        os.path.expanduser("~"), ".brave_automatic_setup_profile"
    )
    cdp_port: int = 9223
    startup_timeout: float = 30.0   # seconds to wait for browser / CDP
    poll_interval: float = 0.4       # seconds between polling steps

    # --- window 1 (primary, goes to the left corner) -----------------------
    window1_width: int = 960          # height is always the full work area
    initial_urls: list[str] = field(
        default_factory=lambda: ["https://example.com/", "https://example.org/"]
    )

    # --- window 2 (duplicate/group window) --------------------------------
    # "adjacent" -> immediately right of window 1, no overlap
    # "center"    -> horizontally centered on the primary screen
    # (x, y)      -> explicit top-left corner in physical pixels
    window2_position: str | tuple[int, int] = "adjacent"
    window2_width: int = 960

    # --- site tags -------------------------------------------------------
    # group label -> list of domain/keyword substrings.
    # Any open tab whose URL contains one of the keywords is treated as
    # belonging to that group; every matched URL is duplicated
    # ``duplicate_copies`` times into window 2.
    site_tags: dict[str, list[str]] = field(
        default_factory=lambda: {
            "examples": ["example.com", "example.org", "example.net"],
        }
    )
    duplicate_copies: int = 2          # copies created per matched site
    keep_on_top: bool = False           # True -> windows float above everything

    # Tabs opened in window 1 that match a tag are left where they are; only
    # the duplicates are moved into window 2. Set True if you want the matched
    # originals closed after duplication (they end up ONLY in window 2).
    close_originals_after_duplication: bool = False


CONFIG = SetupConfig()

# --------------------------------------------------------------------------- #
# Win32 helpers (ctypes)
# --------------------------------------------------------------------------- #

user32 = ctypes.windll.user32
shcore = ctypes.windll.shcore

# Declare argtypes so 64-bit HWND/LPARAM values are never truncated.
user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.SystemParametersInfoW.argtypes = [
    ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
]

SW_RESTORE = 9
SWP_SHOWWINDOW = 0x0040
HWND_TOP = 0
HWND_TOPMOST = -1

# Use the wintypes RECT everywhere so ctypes argtype checks are satisfied.
RECT = wintypes.RECT


def set_dpi_awareness() -> None:
    """Make coordinates physical pixels instead of DPI-virtualized."""
    try:
        shcore.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def get_work_area() -> tuple[int, int, int, int]:
    """Return the desktop work area (screen minus taskbar) as (l, t, r, b)."""
    r = RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


def brave_pids() -> set[int]:
    """PIDs of all running brave.exe processes."""
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq brave.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True,
    ).stdout
    pids: set[int] = set()
    for line in out.splitlines():
        parts = line.strip().strip('"').split('","')
        if len(parts) >= 2 and parts[0].lower() == "brave.exe":
            try:
                pids.add(int(parts[1]))
            except ValueError:
                pass
    return pids


def enum_brave_windows(pids: set[int]) -> dict[int, str]:
    """Map hwnd -> title for every visible Brave top-level window."""
    found: dict[int, str] = {}

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if pid.value in pids and cls.value.startswith("Chrome_WidgetWin"):
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                found[hwnd] = title.value
        return True

    user32.EnumWindows(cb, 0)
    return found


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def force_window_geometry(
    hwnd: int, x: int, y: int, w: int, h: int, insert_after: int = HWND_TOP,
    retries: int = 4,
) -> bool:
    """Restore, then force an exact window rect; verify and retry if needed."""
    for _ in range(retries):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.2)
        user32.SetWindowPos(
            hwnd, insert_after, x, y, w, h,
            SWP_SHOWWINDOW | 0x0010,  # + SWP_NOZORDER off -> use insert_after
        )
        time.sleep(0.2)
        if window_rect(hwnd) == (x, y, w, h):
            return True
    return window_rect(hwnd) == (x, y, w, h)


def wait_for(predicate, timeout: float, interval: float, what: str):
    """Poll ``predicate`` until truthy or timeout; return its value."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise TimeoutError(f"Timed out after {timeout:.0f}s waiting for {what}")


# --------------------------------------------------------------------------- #
# Chrome DevTools Protocol helpers (stdlib only)
# --------------------------------------------------------------------------- #


def cdp_base(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def cdp_ready(port: int, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"{cdp_base(port)}/json/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def cdp_wait_until_ready(port: int, timeout: float, interval: float) -> None:
    wait_for(lambda: cdp_ready(port), timeout, interval, "CDP debug endpoint")


def cdp_page_targets(port: int) -> list[dict]:
    """All open page targets (tabs) with their URLs."""
    with urllib.request.urlopen(f"{cdp_base(port)}/json/list", timeout=5) as r:
        targets = json.loads(r.read().decode())
    return [t for t in targets if t.get("type") == "page"]


def match_tagged_urls(
    targets: list[dict], site_tags: dict[str, list[str]]
) -> dict[str, list[str]]:
    """Group open tab URLs by the configured site tags they match."""
    matched: dict[str, list[str]] = {group: [] for group in site_tags}
    for target in targets:
        url = target.get("url", "")
        if not url.startswith(("http://", "https://")):
            continue
        for group, keywords in site_tags.items():
            if any(kw in url for kw in keywords):
                matched[group].append(url)
    return matched


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #


def find_brave_exe(configured: str | None) -> str:
    if configured:
        if os.path.isfile(configured):
            return configured
        raise FileNotFoundError(f"brave_exe not found: {configured}")
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        os.path.expandvars(r"%PROGRAMFILES%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        os.path.expandvars(r"%PROGRAMFILES(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError("Could not locate brave.exe; set SetupConfig.brave_exe")


def launch_brave(exe: str, config: SetupConfig, extra_args: list[str]) -> None:
    args = [
        exe,
        f"--user-data-dir={config.profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        f"--remote-debugging-port={config.cdp_port}",
    ] + extra_args
    subprocess.Popen(args)


def wait_for_new_window(before: set[int], config: SetupConfig) -> int:
    """Poll until a new visible Brave top-level window appears; return its hwnd."""
    def _poll() -> int | None:
        pids = brave_pids()
        current = enum_brave_windows(pids)
        new_hwnds = [h for h in current if h not in before]
        if not new_hwnds:
            return None
        # Give Chromium a moment to finish creating any sibling windows, then
        # pick the largest one (the real browser window).
        time.sleep(1.0)
        pids = brave_pids()
        current = enum_brave_windows(pids)
        new_hwnds = [h for h in current if h not in before]
        if not new_hwnds:
            return None
        return max(new_hwnds, key=lambda h: window_rect(h)[2] * window_rect(h)[3])

    return wait_for(_poll, config.startup_timeout, config.poll_interval,
                    "a new Brave window to appear")


def main() -> int:
    config = CONFIG
    set_dpi_awareness()

    exe = find_brave_exe(config.brave_exe)
    work_left, work_top, work_right, work_bottom = get_work_area()
    full_height = work_bottom - work_top  # stretch top-to-bottom, above taskbar

    print(f"[setup] Brave exe      : {exe}")
    print(f"[setup] Profile dir    : {config.profile_dir}")
    print(f"[setup] CDP port       : {config.cdp_port}")
    print(f"[setup] Work area      : {(work_left, work_top, work_right, work_bottom)}")

    browser_was_running = cdp_ready(config.cdp_port)

    # --- 1. launch window 1 (or reuse a running instance) ------------------
    before_windows = enum_brave_windows(brave_pids())
    if not browser_was_running:
        print("[setup] Launching window 1 ...")
        launch_brave(exe, config, [
            "--window-position=0,0",
            f"--window-size={config.window1_width},{full_height}",
            *config.initial_urls,
        ])
    else:
        print("[setup] Reusing Brave instance already running with the automation profile.")

    cdp_wait_until_ready(config.cdp_port, config.startup_timeout, config.poll_interval)
    print(f"[setup] CDP endpoint ready on port {config.cdp_port}.")

    if not browser_was_running:
        hwnd1 = wait_for_new_window(set(before_windows), config)
    else:
        pids = brave_pids()
        windows = enum_brave_windows(pids)
        if not windows:
            raise RuntimeError("No visible Brave window found to position.")
        hwnd1 = max(windows, key=lambda h: window_rect(h)[2] * window_rect(h)[3])

    # --- 2. pin window 1 to the left corner, full height -------------------
    ok1 = force_window_geometry(
        hwnd1, work_left, work_top, config.window1_width, full_height,
        insert_after=HWND_TOPMOST if config.keep_on_top else HWND_TOP,
    )
    print(f"[setup] Window 1 (left corner): rect={window_rect(hwnd1)} ok={ok1}")

    # --- 3. find tagged sites, duplicate them ------------------------------
    time.sleep(1.5)  # let the initial tabs register as CDP targets
    targets = cdp_page_targets(config.cdp_port)
    matched = match_tagged_urls(targets, config.site_tags)

    dup_urls: list[str] = []
    for group, urls in matched.items():
        # de-duplicate while preserving order
        unique_urls = list(dict.fromkeys(urls))
        copies = [u for u in unique_urls for _ in range(max(0, config.duplicate_copies))]
        print(f"[setup] Tag group {group!r}: {len(unique_urls)} matched site(s) "
              f"-> {len(copies)} duplicate(s) for window 2")
        dup_urls.extend(copies)

    # --- 4. open all duplicates grouped in a second separate window ---------
    if dup_urls:
        before_windows = set(enum_brave_windows(brave_pids()))
        launch_brave(exe, config, ["--new-window", *dup_urls])
        hwnd2 = wait_for_new_window(before_windows, config)

        # --- 5. place window 2 next to / centered relative to window 1 ------
        w1_left, w1_top, w1_w, _ = window_rect(hwnd1)
        if isinstance(config.window2_position, tuple):
            x2, y2 = config.window2_position
        elif str(config.window2_position).lower() == "center":
            x2 = work_left + (work_right - work_left - config.window2_width) // 2
            y2 = work_top
        else:  # "adjacent"
            x2 = w1_left + w1_w
            y2 = work_top
        ok2 = force_window_geometry(
            hwnd2, x2, y2, config.window2_width, full_height,
            insert_after=HWND_TOPMOST if config.keep_on_top else HWND_TOP,
        )
        print(f"[setup] Window 2 (duplicates)  : rect={window_rect(hwnd2)} ok={ok2}")

        if config.close_originals_after_duplication:
            # Close the original matched tabs via CDP (best-effort).
            for target in targets:
                if any(target.get("url") in urls for urls in matched.values()):
                    try:
                        urllib.request.urlopen(
                            f"{cdp_base(config.cdp_port)}/json/close/{target['id']}",
                            timeout=3,
                        ).read()
                    except Exception:
                        pass
            print("[setup] Closed original tagged tabs (close_originals_after_duplication).")
    else:
        print("[setup] No tabs matched the configured site tags; window 2 not created.")
        print(f"[setup] Open tabs seen: {[t.get('url', '')[:60] for t in targets]}")

    print("[setup] Done. Both windows stretched top-to-bottom, side by side, above the taskbar.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except TimeoutError as exc:
        print(f"[setup] ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        print(f"[setup] ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)