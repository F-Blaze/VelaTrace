"""Free the Qt widgets a test leaves behind at a safe moment: right after that test.

A parentless widget belongs to its Python wrapper. If a test leaves it in a reference cycle (a lambda on the dialog
that captures the test case, say), only the cyclic GC frees it, at whatever moment the GC next runs. On Python 3.11
that moment can fall inside a Qt call that walks every widget (QApplication.setStyle calling VelaStyle.polish, or
QApplication.allWidgets()); the window's children are then deleted under the walk and Qt or shiboken touches freed
memory. CI segfaulted this way in test_mode_button_width, after test_jlc_ui left six dialogs as cyclic garbage.
"""
import gc
import sys

import pytest


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem):
    widgets = sys.modules.get("PySide6.QtWidgets")
    if widgets is not None and widgets.QApplication.instance() is not None and _uses_qt(item.module):
        gc.collect()  # a full collection takes tens of ms late in the run, so only after tests that can make widgets


_QT_MODULES = {}


def _uses_qt(module):
    if module not in _QT_MODULES:
        _QT_MODULES[module] = any(getattr(value, "__module__", "").startswith(("PySide6", "velatrace.ui"))
                                  for value in vars(module).values())
    return _QT_MODULES[module]
