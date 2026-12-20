"""scripts/validate.py must notice a missing piece of the mesh and manifests that disagree."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("validate_script", ROOT / "scripts/validate.py")
validate_script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validate_script)

MESH = ("scripts/roster.py", "scripts/usage.py", "scripts/worktrees.py", "scripts/bakeoff.py", "scripts/route.py",
        "scripts/seats_new.py", "seats/opencode.md", "seats/copilot.md", "references/routing.md",
        "references/routing-samples.md")


class ValidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name) / "repo"
        for name in ("skills", "assets", ".claude-plugin", ".codex-plugin"):
            shutil.copytree(ROOT / name, cls.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "legacy", cls.root / "legacy", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("README.md", "ACKNOWLEDGMENTS.md", "LICENSE", "VALIDATION.md"):
            shutil.copy(ROOT / name, cls.root / name)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_the_repository_passes(self):
        self.assertEqual(validate_script.validate(self.root), [])

    def test_every_part_of_the_mesh_is_required(self):
        for name in MESH:
            path = self.root / "skills/council" / name
            hidden = path.with_name(path.name + ".hidden")
            path.rename(hidden)
            try:
                with self.subTest(file=name):
                    self.assertTrue(any(name in e for e in validate_script.validate(self.root)), name)
            finally:
                hidden.rename(path)

    def test_the_manifests_must_agree_on_the_version(self):
        manifest = self.root / ".codex-plugin/plugin.json"
        original = manifest.read_text(encoding="utf-8")
        try:
            data = json.loads(original)
            data["version"] = "0.0.1"
            manifest.write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue(any("version" in e for e in validate_script.validate(self.root)))
        finally:
            manifest.write_text(original, encoding="utf-8")

    def test_every_manifest_describes_the_mesh_and_carries_the_same_version(self):
        found = {}
        for path in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json", ".claude-plugin/marketplace.json"):
            data = json.loads((ROOT / path).read_text(encoding="utf-8"))
            if "plugins" in data:
                data = data["plugins"][0]
            found[path] = data
            for word in ("OpenCode", "Copilot", "agents", "routing"):
                self.assertIn(word, data["description"], f"{path} does not mention {word}")
        self.assertEqual({found[p]["version"] for p in found if "version" in found[p]}, {"3.1.0"})


if __name__ == "__main__":
    unittest.main()
