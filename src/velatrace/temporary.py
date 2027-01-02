"""TemporaryDirectory(ignore_cleanup_errors=True) also on Python 3.9, which is KiCad's own on macOS."""
from __future__ import annotations

from functools import partial
import shutil
import sys
import tempfile

if sys.version_info >= (3, 10):
    TemporaryDirectory = partial(tempfile.TemporaryDirectory, ignore_cleanup_errors=True)
else:
    class TemporaryDirectory(tempfile.TemporaryDirectory):
        def cleanup(self):
            if self._finalizer.detach():
                shutil.rmtree(self.name, ignore_errors=True)
