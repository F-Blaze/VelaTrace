"""Offscreen tests for the updates bell, its menu, the toast and the opt-in flow. No network."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWidgets import QMessageBox
    from velatrace import self_update, updates
    from velatrace.ui import MainWindow
    from velatrace.ui_effects import set_motion
    from velatrace.ui_updates import Toast, UpdatesMenu
except ImportError:
    QApplication = None

NEWER = dict(current="0.1.0a3", latest="0.1.0", is_newer=True, release_url="https://github.com/F-Blaze/VelaTrace/releases/tag/v0.1.0",
             download_url="https://github.com/F-Blaze/VelaTrace/releases/download/v0.1.0/VelaTrace-v0.1.0-pcm.zip",
             notes_markdown="## Fixes\n- faster", published_at="2026-12-01T00:00:00Z", error=None)


@unittest.skipIf(QApplication is None, "Install the pinned Qt UI dependency")
class UpdatesUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        set_motion(True)
        self.temp = tempfile.TemporaryDirectory()
        self.window = MainWindow(demo=True, config_dir=Path(self.temp.name))
        self.window.demo = False  # let settings save into the temp folder
        self.window.show()

    def tearDown(self):
        self.window.safety = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def toasts(self):
        return [t for t in self.window.centralWidget().findChildren(Toast) if t.isVisible()]

    def test_the_agreed_shape_without_network(self):
        folder = Path(self.temp.name)

        def offline():
            raise OSError("offline")
        self.assertIsNone(updates.auto_check_setting(folder))
        self.assertIsNone(updates.check_for_updates(folder, manual=False, fetch=offline))  # not opted in
        info = updates.check_for_updates(folder, manual=True, fetch=offline)
        self.assertEqual(set(info), {"current", "latest", "is_newer", "release_url", "download_url",
                                     "checksums_url", "notes_markdown", "published_at", "error"})
        self.assertFalse(info["is_newer"])
        updates.set_auto_check(folder, True)
        self.assertIs(updates.auto_check_setting(folder), True)

    def test_opt_in_is_asked_once_and_closing_means_no(self):
        window = self.window
        window.offer_update_checks()
        toast, = self.toasts()
        toast.dismiss("close")
        self.assertIs(updates.auto_check_setting(window.config_dir), False)
        window.offer_update_checks()
        self.assertEqual(self.toasts(), [])

    def test_yes_checks_in_the_background_and_a_newer_release_rings_the_bell(self):
        window = self.window
        with patch.object(updates, "check_for_updates", return_value=NEWER) as check:
            window.offer_update_checks()
            toast, = self.toasts()
            next(b for b in toast.findChildren(type(window.setup_button)) if b.text() == "Yes").click()
            deadline = time.monotonic() + 3
            while window.update_checking and time.monotonic() < deadline:
                self.app.processEvents()
        check.assert_called_once_with(window.config_dir, False)
        self.assertIs(updates.auto_check_setting(window.config_dir), True)
        self.assertTrue(window.bell.badge)
        self.assertEqual([t.accessibleName() for t in self.toasts()], ["VelaTrace 0.1.0 is available"])

    def test_a_notification_never_covers_the_buttons_or_the_status(self):
        set_motion(False)
        with patch.object(updates, "auto_check_setting", return_value=None):
            self.window.offer_update_checks()
        self.app.processEvents()
        toast, host = self.toasts()[0], self.window.centralWidget()
        for widget in (self.window.price_button, self.window.report_button, self.window.status):
            self.assertLess(toast.geometry().bottom(), widget.mapTo(host, widget.rect().topLeft()).y())
        self.window.resize(self.window.width(), 560)
        self.app.processEvents()
        self.assertGreaterEqual(toast.y(), 0)

    def test_skip_clears_the_badge_and_stays_quiet_for_that_version(self):
        window = self.window
        window.update_checked(NEWER, False)
        window.skip_update()
        self.assertFalse(window.bell.badge)
        self.assertEqual(window.settings.skipped_version, "0.1.0")
        for toast in self.toasts():
            toast.dismiss("close")
        window.update_checked(NEWER, False)
        self.assertFalse(window.bell.badge)
        self.assertEqual(self.toasts(), [])

    def test_update_without_one_click_shows_the_manual_steps(self):
        self.window.update_info = NEWER  # no checksums_url
        with patch.object(self.window, "how_to_update") as manual, patch("velatrace.ui.QMessageBox.question") as ask:
            self.window.start_update()
        ask.assert_not_called()
        self.assertIn("checksum", manual.call_args.args[0])

    def test_offline_update_changes_nothing_and_keeps_the_offer(self):
        window = self.window
        window.update_checked(NEWER, False)
        self.assertTrue(window.bell.badge)
        with (patch("velatrace.ui.self_update.eligible", return_value=None),
              patch("velatrace.ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes),
              patch("velatrace.ui.QMessageBox.information") as told,
              patch("velatrace.ui.self_update.install", side_effect=self_update.Offline("no route")) as install):
            window.start_update()
            deadline = time.monotonic() + 3
            while not told.called and time.monotonic() < deadline:
                self.app.processEvents()
        install.assert_called_once()
        self.assertIn("You're offline. Nothing was changed.", told.call_args.args[2])
        self.assertIs(window.update_info, NEWER)
        self.assertTrue(window.bell.badge)
        self.assertEqual(window.settings.skipped_version, "")
        self.assertTrue(window.isVisible())

    def test_a_failing_check_is_quiet_when_automatic_and_shown_when_asked(self):
        window = self.window
        for manual in (False, True):
            with patch.object(updates, "check_for_updates", side_effect=OSError("offline")):
                window.check_updates(manual=manual)
                deadline = time.monotonic() + 3
                while window.update_checking and time.monotonic() < deadline:
                    self.app.processEvents()
            if not manual:
                self.assertIsNone(window.update_info)
        self.assertEqual(window.update_info["error"], "Couldn't check for updates: offline")
        self.assertFalse(window.bell.badge)

    def test_menu_states_and_release_link_guard(self):
        for info, checking, expect in ((None, False, "Not checked yet"), (NEWER, False, "0.1.0 is available"),
                                       (dict(NEWER, is_newer=False, error="timed out"), False, "Couldn't check"),
                                       (None, True, "Checking")):
            menu = UpdatesMenu(self.window.bell, "0.1.0a3", info, False, checking, time.time())
            self.assertIn(expect, menu.status.text())
            menu.grab()
            menu.close()
        self.window.update_info = dict(NEWER, release_url="https://evil.example/x")
        with patch("velatrace.ui.QDesktopServices.openUrl") as opened:
            self.window.open_release_page()
            opened.assert_not_called()
            self.window.update_info = NEWER
            self.window.open_release_page()
            opened.assert_called_once()

    def test_toast_fuse_runs_out_and_motion_off_snaps(self):
        set_motion(False)
        toast = Toast(self.window.centralWidget(), "Hello", "line", duration=100)
        reasons = []
        toast.closed.connect(reasons.append)
        toast.pop()
        self.assertEqual(toast.shown, 1.0)
        deadline = time.monotonic() + 2
        while not reasons and time.monotonic() < deadline:
            self.app.processEvents()
        self.assertEqual(reasons, ["timeout"])


if __name__ == "__main__":
    unittest.main()
