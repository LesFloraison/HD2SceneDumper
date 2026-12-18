"""Keep a Studio server tied to its app windows, independently of page timers."""
from contextlib import contextmanager
import logging
import os
import threading
import time

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_callback, wintypes.LPARAM]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, wintypes.LPDWORD]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD


def window_owner(hwnd):
    pid = wintypes.DWORD()
    tid = _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return (pid.value, tid) if tid else None


def find_window(marker):
    # Chrome and Edge can add a suffix to the page title. Only match the
    # temporary per-page marker, never the private URL or a shared browser PID.
    matches = []
    title = ctypes.create_unicode_buffer(256)

    @_callback
    def visit(hwnd, _):
        if _user32.GetWindowTextW(hwnd, title, len(title)) and f"[{marker}]" in title.value:
            matches.append(hwnd)
        return True

    _user32.EnumWindows(visit, 0)
    return matches[0] if len(matches) == 1 else None


class StudioWindows:
    STARTUP_GRACE = 60
    CLOSE_GRACE = 5

    def __init__(self):
        self.lock = threading.Lock()
        self.windows = {}
        self.connections = 0
        self.deadline = time.monotonic() + self.STARTUP_GRACE

    def opening(self):
        # A reopen during shutdown needs time to load the registration script.
        with self.lock:
            self.deadline = max(self.deadline, time.monotonic() + self.CLOSE_GRACE)

    @contextmanager
    def connection(self):
        # Covers both the registration handshake and ordinary browser tabs
        # which do not own a top-level window of their own.
        with self.lock:
            self.connections += 1
        try:
            yield
        finally:
            with self.lock:
                self.connections -= 1
                self.deadline = time.monotonic() + self.CLOSE_GRACE

    def attach(self, marker):
        if not marker or os.name != "nt":
            return False
        # The browser UI thread can lag slightly behind document.title.
        for _ in range(20):
            hwnd = find_window(marker)
            owner = window_owner(hwnd) if hwnd else None
            if owner:
                with self.lock:
                    self.windows[hwnd] = owner
                logging.info("Studio window attached (hwnd=%s)", hwnd)
                return True
            time.sleep(.1)
        logging.warning("Studio window not found, tracking its browser connection")
        return False

    def alive(self):
        with self.lock:
            for hwnd, owner in list(self.windows.items()):
                if window_owner(hwnd) != owner:
                    del self.windows[hwnd]
                    logging.info("Studio window closed (hwnd=%s)", hwnd)
                    self.deadline = time.monotonic() + self.CLOSE_GRACE
            return bool(self.windows or self.connections or time.monotonic() < self.deadline)
