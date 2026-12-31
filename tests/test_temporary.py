import os

import pytest

from velatrace.temporary import TemporaryDirectory


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file permissions")
def test_a_folder_that_cannot_be_removed_does_not_fail_the_work(tmp_path):
    with TemporaryDirectory(prefix="x-", dir=tmp_path) as name:
        locked = os.path.join(name, "locked")
        os.mkdir(locked)
        open(os.path.join(locked, "file"), "w").close()
        os.chmod(tmp_path, 0o500)
    os.chmod(tmp_path, 0o700)


def test_the_folder_is_gone_afterwards(tmp_path):
    with TemporaryDirectory(prefix="x-", dir=tmp_path) as name:
        assert os.path.isdir(name)
    assert not os.path.exists(name)
