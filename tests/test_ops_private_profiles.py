"""Private R1.3 context files are bounded, owner-installed and read-only."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from ops_agent.private_profiles import load_private_profile


class PrivateProfileReaderTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "profile.json"

    def write(self, payload, mode=0o600):
        self.path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.chmod(self.path, mode)

    def test_reads_authorized_profile_without_altering_examples(self):
        self.write({"style": "Тёплый, ироничный стиль", "examples": ["♠️ Привет!", "🏆 Победитель"]})
        result = load_private_profile(self.path, frozenset({"style", "examples"}))
        self.assertEqual(result, {"style": "Тёплый, ироничный стиль", "examples": ["♠️ Привет!", "🏆 Победитель"]})

    def test_rejects_missing_world_readable_and_symlink_files(self):
        self.assertEqual(load_private_profile(self.path, frozenset({"context"})), {})
        self.write({"context": "Не разглашать данные"}, mode=0o644)
        if os.name == "posix":
            self.assertEqual(load_private_profile(self.path, frozenset({"context"})), {})
        os.chmod(self.path, 0o600)
        alias = Path(self.dir.name) / "alias.json"
        alias.symlink_to(self.path)
        self.assertEqual(load_private_profile(alias, frozenset({"context"})), {})

    def test_rejects_invalid_and_oversized_content(self):
        self.path.write_text("{no json", encoding="utf-8")
        os.chmod(self.path, 0o600)
        self.assertEqual(load_private_profile(self.path, frozenset({"context"})), {})
        self.path.write_text("x" * (32 * 1024 + 1), encoding="utf-8")
        self.assertEqual(load_private_profile(self.path, frozenset({"context"})), {})
        self.write({"style": "x", "examples": "not an array"})
        self.assertEqual(load_private_profile(self.path, frozenset({"style", "examples"})), {})

    def test_rejects_empty_semantic_content_and_bounds_examples(self):
        self.write({"context": "   "})
        self.assertEqual(load_private_profile(self.path, frozenset({"context"})), {})
        self.write({"style": "S" * 5000, "examples": ["E" * 1800] * 8})
        result = load_private_profile(self.path, frozenset({"style", "examples"}))
        self.assertEqual(len(result["style"]), 1600)
        self.assertEqual(len(result["examples"]), 6)
        self.assertEqual(len(result["examples"][0]), 1000)


if __name__ == "__main__":
    unittest.main()
