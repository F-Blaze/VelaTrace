"""conftest.free_leftover_widgets: windows left in a reference cycle are destroyed, windows still in use are not."""
import gc
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
import shiboken6
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QPushButton, QVBoxLayout

from conftest import free_leftover_widgets


def nested_dialog(destroyed):
    dialog = QDialog()
    outer = QVBoxLayout(dialog)
    for _ in range(3):
        row = QHBoxLayout()
        row.addWidget(QPushButton("x"))
        row.addStretch()
        outer.addLayout(row)
    dialog.destroyed.connect(lambda: destroyed.append(1))
    return dialog


@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    free_leftover_widgets()
    return app


@pytest.mark.parametrize("threshold", (1, 7, 50, 700))
def test_windows_in_a_cycle_are_destroyed_whatever_the_collection_order(app, threshold):
    destroyed, before = [], gc.get_threshold()
    try:
        for _ in range(5):
            gc.set_threshold(threshold, 1000, 1000)  # changes the order in which the GC later sees the objects
            dialog = nested_dialog(destroyed)
            dialog.cycle = dialog
            gc.set_threshold(0)
            del dialog
            assert free_leftover_widgets() == 1
    finally:
        gc.set_threshold(*before)
    assert len(destroyed) == 5
    assert not gc.garbage and not gc.get_debug()


def test_windows_in_use_are_left_alone(app):
    destroyed = []
    dialog = nested_dialog(destroyed)
    dialog.cycle = dialog
    assert free_leftover_widgets() == 0
    assert shiboken6.isValid(dialog) and not destroyed
    shiboken6.delete(dialog)
