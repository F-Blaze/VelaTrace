import json
import unittest
from unittest import mock

from velatrace import updates


def release(tag, **extra):
    return dict(tag_name=tag, html_url=f"https://github.com/F-Blaze/VelaTrace/releases/tag/{tag}",
                body=f"notes {tag}", published_at="2026-11-10T23:43:00Z", **{"draft": False, **extra})


class FakeConnection:
    sock = None
    sent = None

    def __init__(self, status, payload):
        self.status, self.payload = status, payload

    def request(self, method, path, headers=None):
        FakeConnection.sent = (method, path, headers)

    def getresponse(self):
        return mock.Mock(status=self.status, read=lambda n: self.payload)

    def close(self):
        pass


def check(tags_or_payload, current="0.1.0a3", status=200):
    payload = tags_or_payload if isinstance(tags_or_payload, bytes) else json.dumps(
        [release(t) if isinstance(t, str) else t for t in tags_or_payload]).encode()
    with mock.patch.object(updates, "__version__", current), \
            mock.patch("http.client.HTTPSConnection", lambda *a, **k: FakeConnection(status, payload)):
        return updates.check_for_updates(manual=True)


class VersionCompare(unittest.TestCase):
    def test_newer_prerelease_is_found(self):
        info = check(["v0.1.0-alpha.3", "v0.1.0-alpha.4", "v0.1.0-alpha.2"])
        self.assertIsNone(info["error"])
        self.assertEqual(info["latest"], "0.1.0-alpha.4")
        self.assertTrue(info["is_newer"])
        self.assertEqual(info["notes_markdown"], "notes v0.1.0-alpha.4")
        self.assertTrue(info["release_url"].endswith("v0.1.0-alpha.4"))

    def test_same_version_in_other_spelling_is_not_newer(self):
        info = check(["v0.1.0-alpha.3", "v0.1.0-alpha.2"])
        self.assertEqual(info["latest"], "0.1.0-alpha.3")
        self.assertFalse(info["is_newer"])

    def test_final_beats_its_prereleases_and_ordering_is_numeric(self):
        self.assertTrue(check(["v0.1.0"])["is_newer"])
        self.assertFalse(check(["v0.1.0-rc.1"], current="0.1.0")["is_newer"])
        self.assertEqual(check(["v0.9.0", "v0.10.0", "v0.2.0-beta.1"])["latest"], "0.10.0")
        self.assertFalse(check(["v0.1.0-alpha.10"], current="0.1.0a10")["is_newer"])
        self.assertTrue(check(["v0.1.0-alpha.10"], current="0.1.0a9")["is_newer"])

    def test_drafts_and_unparseable_tags_are_ignored(self):
        info = check([release("v9.0.0", draft=True), "nightly", "v0.1.0-alpha.2"])
        self.assertEqual(info["latest"], "0.1.0-alpha.2")
        self.assertFalse(info["is_newer"])

    def test_plain_get_sends_nothing_identifying(self):
        check(["v0.1.0-alpha.3"])
        method, path, headers = FakeConnection.sent
        self.assertEqual((method, path), ("GET", "/repos/F-Blaze/VelaTrace/releases?per_page=30"))
        self.assertEqual(set(headers), {"User-Agent", "Accept"})


class Failures(unittest.TestCase):
    def assert_failed(self, info):
        self.assertTrue(info["error"])
        self.assertIsNone(info["latest"])
        self.assertFalse(info["is_newer"])
        self.assertEqual(info["current"], updates.__version__)

    def test_offline_returns_error_without_raising(self):
        def offline(address, deadline, source_address=None):
            raise OSError("Network is unreachable")
        with mock.patch("velatrace.network.connect_before", offline):
            self.assert_failed(updates.check_for_updates(manual=False))

    def test_http_error_bad_json_and_empty_list(self):
        self.assert_failed(check([], status=403))
        self.assert_failed(check(b"<html>not json"))
        self.assert_failed(check([]))


if __name__ == "__main__":
    unittest.main()
