#!/usr/bin/env python3
"""Manifest contract: pluggable-core declarations, backward compatible."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))


class ManifestContractTest(unittest.TestCase):
    def test_pluggable_declarations(self):
        self.assertEqual(MANIFEST["apiVersion"], 1)
        self.assertEqual(MANIFEST["manifestVersion"], 2)
        self.assertEqual(MANIFEST["settingsSchemaVersion"], 2)
        self.assertTrue(MANIFEST["name"])
        self.assertTrue(MANIFEST["category"])
        for capability in ['video-source', 'subtitle-tracks', 'setup-download', 'online']:
            self.assertIn(capability, MANIFEST["capabilities"])
        self.assertIn("authCapability", MANIFEST)
        self.assertIn("setup", MANIFEST)
        self.assertEqual(MANIFEST["sharedRuntimes"], ["deno"])
        self.assertIsInstance(MANIFEST["aliases"], list)
        self.assertIsInstance(MANIFEST["replaces"], list)
        for field in MANIFEST.get("settings", []):
            self.assertIn("key", field)
            self.assertIn("label", field)
            if field.get("type") == "password":
                self.assertTrue(field.get("secret"))


if __name__ == "__main__":
    unittest.main()
