"""Self-tests for tools/fablib.  Run from the repo root:

    python -m unittest discover -s tools/tests -v
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

from fablib import fixes, model, rules, sexpr  # noqa: E402
from fablib.rules import Library, normalize_category, sanitize_name  # noqa: E402

REPO = TOOLS.parent


def library_files():
    lib = Library(REPO)
    files = list(lib.sym_dir.glob("*.kicad_sym")) + list(lib.fp_dir.glob("*.kicad_mod"))
    files += list(lib.block_dir.glob("*/*.kicad_sch")) + list(lib.block_dir.glob("*/*.kicad_pcb"))
    return files


def copy_library(dest: Path) -> Library:
    """Copy the library (3D models as empty placeholders - only their names matter) into dest."""
    src = Library(REPO)
    for d in (src.sym_dir, src.fp_dir, src.block_dir):
        shutil.copytree(d, dest / d.name)
    (dest / src.model_dir.name).mkdir()
    for name in src.model_files:
        (dest / src.model_dir.name / name).touch()
    return Library(dest)


class TestSexpr(unittest.TestCase):
    def test_round_trip_every_library_file(self):
        """Parsing then writing must reproduce every file byte for byte - the basis of safe edits."""
        files = library_files()
        self.assertGreater(len(files), 100)
        for f in files:
            with open(f, encoding="utf-8", newline="") as fh:
                raw = fh.read()
            with self.subTest(file=f.name):
                self.assertEqual(sexpr.parse(raw).dumps(), raw)

    def test_strings_and_escapes(self):
        doc = sexpr.parse('(a "x \\"q\\" \\\\ y" b)')
        self.assertEqual(doc.root.value(0), 'x "q" \\ y')
        self.assertEqual(sexpr.unquote(sexpr.quote('a"b\\c')), 'a"b\\c')

    def test_build_formats_like_kicad(self):
        root = sexpr.parse("(lib\n\t(symbol \"x\"\n\t\t(in_bom yes)\n\t)\n)\n").root
        sym = root.first("symbol")
        sym.append(sexpr.build(["property", sexpr.Q("A"), sexpr.Q(""), ["at", 0, 1.27, 0],
                                ["effects", ["font", ["size", 1.27, 1.27]]]]), depth=1)
        out = sexpr.Document([root], "\n").dumps()
        self.assertIn('\n\t\t(property "A" ""\n\t\t\t(at 0 1.27 0)\n\t\t\t(effects\n\t\t\t\t(font\n'
                      '\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t)\n\t\t\t)\n\t\t)\n\t)', out)

    def test_insert_keeps_crlf_line_endings(self):
        """Windows checkouts (core.autocrlf) use CRLF; inserted nodes must not mix in bare LF."""
        root = sexpr.parse('(lib\r\n\t(symbol "x"\r\n\t\t(in_bom yes)\r\n\t)\r\n)\r\n').root
        root.first("symbol").append(sexpr.build(["property", sexpr.Q("A"), sexpr.Q(""), ["at", 0, 0, 0]]), depth=1)
        out = sexpr.Document([root], "\r\n").dumps()
        self.assertEqual(out.count("\n"), out.count("\r\n"), out)

    def test_fmt_num(self):
        self.assertEqual(sexpr.fmt_num(0.1), "0.1")
        self.assertEqual(sexpr.fmt_num(2.0), "2")
        self.assertEqual(sexpr.fmt_num(0.087), "0.087")
        self.assertEqual(sexpr.fmt_num(-0.0), "0")


class TestHelpers(unittest.TestCase):
    def test_normalize_category(self):
        self.assertEqual(normalize_category("Resistors/Chip Resistor - Surface Mount"),
                         "Resistors / Chip Resistor - Surface Mount")
        self.assertEqual(normalize_category("Circuit Protection  /  ESD and Surge Protection (TVS/ESD)"),
                         "Circuit Protection / ESD and Surge Protection (TVS/ESD)")
        self.assertEqual(normalize_category("Inductors, Coils, Chokes / "), "Inductors, Coils, Chokes")

    def test_sanitize_name(self):
        self.assertEqual(sanitize_name("TB67H450FNG,EL"), "TB67H450FNG_EL")
        self.assertEqual(sanitize_name("TYPE-C 16PIN 2MD(073)"), "TYPE-C_16PIN_2MD_073")
        self.assertEqual(sanitize_name("S3B-EH(LF)(SN)"), "S3B-EH_LF_SN")


class TestAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = Library(REPO)
        cls.issues = rules.run(cls.lib)

    def test_loads_everything(self):
        self.assertEqual(self.lib.load_errors, [])
        self.assertGreater(len(self.lib.symbols), 0)
        self.assertGreater(len(self.lib.footprints), 0)

    def test_every_rule_has_valid_metadata(self):
        for r in rules.RULES.values():
            self.assertIn(r.severity, rules.SEVERITIES)
            self.assertIn(r.kind, ("symbol", "footprint", "model", "block"))

    def test_issue_items_exist(self):
        names = set(self.lib.symbols) | set(self.lib.footprints) | {b.name for b in self.lib.blocks} \
            | set(self.lib.model_files) | {s.name for s in self.lib.symbols.values()} \
            | {f.name for f in self.lib.footprints.values()}
        for i in self.issues:
            self.assertIn(i.item, names, i)


def plant_defects(lib: Library) -> None:
    """Break a symbol and a footprint in known, fixable ways (independent of the repo's current state)."""
    sym = next(s for s in lib.symbols.values() if s.extends == "!R")
    cat = sym.field_node("JLCPCB Category")
    cat.set_value(1, "Resistors/Chip Resistor - Surface Mount ", string=True)        # spacing + whitespace
    sym.node.remove(sym.field_node("Part Version"))                                  # missing field
    first_prop = next(sym.node.lists("property"))
    sym.node.items.remove(first_prop)                                                # wrong order
    sym.node.items.insert(len(sym.node.items) - 2, first_prop)
    sym.save()
    fp = next(f for f in lib.footprints.values() if any(g.layer == "F.SilkS" for g in f.graphics))
    for n in fp.node.lists():
        if n.head == "fp_line" and n.get("layer") == "F.SilkS":
            n.first("stroke").first("width").set_value(0, 0.3)                       # wrong silk width
    fp.save()


class TestFix(unittest.TestCase):
    def test_fix_repairs_planted_defects_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            plant_defects(copy_library(Path(tmp)))
            lib = Library(Path(tmp))
            before = len(rules.run(lib))
            first = fixes.apply(lib, None, None, write=True)
            self.assertGreaterEqual(len(first), 2, "expected the planted defects to be fixed")

            lib2 = Library(Path(tmp))
            self.assertEqual(lib2.load_errors, [])
            self.assertLess(len(rules.run(lib2)), before)

            second = fixes.apply(lib2, None, None, write=False)
            self.assertEqual(second, {}, f"fix is not idempotent: {list(second.items())[:3]}")

    def test_fixed_rules_are_clean(self):
        """After fixing, the purely mechanical rules report nothing."""
        mechanical = {"sym-field-missing", "sym-field-order", "sym-field-whitespace", "sym-category-format",
                      "sym-designator", "sym-box-body", "fp-file-name", "fp-line-width", "fp-text-size"}
        with tempfile.TemporaryDirectory() as tmp:
            plant_defects(copy_library(Path(tmp)))
            fixes.apply(Library(Path(tmp)), None, None, write=True)
            left = [i for i in rules.run(Library(Path(tmp))) if i.rule in mechanical]
            self.assertEqual(left, [])

    def test_field_order_leaves_ki_locked_where_kicad_puts_it(self):
        """KiCad saves ki_locked before ki_keywords; fix must not move it (or fix/canonicalize would fight)."""
        with tempfile.TemporaryDirectory() as tmp:
            lib = copy_library(Path(tmp))
            s = next(s for s in lib.symbols.values() if s.extends == "!R")
            kw = s.field_node("ki_keywords")
            idx = next(i for i, it in enumerate(s.node.items) if it is kw)
            s.node.insert(idx, fixes._new_property("ki_locked", ""), depth=1)
            names = [f.name for f in s.fields]
            self.assertEqual(fixes.fix_field_order(lib, s), [])
            self.assertEqual([f.name for f in s.fields], names)

    def test_fab_text_is_fixed_size_and_hidden_fields_are_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = copy_library(Path(tmp))
            fp = lib.footprints["R_0603_1608M"]
            fab = [n for n in fp.node.lists("property") if (n.get("layer") or "").endswith("Fab")]
            shown = next(n for n in fab if not model._hidden(n))
            hidden = next(n for n in fab if model._hidden(n))
            for n in (shown, hidden):
                n.first("effects").first("font").first("size").set_value(0, 0.8)
                n.first("effects").first("font").first("size").set_value(1, 0.8)
            fp.save()
            lib = Library(Path(tmp))
            self.assertIn("R_0603_1608M", {i.item for i in rules.run(lib) if i.rule == "fp-text-size"})
            fixes.apply(lib, ["fp-text-size"], lambda n: n == "R_0603_1608M", write=True)
            fp = Library(Path(tmp)).footprints["R_0603_1608M"]
            texts = {t.name: t for t in fp.texts if t.layer.endswith("Fab")}
            self.assertEqual(texts[shown.value(0)].font, (0.1, 0.1, 0.015))
            self.assertEqual(texts[hidden.value(0)].font[:2], (0.8, 0.8))

    def test_molex_parts_use_the_ten_digit_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = copy_library(Path(tmp))
            s = next(s for s in lib.symbols.values() if s.field("Manufacturer") == "Molex")
            self.assertEqual([i for i in rules.run(lib) if i.rule == "sym-name-maker-format"], [])
            fixes.set_field(lib, s, "MFR.Part #", s.name.lstrip("0"))                    # 532610671
            fixes.set_field(lib, s, "Footprint", f"{lib.name}:{s.name[1:6]}-{s.name[6:]}")  # 53261-0671
            s.save()
            found = [i.message for i in rules.run(Library(Path(tmp))) if i.rule == "sym-name-maker-format"]
            self.assertEqual(len(found), 2, found)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            plant_defects(copy_library(Path(tmp)))
            snapshot = {p: p.read_bytes() for p in Path(tmp).rglob("*.kicad_*") if p.is_file()}
            self.assertTrue(fixes.apply(Library(Path(tmp)), None, None, write=False))
            for p, data in snapshot.items():
                self.assertEqual(p.read_bytes(), data, p.name)


if __name__ == "__main__":
    unittest.main()
