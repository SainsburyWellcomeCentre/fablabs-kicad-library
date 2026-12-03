"""Tests for tools/fablib/setup.py: configuring KiCad and keeping the library up to date.

    python -m unittest discover -s tools/tests -v

The update tests need git and are skipped without it.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

from fablib import setup  # noqa: E402

GIT = shutil.which("git")


class TestVersion(unittest.TestCase):
    def test_version_tuple(self):
        self.assertEqual(setup.version_tuple("10.0.1"), (10, 0, 1))
        self.assertEqual(setup.version_tuple("10.0.8-rc1"), (10, 0, 8))
        self.assertEqual(setup.version_tuple("10.99.0-123-gabc"), (10, 99, 0))
        self.assertLess(setup.version_tuple("10.0.1"), setup.KICAD_MIN_FOR_JOBSETS)
        self.assertGreaterEqual(setup.version_tuple("10.0.5"), setup.KICAD_MIN_FOR_JOBSETS)


class TestConfig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.config = Path(self._tmp.name)
        self.repo = Path("C:/libs/fablabs") if sys.platform == "win32" else Path("/libs/fablabs")

    def write(self, name: str, text: str) -> Path:
        p = self.config / name
        p.write_text(text, encoding="utf-8")
        return p

    def apply(self, change):
        if change and change.new_text is not None:
            change.path.write_text(change.new_text, encoding="utf-8")

    def test_path_variables(self):
        self.write("kicad_common.json", json.dumps({"environment": {"vars": {"OTHER": "x"}}}))
        change = setup.plan_common_json(self.config, self.repo)
        self.assertEqual(len(change.summary), 2)
        self.apply(change)
        vars_ = json.loads((self.config / "kicad_common.json").read_text(encoding="utf-8"))["environment"]["vars"]
        self.assertEqual(vars_[setup.PATH_VAR], str(self.repo))
        self.assertEqual(vars_[setup.TEMPLATE_VAR], str(self.repo / "templates"))
        self.assertEqual(vars_["OTHER"], "x")
        self.assertIsNone(setup.plan_common_json(self.config, self.repo))      # second run: nothing to do

    def test_missing_common_json_asks_to_start_kicad(self):
        with self.assertRaises(setup.SetupError):
            setup.plan_common_json(self.config, self.repo)

    def test_table_row_added_fixed_and_enabled(self):
        stock = '(fp_lib_table\n\t(version 7)\n\t(lib (name "KiCad") (type "Table") (uri "x/fp-lib-table") (options "") (descr ""))\n)\n'
        path = self.write("fp-lib-table", stock)
        folder = f"{setup.LIB_NAME}.pretty"
        change = setup.plan_table(self.config, "fp-lib-table", "fp_lib_table", folder)
        self.assertIn("add", change.summary[0])
        self.apply(change)
        text = path.read_text(encoding="utf-8")
        self.assertIn('(name "KiCad")', text)
        self.assertIn(f'(uri "${{{setup.PATH_VAR}}}/{folder}")', text)
        self.assertIsNone(setup.plan_table(self.config, "fp-lib-table", "fp_lib_table", folder))
        # an old path, or a disabled row, is rewritten in place
        for broken in (text.replace(f"${{{setup.PATH_VAR}}}/{folder}", "C:/old/place.pretty"),
                       text.replace('(descr "FabLabs KiCad library")', '(descr "FabLabs KiCad library") (disabled)')):
            with self.subTest(broken=broken[-120:]):
                path.write_text(broken, encoding="utf-8")
                change = setup.plan_table(self.config, "fp-lib-table", "fp_lib_table", folder)
                self.assertIsNotNone(change)
                self.apply(change)
                self.assertEqual(path.read_text(encoding="utf-8"), text)


@unittest.skipUnless(GIT, "git not installed")
class TestUpdate(unittest.TestCase):
    """A shared 'GitHub' (bare repo), a teammate who pushes, and the user whose library updates."""

    def git(self, cwd: Path, *args: str) -> str:
        p = subprocess.run([GIT, "-C", str(cwd), *args], capture_output=True, text=True)
        if p.returncode:
            raise AssertionError(f"git {' '.join(args)}: {p.stderr}")
        return p.stdout.strip()

    def commit(self, repo: Path, name: str, text: str) -> None:
        (repo / name).write_text(text, encoding="utf-8")
        self.git(repo, "add", name)
        self.git(repo, "commit", "-q", "-m", f"{name}: {text}")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.origin, self.mate, self.me = root / "origin.git", root / "mate", root / "me"
        subprocess.run([GIT, "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        for clone in (self.mate, self.me):
            subprocess.run([GIT, "clone", "-q", str(self.origin), str(clone)], check=True, capture_output=True)
            self.git(clone, "config", "user.email", "t@example.com")
            self.git(clone, "config", "user.name", "T")
            self.git(clone, "checkout", "-q", "-B", "main")
        self.commit(self.mate, "a.txt", "1")
        self.git(self.mate, "push", "-q", "origin", "main")
        self.git(self.me, "pull", "-q", "origin", "main")

    def mate_pushes(self, name="a.txt", text="2"):
        self.commit(self.mate, name, text)
        self.git(self.mate, "push", "-q", "origin", "main")

    def test_up_to_date(self):
        r = setup.update(self.me)
        self.assertEqual((r.changed, r.message), (False, ""))

    def test_fast_forward(self):
        self.mate_pushes()
        r = setup.update(self.me)
        self.assertTrue(r.changed)
        self.assertEqual((self.me / "a.txt").read_text(encoding="utf-8"), "2")

    def test_fast_forward_keeps_unrelated_edits(self):
        self.mate_pushes(name="d.txt", text="new")
        (self.me / "a.txt").write_text("mine", encoding="utf-8")     # uncommitted, not touched upstream
        r = setup.update(self.me)
        self.assertTrue(r.changed)
        self.assertEqual((self.me / "a.txt").read_text(encoding="utf-8"), "mine")
        self.assertEqual((self.me / "d.txt").read_text(encoding="utf-8"), "new")

    def test_uncommitted_edit_to_an_updated_file_blocks(self):
        self.mate_pushes()
        (self.me / "a.txt").write_text("mine", encoding="utf-8")
        r = setup.update(self.me)
        self.assertFalse(r.changed)
        self.assertIn("a.txt", r.message)
        self.assertEqual((self.me / "a.txt").read_text(encoding="utf-8"), "mine")

    def test_unpushed_commits_are_reported(self):
        self.commit(self.me, "b.txt", "mine")
        r = setup.update(self.me)
        self.assertFalse(r.changed)
        self.assertIn("Push", r.message)

    def test_diverged_rebases_cleanly(self):
        self.mate_pushes()
        self.commit(self.me, "b.txt", "mine")
        r = setup.update(self.me)
        self.assertTrue(r.changed)
        self.assertIn("1 commit(s) to push", r.message)
        self.assertEqual(self.git(self.me, "rev-list", "--count", "origin/main..HEAD"), "1")
        self.assertEqual((self.me / "a.txt").read_text(encoding="utf-8"), "2")

    def test_diverged_conflict_changes_nothing(self):
        self.mate_pushes()
        self.commit(self.me, "a.txt", "mine")
        head = self.git(self.me, "rev-parse", "HEAD")
        r = setup.update(self.me)
        self.assertFalse(r.changed)
        self.assertIn("conflict", r.message)
        self.assertEqual(self.git(self.me, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(self.me, "status", "--porcelain"), "")

    def test_other_branch_is_left_alone(self):
        self.git(self.me, "checkout", "-q", "-b", "my-work")
        self.mate_pushes()
        r = setup.update(self.me)
        self.assertFalse(r.changed)
        self.assertIn("my-work", r.message)

    def test_offline_is_silent(self):
        self.git(self.me, "remote", "set-url", "origin", str(Path(self._tmp.name) / "nowhere.git"))
        r = setup.update(self.me)
        self.assertEqual((r.changed, r.message), (False, ""))


if __name__ == "__main__":
    unittest.main()
