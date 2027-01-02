"""Offscreen tests for the motion polish; one setting must turn every effect off."""
import gc
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QAbstractAnimation
    from velatrace import ui_effects
    from velatrace.ui import MainWindow, Settings
    from velatrace.ui_effects import StepStrip, set_motion
except ImportError:
    QApplication = None


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(.005)


@unittest.skipIf(QApplication is None, "Install the pinned Qt UI dependency")
class UiEffectsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        set_motion(True)
        self.temp = tempfile.TemporaryDirectory()

    def tearDown(self):
        set_motion(True)
        gc.collect()
        self.temp.cleanup()

    def test_the_operating_system_can_turn_motion_off(self):
        with patch.object(ui_effects, "system_motion", return_value=False):
            set_motion(True)
            self.assertFalse(ui_effects.motion_enabled())
        set_motion(True)
        self.assertEqual(ui_effects.motion_enabled(), ui_effects.system_motion())

    @patch("velatrace.ui_effects.system_motion", lambda: True)  # Windows may have animations switched off
    def test_step_strip_snaps_without_motion_and_fades_with_it(self):
        strip = StepStrip()
        strip.show()
        set_motion(False)
        strip.set_step(3)
        self.assertEqual(strip._pos, 3.0)
        self.assertNotEqual(strip._fade.state(), QAbstractAnimation.State.Running)
        set_motion(True)
        strip.set_step(4)
        self.assertEqual(strip._fade.state(), QAbstractAnimation.State.Running)
        pump(self.app, .3)
        self.assertEqual(strip._pos, 4.0)

    def test_window_steps_follow_route_state(self):
        from velatrace.routing import RoutingStage
        from test_ui import UiTests
        helper = UiTests("test_approve_button_applies_once_without_regenerating_preview")
        helper.temp, helper.window = self.temp, MainWindow(demo=True, config_dir=Path(self.temp.name))
        window = helper.window
        try:
            self.assertEqual(window.step_strip.step, 1)
            session, *_ = helper.ready_route_preview()
            self.assertEqual(window.step_strip.step, 4)
            session.report = type(session.report)(session.report.plan_digest, 2, 0,
                                                  board_digest=session.report.board_digest)
            window.refresh_actions()
            self.assertEqual(window.step_strip.step, 3)
            session.stage = RoutingStage.VALIDATING
            window._drc_pending = 1
            window.refresh_actions()
            self.assertEqual(window.step_strip.step, 3)
            window.preview_shown = False
            window.refresh_actions()
            self.assertEqual(window.step_strip.step, 2)
            window._drc_pending = 0
            session.stage = RoutingStage.REJECTED
            window.refresh_actions()
            self.assertEqual(window.step_strip.step, 1)
        finally:
            window.safety = None
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_motion_setting_round_trips(self):
        path = Path(self.temp.name) / "settings.json"
        Settings(motion=False).save(path)
        loaded = Settings()
        loaded.load(path)
        self.assertFalse(loaded.motion)

    def test_demo_window_renders_in_both_themes_and_empty_state_hides(self):
        window = MainWindow(demo=True, config_dir=Path(self.temp.name))
        try:
            window.show()
            self.assertTrue(window.empty.isHidden())
            self.assertTrue(window.edge_fade.testAttribute(
                ui_effects.Qt.WidgetAttribute.WA_TransparentForMouseEvents))
            for choice in ("Light", "Dark"):
                window.theme.setCurrentText(choice)
                self.app.processEvents()
                self.assertFalse(window.grab().isNull())
                window.pages.setCurrentIndex(1)
                self.assertFalse(window.grab().isNull())
                window.pages.setCurrentIndex(0)
            window.audit = window.audit_snapshot = None
            window.render_cards()
            self.assertFalse(window.empty.isHidden())
            self.assertFalse(window.grab().isNull())
        finally:
            window.safety = None
            window.close()
            window.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
