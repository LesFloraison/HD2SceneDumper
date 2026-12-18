"""Studio lifetime checks without opening a browser or running jobs."""
import os
import secrets
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import studio_window


class StudioWindowTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(studio_window, "time"))
        self.clock.monotonic.return_value = 0
        self.session = studio_window.StudioWindows()

    def advance(self, seconds):
        self.clock.monotonic.return_value += seconds
        return self.session.alive()

    def test_launch_without_a_window_has_a_deadline(self):
        self.assertTrue(self.session.alive())
        self.assertFalse(self.advance(self.session.STARTUP_GRACE + 1))

    def test_shared_browser_stays_alive_until_last_window_closes(self):
        owners = {101: (80, 90), 102: (80, 90)}
        with patch.object(studio_window, "os", SimpleNamespace(name="nt")), \
                patch.object(studio_window, "find_window", side_effect=[None, 101, 102]), \
                patch.object(studio_window, "window_owner", side_effect=owners.get):
            for marker in ("a" * 12, "b" * 12):
                with self.session.connection():
                    self.assertTrue(self.session.attach(marker))
            self.assertTrue(self.advance(30 * 86400))
            del owners[101]
            self.assertTrue(self.advance(1))
            self.assertTrue(self.advance(86400))
            del owners[102]
            self.assertTrue(self.advance(1))
            self.assertFalse(self.advance(self.session.CLOSE_GRACE + 1))

    def test_reused_handle_does_not_keep_the_old_session_alive(self):
        for new_owner in ((81, 90), (80, 91)):
            with self.subTest(new_owner=new_owner), \
                    patch.object(studio_window, "os", SimpleNamespace(name="nt")), \
                    patch.object(studio_window, "find_window", return_value=101), \
                    patch.object(studio_window, "window_owner", side_effect=[(80, 90), new_owner]):
                self.assertTrue(self.session.attach("c" * 12))
                self.assertTrue(self.advance(86400))
                self.assertFalse(self.advance(self.session.CLOSE_GRACE + 1))

    def test_tab_and_unmatched_window_use_live_connections_across_reload(self):
        with self.session.connection():
            self.assertFalse(self.session.attach(None))
            with self.session.connection(), patch.object(studio_window, "os", SimpleNamespace(name="nt")), \
                    patch.object(studio_window, "find_window", return_value=None), self.assertLogs(level="WARNING"):
                self.assertFalse(self.session.attach("d" * 12))
                self.assertTrue(self.advance(86400))
            self.assertTrue(self.advance(86400))
        self.assertTrue(self.advance(self.session.CLOSE_GRACE / 2))
        self.session.opening()
        self.assertTrue(self.advance(self.session.CLOSE_GRACE / 2 + .1))
        with self.session.connection():
            self.assertTrue(self.advance(86400))
        self.assertFalse(self.advance(self.session.CLOSE_GRACE + 1))

    @unittest.skipUnless(os.name == "nt", "Win32 only")
    def test_hidden_window_remains_attached_after_title_is_restored(self):
        import ctypes
        user32 = ctypes.WinDLL("user32")
        user32.CreateWindowExW.restype = ctypes.c_void_p
        marker = secrets.token_hex(6)
        title = f"HD2 Scene Studio [{marker}] - Test"
        hwnd = ctypes.c_void_p(user32.CreateWindowExW(0, "STATIC", title, 0, 0, 0, 1, 1, None, None, None, None))
        self.assertTrue(hwnd)
        try:
            self.assertTrue(self.session.attach(marker))
            self.assertTrue(user32.SetWindowTextW(hwnd, "Studio test"))
            self.assertTrue(self.advance(86400))
        finally:
            user32.DestroyWindow(hwnd)
        self.assertTrue(self.advance(1))
        self.assertFalse(self.advance(self.session.CLOSE_GRACE + 1))


if __name__ == "__main__":
    unittest.main()
