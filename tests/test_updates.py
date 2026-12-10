"""Update check: version order, offline path, opt-in and daily cache. No real network."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from velatrace import updates

T0 = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
RELEASES = [
    {"tag_name": "v0.1.0-alpha.3", "draft": False, "html_url": "https://github.com/F-Blaze/VelaTrace/releases/tag/v0.1.0-alpha.3",
     "body": "old", "published_at": "2026-11-10T23:43:00Z", "assets": []},
    {"tag_name": "v0.2.0", "draft": True, "body": "draft must be ignored"},
    {"tag_name": "v0.1.0-beta.1", "draft": False, "body": "## New\n- thing",
     "html_url": "https://github.com/F-Blaze/VelaTrace/releases/tag/v0.1.0-beta.1",
     "published_at": "2026-12-01T00:00:00Z",
     "assets": [{"name": "velatrace-demo.zip", "browser_download_url": "https://github.com/F-Blaze/VelaTrace/releases/download/v0.1.0-beta.1/velatrace-demo.zip"},
                {"name": "VelaTrace-v0.1.0-beta.1-pcm.zip", "browser_download_url": "https://github.com/F-Blaze/VelaTrace/releases/download/v0.1.0-beta.1/VelaTrace-v0.1.0-beta.1-pcm.zip"},
                {"name": "SHA256SUMS", "browser_download_url": "https://github.com/F-Blaze/VelaTrace/releases/download/v0.1.0-beta.1/SHA256SUMS"}]},
    {"tag_name": "nightly", "draft": False},
]


class Web:
    def __init__(self, answer=RELEASES, error=None):
        self.answer, self.error, self.calls = answer, error, 0

    def __call__(self):
        self.calls += 1
        if self.error:
            raise self.error
        return json.dumps(self.answer).encode()


class VersionTests(unittest.TestCase):
    def test_order(self):
        ordered = ["0.1.0a1", "v0.1.0-alpha.2", "0.1.0a3", "v0.1.0-alpha.10", "0.1.0b1",
                   "v0.1.0-rc.1", "0.1.0", "v0.1.1", "0.2.0", "1.0.0"]
        keys = [updates.parse_version(v) for v in ordered]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))

    def test_same_version_two_spellings(self):
        self.assertEqual(updates.parse_version("0.1.0a3"), updates.parse_version("v0.1.0-alpha.3"))
        self.assertFalse(updates.is_newer("v0.1.0-alpha.3", "0.1.0a3"))

    def test_garbage_is_never_newer(self):
        for bad in ("nightly", "", None, "v1", 42, "1.0.0-banana"):
            self.assertFalse(updates.is_newer(bad, "0.1.0a3"), bad)


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def check(self, manual, web, now=T0, current="0.1.0a3"):
        return updates.check_for_updates(self.dir, manual, current=current, now=now, fetch=web)

    def test_manual_picks_highest_published_release(self):
        result = self.check(True, Web())
        self.assertEqual(result["latest"], "v0.1.0-beta.1")
        self.assertTrue(result["is_newer"])
        self.assertTrue(result["download_url"].endswith("-pcm.zip"))
        self.assertTrue(result["checksums_url"].endswith("/v0.1.0-beta.1/SHA256SUMS"))
        self.assertEqual(result["notes_markdown"], "## New\n- thing")
        self.assertIsNone(result["error"])

    def test_offline_returns_clean_error(self):
        for error in (OSError("Network is unreachable"), TimeoutError(), ValueError("bad")):
            result = self.check(True, Web(error=error))
            self.assertEqual(set(result), {"current", "latest", "is_newer", "release_url", "download_url",
                                           "checksums_url", "notes_markdown", "published_at", "error"})
            self.assertFalse(result["is_newer"])
            self.assertIsNone(result["latest"])
            self.assertIn("Couldn't check for updates", result["error"])
        self.assertIn("Couldn't check", self.check(True, Web(answer={"message": "rate limited"}))["error"])

    def test_auto_is_off_until_user_says_yes(self):
        web = Web()
        self.assertIsNone(updates.auto_check_setting(self.dir))
        self.assertIsNone(self.check(False, web))
        updates.set_auto_check(self.dir, False)
        self.assertIsNone(self.check(False, web))
        self.assertEqual(web.calls, 0)

    def test_auto_checks_at_most_once_a_day(self):
        updates.set_auto_check(self.dir, True)
        web = Web()
        first = self.check(False, web)
        cached = self.check(False, web, now=T0 + timedelta(hours=23))
        self.assertEqual(web.calls, 1)
        self.assertEqual(cached, first)
        # Upgraded since the cached check: no longer "newer".
        self.assertFalse(self.check(False, web, now=T0 + timedelta(hours=23), current="0.1.0b1")["is_newer"])
        self.check(False, web, now=T0 + timedelta(hours=25))
        self.assertEqual(web.calls, 2)
        self.check(True, web, now=T0 + timedelta(hours=25))   # manual always fetches
        self.assertEqual(web.calls, 3)

    def test_failed_auto_check_retries_when_back_online(self):
        updates.set_auto_check(self.dir, True)
        offline = Web(error=OSError("Network is unreachable"))
        self.assertIn("Couldn't check", self.check(False, offline)["error"])
        online = Web()
        result = self.check(False, online, now=T0 + timedelta(minutes=5))   # next start, back online
        self.assertEqual(online.calls, 1)
        self.assertTrue(result["is_newer"])

    def test_corrupt_state_file_is_ignored(self):
        (self.dir / updates.STATE_FILE).write_text("{not json", encoding="utf-8")
        self.assertIsNone(updates.auto_check_setting(self.dir))
        self.assertIsNone(self.check(False, Web()))
        self.assertTrue(self.check(True, Web())["is_newer"])


if __name__ == "__main__":
    unittest.main()
