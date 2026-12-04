"""Tests for tools/fablib/setup.py: configuring KiCad to use this library.

    python -m unittest discover -s tools/tests -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

from fablib import setup  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
