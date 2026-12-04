"""Update check: what the updates bell in the window asks.

Placeholder with the agreed API until the update-check logic lands; it makes no network call."""
from __future__ import annotations

import json
from pathlib import Path

from . import __version__


def auto_check_setting(config_dir: Path) -> bool | None:
    """True/False once the user answered the one-time question; None if never asked."""
    try:
        value = json.loads((Path(config_dir) / "updates.json").read_text(encoding="utf-8")).get("auto")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, bool) else None


def set_auto_check(config_dir: Path, enabled: bool) -> None:
    path = Path(config_dir) / "updates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"auto": bool(enabled)}), encoding="utf-8")


def check_for_updates(config_dir: Path, manual: bool) -> dict | None:
    """{current, latest, is_newer, release_url, download_url, notes_markdown, published_at, error};
    None for an automatic check the user has not opted in to."""
    if not manual and auto_check_setting(config_dir) is not True:
        return None
    return dict(current=__version__, latest=None, is_newer=False, release_url=None, download_url=None,
                notes_markdown="", published_at=None,
                error="Couldn't check for updates: not available in this build yet.")
