"""Update check: what the updates button in the window asks.

One plain GET of the public GitHub releases list; the UI decides when (opt-in, once a day, skip)."""
from __future__ import annotations

from . import __version__


def check_for_updates(manual: bool) -> dict:
    """{current, latest, is_newer, release_url, notes_markdown, published_at, error}.

    Never raises; on any failure (offline, timeout, bad answer) `error` is set. Blocking for at most
    TIMEOUT seconds including DNS, so call it off the GUI thread (ui.py does)."""
    import http.client
    import json
    import re
    import ssl
    from time import monotonic

    from .network import connect_before

    timeout, max_bytes = 8.0, 2_000_000
    result = dict(current=__version__, latest=None, is_newer=False, release_url=None, notes_markdown="",
                  published_at=None, error=None)
    # "0.1.0a3", "v0.1.0-alpha.3", "1.2.0-rc.1", "1.2.0" -> sortable tuple; a final release sorts after its prereleases.
    pattern = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?(?:[-.]?(a|alpha|b|beta|rc)[-.]?(\d*))?", re.I)
    rank = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2}

    def key(text):
        match = pattern.fullmatch(str(text or "").strip())
        if not match:
            return None
        major, minor, patch, pre, number = match.groups()
        stage = rank[pre.lower()] if pre else 3
        return int(major), int(minor), int(patch or 0), stage, int(number or 0)

    deadline = monotonic() + timeout
    connection = http.client.HTTPSConnection("api.github.com", 443, timeout=timeout,
                                             context=ssl.create_default_context())
    connection._create_connection = lambda address, _timeout, source_address=None: connect_before(
        address, deadline, source_address)
    try:
        # No cookies, no IDs, no board data: GitHub sees the IP address and this fixed User-Agent.
        connection.request("GET", "/repos/F-Blaze/VelaTrace/releases?per_page=30", headers={
            "User-Agent": "VelaTrace-update-check", "Accept": "application/vnd.github+json"})
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f"GitHub answered HTTP {response.status}")
        if connection.sock:
            connection.sock.settimeout(max(0.1, deadline - monotonic()))
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise OSError("GitHub's answer was too large")
        releases = [r for r in json.loads(body) if isinstance(r, dict) and not r.get("draft")
                    and key(r.get("tag_name"))]  # prereleases included on purpose
        if not releases:
            raise OSError("no releases found")
        newest = max(releases, key=lambda r: key(r["tag_name"]))
        current = key(__version__)
        result.update(latest=str(newest["tag_name"]).lstrip("vV"), release_url=newest.get("html_url"),
                      notes_markdown=newest.get("body") or "", published_at=newest.get("published_at"),
                      is_newer=current is not None and key(newest["tag_name"]) > current)
    except Exception as exc:  # offline, DNS, TLS, timeout, bad JSON: report, never crash
        result["error"] = f"Could not check for updates: {exc or type(exc).__name__}"
    finally:
        connection.close()
    return result
