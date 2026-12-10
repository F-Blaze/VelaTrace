"""Opt-in update check against the public GitHub releases list.

One plain GET to api.github.com: no cookies, no IDs, no board data. Manual checks always run;
automatic checks run only after the user said yes once, and at most once a day (cached).
Nothing here downloads or writes plugin files; that is self_update.py, and only when the user clicks Update.
Blocking (up to TIMEOUT): call from a worker thread, never the GUI thread.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import re
import ssl
from time import monotonic

from . import __version__
from .network import connect_before
from .parts_db import _atomic_write

HOST = "api.github.com"
PATH = "/repos/F-Blaze/VelaTrace/releases?per_page=20"   # prereleases included
USER_AGENT = "VelaTrace-update-check (+https://github.com/F-Blaze/VelaTrace)"
TIMEOUT = 6.0
MAX_BYTES = 2_000_000
INTERVAL = timedelta(days=1)
STATE_FILE = "updates.json"

# "0.1.0a3", "v0.1.0-alpha.3", "0.2.0rc1", "1.0.0" -> comparable tuples; a final release sorts
# after its own prereleases.
_VERSION = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:[-.]?(a|alpha|b|beta|rc)[-.]?(\d*))?", re.I)
_PRE = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2}


def parse_version(text: str) -> tuple[int, ...] | None:
    match = _VERSION.fullmatch(str(text or "").strip())
    if not match:
        return None
    major, minor, patch, pre, number = match.groups()
    rank = _PRE[pre.lower()] if pre else 3
    return int(major), int(minor), int(patch or 0), rank, int(number or 0)


def is_newer(latest: str | None, current: str) -> bool:
    new, old = parse_version(latest or ""), parse_version(current)
    return bool(new and old and new > old)


def _result(current: str, release: dict | None = None, error: str | None = None) -> dict:
    release = release or {}
    assets = [a for a in release.get("assets") or [] if isinstance(a, dict)]
    zips = [a.get("browser_download_url") for a in assets if str(a.get("name", "")).endswith(".zip")]
    latest = release.get("tag_name")
    return {
        "current": current,
        "latest": latest,
        "is_newer": is_newer(latest, current),
        "release_url": release.get("html_url"),
        "download_url": next((z for z in zips if z.endswith("-pcm.zip")), zips[0] if zips else None),
        # Published by scripts/build_pcm_zip.py; without it the one-click Update is refused.
        "checksums_url": next((a.get("browser_download_url") for a in assets if a.get("name") == "SHA256SUMS"), None),
        "notes_markdown": release.get("body") or "",
        "published_at": release.get("published_at"),
        "error": error,
    }


def _fetch() -> bytes:
    deadline = monotonic() + TIMEOUT
    connection = http.client.HTTPSConnection(HOST, 443, timeout=TIMEOUT,
                                             context=ssl.create_default_context())
    connection._create_connection = lambda address, timeout, source_address=None: connect_before(
        address, deadline, source_address)
    try:
        connection.request("GET", PATH, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity",
                                                 "Accept": "application/vnd.github+json"})
        response = connection.getresponse()
        if response.status != 200:   # redirects included: never followed
            raise OSError(f"GitHub answered HTTP {response.status}")
        if connection.sock:
            connection.sock.settimeout(max(0.1, deadline - monotonic()))
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise OSError("answer too large")
        return body
    finally:
        connection.close()


def newest_release(releases) -> dict | None:
    """Highest version among published (non-draft) releases with a parseable tag."""
    usable = [r for r in releases if isinstance(r, dict) and not r.get("draft")
              and parse_version(str(r.get("tag_name", "")))]
    return max(usable, key=lambda r: parse_version(r["tag_name"]), default=None)


def fetch_latest(current: str = __version__, fetch=_fetch) -> dict:
    try:
        releases = json.loads(fetch().decode("utf-8"))
        if not isinstance(releases, list):
            raise ValueError("unexpected answer")
        release = newest_release(releases)
        if release is None:
            return _result(current, error="Couldn't check for updates: no releases found.")
        return _result(current, release)
    except Exception as exc:   # offline, DNS, TLS, timeout, bad JSON: never crash the window
        reason = "timed out" if isinstance(exc, TimeoutError) else (str(exc) or type(exc).__name__)
        return _result(current, error=f"Couldn't check for updates ({reason}). "
                                      "Check your connection or try again later.")


def _load(config_dir: Path) -> dict:
    try:
        state = json.loads((Path(config_dir) / STATE_FILE).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(config_dir: Path, state: dict) -> None:
    path = Path(config_dir) / STATE_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, json.dumps(state, sort_keys=True).encode("utf-8"))
    except OSError:
        pass   # best effort: next start simply asks/checks again


def auto_check_setting(config_dir: Path) -> bool | None:
    """True/False once the user answered; None means never asked (show the one-time prompt)."""
    value = _load(config_dir).get("auto")
    return value if isinstance(value, bool) else None


def set_auto_check(config_dir: Path, enabled: bool) -> None:
    state = _load(config_dir)
    state["auto"] = bool(enabled)
    _save(config_dir, state)


def check_for_updates(config_dir: Path, manual: bool, *, current: str = __version__,
                      now: datetime | None = None, fetch=_fetch) -> dict | None:
    """Manual: always one GET. Automatic: None unless opted in; cached result within a day."""
    now = now or datetime.now(timezone.utc)
    state = _load(config_dir)
    if not manual:
        if state.get("auto") is not True:
            return None
        try:
            fresh = now - datetime.fromisoformat(state["checked_at"]) < INTERVAL
        except (KeyError, TypeError, ValueError):
            fresh = False
        cached = state.get("result")
        if fresh and isinstance(cached, dict):
            result = {key: cached.get(key) for key in _result(current)}
            # The plugin may have been updated since the cached check.
            return result | {"current": current, "is_newer": is_newer(result["latest"], current),
                             "notes_markdown": str(result["notes_markdown"] or "")}
    result = fetch_latest(current, fetch)
    if not result["error"]:  # a failed (e.g. offline) check is retried at the next start, not a day later
        state.update(checked_at=now.isoformat(), result=result)
        _save(config_dir, state)
    return result
