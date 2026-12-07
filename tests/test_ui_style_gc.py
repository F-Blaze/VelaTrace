"""Regression: VelaStyle.set_tokens must survive the cyclic GC freeing a window while it walks every widget.

QApplication.allWidgets() copies the C++ widget pointers, then wraps each one in Python. Wrapping allocates, so
the cyclic GC can run in the middle; if it frees a Python-owned window that only a reference cycle kept alive,
that window's C++ children are deleted and the pointers still waiting to be wrapped dangle (segfault). This is
what crashed CI (Python 3.11) in test_mode_button_width after test_jlc_ui left its dialogs as cyclic garbage.
From Python 3.12 the automatic GC runs only between bytecodes, never inside a C++ call, so this test can only
catch the bug on 3.11 and passes either way on newer versions. The check runs in a child process so a crash fails
this test instead of killing the whole run.
"""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

CHILD = textwrap.dedent("""
    import gc
    import linecache
    import sys
    from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QTableWidget, QVBoxLayout
    from velatrace.ui_style import VelaStyle

    app = QApplication([])
    style = VelaStyle()

    class Holder:
        pass

    keep = []
    for _ in range(20):
        holder = Holder()
        holder.dialog = QDialog()
        layout = QVBoxLayout(holder.dialog)
        for _ in range(4):  # children created in C++ (scroll bars, headers) have no Python wrapper yet
            layout.addWidget(QTableWidget(5, 5))
            layout.addWidget(QComboBox())
        holder.cycle = holder  # once `keep` lets go, only the cyclic GC can free this dialog
        keep.append(holder)
    del holder, layout

    def drop_during_walk(phase, info):
        # Make the dialogs garbage exactly when a collection starts while allWidgets() is being wrapped:
        # the unlucky moment that a long test run hits by chance.
        frame = sys._getframe(1)
        # Only a full collection is sure to scan the dialogs, whichever generation they have reached.
        if phase == "start" and info["generation"] == 2 and keep and frame.f_code.co_name == "set_tokens" and \\
                "allWidgets()" in linecache.getline(frame.f_code.co_filename, frame.f_lineno):
            keep.clear()

    gc.callbacks.append(drop_during_walk)
    gc.set_threshold(1, 1, 1)
    style.set_tokens({})
    gc.callbacks.remove(drop_during_walk)
    print("survived")
""")


def test_set_tokens_survives_gc_freeing_a_window_mid_walk():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [src, env.get("PYTHONPATH")]))
    result = subprocess.run([sys.executable, "-X", "faulthandler", "-c", CHILD], env=env, capture_output=True,
                            text=True, timeout=120)
    assert result.returncode == 0 and "survived" in result.stdout, result.stderr[-2000:]
