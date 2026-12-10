"""KiCad IPC entrypoint for a verified local source checkout.

KiCad supplies KICAD_API_SOCKET and KICAD_API_TOKEN to this external process.
No shell, package installation, source update or board mutation happens here; the one
exception is undoing a one-click update that was interrupted (see velatrace/self_update.py).
"""
import json
import os
from pathlib import Path
import shutil
import sys

JOURNAL = ".velatrace-update.json"


def _remove(path):
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def undo_interrupted_update(root):
    """Put back the files a one-click update moved away, and KiCad's record of them. Standard
    library only: it runs before any VelaTrace code, which may be half replaced."""
    root = Path(root)
    journal = root / JOURNAL
    if not journal.is_file():
        return
    state = json.loads(journal.read_text(encoding="utf-8"))
    backup = Path(state["backup"])
    if state.get("phase") == "in":   # new files were being moved in: none of root is the old copy now
        for item in list(root.iterdir()):
            if item.name not in (JOURNAL, "launch.py"):
                _remove(item)
    for item in list(backup.iterdir()) if backup.is_dir() else ():
        if item.name == "launch.py":
            shutil.copy2(item, root / "launch.py.old")
            os.replace(root / "launch.py.old", root / "launch.py")
        else:
            _remove(root / item.name)
            shutil.move(str(item), str(root / item.name))
    if state.get("record") and Path(state.get("record_backup", "")).is_file():
        shutil.copy2(state["record_backup"], state["record"])
    journal.unlink()


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("VelaTrace requires Python 3.11 or newer. Configure KiCad's plugin interpreter.")
    here = Path(__file__).resolve().parent
    try:
        undo_interrupted_update(here)
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(f"An interrupted VelaTrace update could not be undone ({exc}). Reinstall VelaTrace "
                         "from KiCad's Plugin and Content Manager.") from exc
    # Whatever folder KiCad starts this process in (possibly a downloaded project),
    # nothing is looked up there: programs and modules come from known places only.
    os.chdir(here)
    source = here / "src"
    if not (source / "velatrace" / "__main__.py").is_file():
        raise SystemExit("VelaTrace source is incomplete. Restore the verified release checkout.")
    sys.path.insert(0, str(source))
    from velatrace.__main__ import main as run
    return run()


if __name__ == "__main__":
    main()
