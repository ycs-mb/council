"""scripts/validate.py must notice a missing piece of the mesh."""
import importlib.util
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


if __name__ == "__main__":
    unittest.main()
