"""An audit's findings must not be written where they could be committed."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "audit-repo" / "run_audit.py"
_spec = importlib.util.spec_from_file_location("run_audit_output_path", SCRIPT)
assert _spec is not None and _spec.loader is not None
run_audit = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = run_audit
_spec.loader.exec_module(run_audit)


class TestOutputPath(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / "app.py").write_text("x: int = 1\n", encoding="utf-8")

    def run_cli(self, *args: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return int(run_audit.main(["--project", str(self.project), *args]))

    def test_path_inside_the_project_is_refused_and_nothing_is_written(self) -> None:
        output = self.project / "audit_data.json"
        with self.assertRaises(SystemExit):
            self.run_cli("--output", str(output))
        self.assertFalse(output.exists())

    def test_path_reaching_the_project_through_a_symlink_is_refused(self) -> None:
        link = self.base / "link"
        link.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(SystemExit):
            self.run_cli("--output", str(link / "audit_data.json"))

    def test_output_is_required(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_cli()

    def test_path_outside_the_project_is_written(self) -> None:
        output = self.base / "audit_data.json"
        self.assertEqual(self.run_cli("--output", str(output)), 0)
        self.assertTrue(output.exists())

    def test_the_excluded_reviews_directory_is_allowed(self) -> None:
        (self.project / ".ai-reviews").mkdir()
        output = self.project / ".ai-reviews" / "audit_data.json"
        self.assertEqual(self.run_cli("--output", str(output)), 0)


if __name__ == "__main__":
    unittest.main()
