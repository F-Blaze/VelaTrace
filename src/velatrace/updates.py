"""Update check: what the updates button in the window asks.

Placeholder with the agreed shape until the update checker lands; it makes no network call."""
from __future__ import annotations

from . import __version__


def check_for_updates(manual: bool) -> dict:
    """{current, latest, is_newer, release_url, notes_markdown, published_at, error}."""
    return dict(current=__version__, latest=None, is_newer=False, release_url=None, notes_markdown="",
                published_at=None, error="update checking is not available in this build yet")
