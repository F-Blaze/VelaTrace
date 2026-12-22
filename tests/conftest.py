"""Free the Qt widgets a test leaves behind at a safe moment: right after that test.

A parentless widget belongs to its Python wrapper. If a test leaves it in a reference cycle (a lambda on the dialog
that captures the test case, say), only the cyclic GC frees it, at whatever moment the GC next runs. On Python 3.11
that moment can fall inside a Qt call that walks every widget (QApplication.setStyle calling VelaStyle.polish, or
QApplication.allWidgets()); the window's children are then deleted under the walk and Qt or shiboken touches freed
memory. CI segfaulted this way in test_mode_button_width, after test_jlc_ui left six dialogs as cyclic garbage.

Collecting such a widget is not safe either when it has nested layouts (PySide 6.10.2). addLayout() makes wrappers for
Qt's internal layout items; depending on the order the GC clears the cycle, a QWidgetItem wrapper is left owning an
item Qt has already deleted, and deletes it again. The order depends on which tests ran before. So the leftover
windows are found first and destroyed through shiboken, which invalidates their wrappers, and only then collected.
"""
import gc
import sys

import pytest


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem):
    widgets = sys.modules.get("PySide6.QtWidgets")
    if widgets is not None and widgets.QApplication.instance() is not None and _uses_qt(item.module):
        free_leftover_widgets()  # a full collection takes tens of ms late in the run, so only after tests using Qt


def free_leftover_widgets():
    """Destroy the parentless widgets only reference cycles keep alive, then collect. Returns how many there were."""
    import shiboken6
    from PySide6.QtWidgets import QWidget
    flags = gc.get_debug()
    known = len(gc.garbage)
    gc.set_debug(gc.DEBUG_SAVEALL)  # unreachable objects go to gc.garbage, untouched, instead of being cleared
    try:
        gc.collect()
    finally:
        gc.set_debug(flags)
    windows = [item for item in gc.garbage[known:]
               if isinstance(item, QWidget) and shiboken6.isValid(item) and item.parent() is None]
    del gc.garbage[known:]
    for window in windows:
        shiboken6.delete(window)
    count = len(windows)
    windows.clear()
    gc.collect()
    return count


_QT_MODULES = {}


def _uses_qt(module):
    if module not in _QT_MODULES:
        _QT_MODULES[module] = any(getattr(value, "__module__", "").startswith(("PySide6", "velatrace.ui"))
                                  for value in vars(module).values())
    return _QT_MODULES[module]
