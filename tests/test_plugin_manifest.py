"""KiCad refuses to list a plugin whose identifier fails its own validation."""
import json
from pathlib import Path
import re
import unittest

import pytest

from velatrace import __version__

MANIFEST = json.loads((Path(__file__).parents[1] / "plugin.json").read_text(encoding="utf-8"))
# common/api/api_plugin.cpp, API_PLUGIN::IsValidIdentifier
KICAD_9_TO_10_0_4 = r"[\w\d]{2,}\.[\w\d]+\.[\w\d]+"  # unanchored: no hyphens anywhere usable
PNG_SIGNATURE = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
KICAD_10_0_6 = r"^[a-zA-Z]{2,}(\.([a-zA-Z0-9][a-zA-Z0-9-]*[a-zA-Z0-9]|[a-zA-Z0-9])){2,}$"


class ManifestTests(unittest.TestCase):
    def test_identifier_accepted_by_every_supported_kicad(self):
        identifier = MANIFEST["identifier"]
        for pattern in (KICAD_9_TO_10_0_4, KICAD_10_0_6):
            with self.subTest(pattern=pattern):
                self.assertRegex(identifier, pattern)
        # The old identifier is what KiCad 10.0.4 rejected in practice.
        self.assertIsNone(re.search(KICAD_9_TO_10_0_4, "com.f-blaze.velatrace"))

    def test_actions_have_relative_readable_entrypoints(self):
        root = Path(__file__).parents[1]
        for action in MANIFEST["actions"]:
            entry = Path(action["entrypoint"])
            self.assertFalse(entry.is_absolute())
            self.assertTrue((root / entry).is_file())
            self.assertIn("pcb", action["scopes"])

    def test_toolbar_button_has_png_icons(self):
        # KiCad adds the button with the action's icon; without one it is blank and unfindable.
        root = Path(__file__).parents[1]
        for action in MANIFEST["actions"]:
            for key in ("icons-light", "icons-dark"):
                with self.subTest(action=action["identifier"], key=key):
                    self.assertTrue(action.get(key))
                    for icon in action[key]:
                        self.assertEqual((root / icon).read_bytes()[:8], PNG_SIGNATURE)

    def test_every_file_names_the_same_version_and_the_same_packages(self):
        tomllib = pytest.importorskip("tomllib")   # Python 3.11
        root = Path(__file__).parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        listed = json.loads((root / "pcm" / "metadata.json").read_text(encoding="utf-8"))["versions"]
        changelog = re.findall(r"^## (\d\S*)", (root / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
        self.assertEqual({project["version"], listed[-1]["version"], changelog[0]}, {__version__})
        # KiCad installs requirements.txt; pip installs, CI included, use pyproject.toml.
        needed = [line for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
                  if line and not line.startswith("#")]
        self.assertEqual(needed, project["dependencies"])
        # KiCad offers the plugin only to a Python this new; launch.py must not then refuse it.
        self.assertEqual(project["requires-python"], ">=" + MANIFEST["runtime"]["min_version"])


if __name__ == "__main__":
    unittest.main()
