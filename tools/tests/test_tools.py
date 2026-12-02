"""Tests for the JLC, new-passive, rename, vendor-stock and CSV tools (no network needed).

    python -m unittest discover -s tools/tests -v
"""

import contextlib
import csv
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

from fablib import cli, create, csvio, enrich, fixes, relink, rules  # noqa: E402
from fablib.jlc import JLC, Part, build_description, dielectric, parse_si, passive_name, rkm, volts_code  # noqa: E402
from fablib.rules import Library  # noqa: E402

from test_fablib import copy_library  # noqa: E402

# Trimmed copies of real responses (C25804 = UNI-ROYAL 0603WAF1002T5E, 10k 1% 0603).
LCSC_C25804 = {"code": 200, "result": {
    "productCode": "C25804", "productModel": "0603WAF1002T5E", "brandNameEn": "UNI-ROYAL",
    "encapStandard": "0603", "parentCatalogName": "Resistors", "catalogName": "Chip Resistor - Surface Mount",
    "pdfUrl": "https://datasheet.lcsc.com/datasheet/pdf/0a975aaa49b7c97f38a963127be4a823.pdf?productCode=C25804",
    "productDescEn": "10kΩ ±1% 100mW 0603 Thick Film Resistor", "stockNumber": 1600, "productCycle": "normal",
    "paramVOList": [
        {"paramNameEn": "Resistance", "paramValueEn": "10kΩ"},
        {"paramNameEn": "Tolerance", "paramValueEn": "±1%"},
        {"paramNameEn": "Temperature Coefficient", "paramValueEn": "±100ppm/℃"},
        {"paramNameEn": "Type", "paramValueEn": "Thick Film Resistor"},
        {"paramNameEn": "Power(Watts)", "paramValueEn": "100mW"},
    ]}}
JLCSEARCH_C25804 = {"components": [{
    "lcsc": 25804, "mfr": "0603WAF1002T5E", "package": "0603", "category": "Resistors",
    "subcategory": "Chip Resistor - Surface Mount", "is_basic": True, "is_preferred": False,
    "description": "-55℃~+155℃ 100mW 10kΩ 75V Thick Film Resistor ±1% ±100ppm/℃ 0603 Chip Resistor - Surface Mount ROHS"}]}
RESISTORS_0603_4K7 = {"resistors": [
    {"lcsc": 1854591, "mfr": "TNPU06034K70AZEN00", "resistance": 4700, "tolerance_fraction": 0.0005,
     "is_basic": False, "is_preferred": False, "price1": 0.3},
    {"lcsc": 23162, "mfr": "0603WAF4701T5E", "resistance": 4700, "tolerance_fraction": 0.01,
     "is_basic": True, "is_preferred": False, "price1": 0.0015},
]}


def fake_opener(responses: dict):
    calls = []

    def opener(url: str):
        calls.append(url)
        for key, payload in responses.items():
            if key in url:
                return payload
        return {"components": []} if "jlcsearch" in url else {"code": 200, "result": None}
    opener.calls = calls
    return opener


def resistor_part() -> Part:
    return Part("C25804", mpn="0603WAF1002T5E", manufacturer="UNI-ROYAL", datasheet="https://x/ds.pdf",
                category="Resistors / Chip Resistor - Surface Mount", package="0603",
                params={"Resistance": "10kΩ", "Tolerance": "±1%", "Temperature Coefficient": "±100ppm/℃",
                        "Type": "Thick Film Resistor"}, pcba_type="Basic", in_jlc=True, in_lcsc=True)


class TestValues(unittest.TestCase):
    def test_parse_si(self):
        self.assertAlmostEqual(parse_si("4.7kΩ"), 4700)
        self.assertAlmostEqual(parse_si("4k7"), 4700)
        self.assertAlmostEqual(parse_si("49R9"), 49.9)
        self.assertAlmostEqual(parse_si("100nF"), 1e-7)
        self.assertAlmostEqual(parse_si("2u2"), 2.2e-6)
        self.assertAlmostEqual(parse_si("640mA"), 0.64)
        self.assertEqual(parse_si("0R"), 0)

    def test_rkm(self):
        cases = {(4700, "R"): "4k7", (10000, "R"): "10k", (49.9, "R"): "49R9", (100, "R"): "100R",
                 (1e6, "R"): "1M", (0.12, "R"): "120m", (0, "R"): "0R", (1540, "R"): "1k54",
                 (1e-7, "C"): "100n", (2.2e-6, "C"): "2u2", (3.3e-12, "C"): "3p3", (7e-13, "C"): "700f",
                 (1e-5, "C"): "10u"}
        for (v, kind), want in cases.items():
            self.assertEqual(rkm(v, kind), want, (v, kind))

    def test_volts_and_dielectric(self):
        self.assertEqual(volts_code("16V"), "16V")
        self.assertEqual(volts_code("6.3V"), "6V3")
        self.assertEqual(dielectric("NP0"), "C0G")
        self.assertEqual(dielectric("x7r"), "X7R")


class TestDescriptions(unittest.TestCase):
    def test_build_from_template(self):
        d, missing = build_description("Resistor, {Package}, {Resistance Ω}, {±% Range}, {±ppm/℃}, {Film Type}",
                                       resistor_part())
        self.assertEqual(d, "Resistor, 0603, 10kΩ, ±1%, ±100ppm/℃, Thick Film")
        self.assertEqual(missing, [])

    def test_missing_data_drops_segment(self):
        p = resistor_part()
        p.params.pop("Temperature Coefficient")
        d, missing = build_description("Resistor, {Package}, {±ppm/℃}", p)
        self.assertEqual(d, "Resistor, 0603")
        self.assertEqual(missing, ["±ppm/℃"])

    def test_unknown_placeholder_generates_nothing(self):
        d, missing = build_description("Thing, {Package}, {Flux Capacity}", resistor_part())
        self.assertEqual(d, "")
        self.assertEqual(missing, ["Flux Capacity"])

    def test_passive_names(self):
        self.assertEqual(passive_name(resistor_part(), "!R"), ("R_0603_10k", "10k"))
        c = Part("C1525", category="Capacitors / Multilayer Ceramic Capacitors MLCC - SMD / SMT", package="0402",
                 params={"Capacitance": "100nF", "Voltage Rating": "16V", "Temperature Coefficient": "X7R"})
        self.assertEqual(passive_name(c, "!C"), ("C_0402_100n_16V_X7R", "100n"))
        r = resistor_part()
        r.params["Tolerance"] = "±0.1%"
        self.assertEqual(passive_name(r, "!R")[0], "R_0603_10k_0.1%")


class TestClient(unittest.TestCase):
    def test_part_merges_sources_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            op = fake_opener({"wmsc.lcsc.com": LCSC_C25804, "search=C25804": JLCSEARCH_C25804})
            c = JLC(Path(tmp), opener=op)
            p = c.part("c25804")
            self.assertEqual((p.mpn, p.manufacturer, p.package, p.pcba_type),
                             ("0603WAF1002T5E", "UNI-ROYAL", "0603", "Basic"))
            self.assertEqual(p.category, "Resistors / Chip Resistor - Surface Mount")
            self.assertTrue(p.datasheet.endswith("C25804"))
            n = len(op.calls)
            JLC(Path(tmp), offline=True, opener=op).part("C25804")      # served from the cache
            self.assertEqual(len(op.calls), n)

    def test_unknown_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(JLC(Path(tmp), opener=fake_opener({})).part("C1"))


class LibTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        copy_library(self.root)
        self.lib = Library(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def reload(self) -> Library:
        self.lib = Library(self.root)
        return self.lib


class TestEnrich(LibTestCase):
    def test_fills_empty_fields_and_flags_wrong_names(self):
        s = next(s for s in self.lib.symbols.values() if s.extends == "!R")
        enrich.set_field(self.lib, s, "JLCPCB Part #", "C25804")
        enrich.set_field(self.lib, s, "MFR.Part #", "0603WAF1002T5E")
        enrich.set_field(self.lib, s, "Datasheet", "")
        enrich.set_field(self.lib, s, "Description", "Resistor, {Package}")
        s.save()
        client = JLC(self.root / ".cache", opener=fake_opener({"wmsc.lcsc.com": LCSC_C25804,
                                                                "search=C25804": JLCSEARCH_C25804}))
        lib = self.reload()
        [r] = enrich.enrich(lib, client, only=lambda n: n == s.name, write=True)
        self.assertTrue(any(c.startswith("Datasheet = ") for c in r.changes), r.changes)
        if s.name != "R_0603_10k":
            self.assertTrue(any("name implies a different part" in e for e in r.errors), r.errors)
        s2 = self.reload().symbols[s.name]
        self.assertTrue(s2.field("Datasheet").startswith("https://"))
        self.assertEqual(s2.field("Description"), "Resistor, 0603, 10kΩ, ±1%, ±100ppm/℃, Thick Film")

    def test_mpn_mismatch_is_an_error_and_not_overwritten(self):
        s = next(s for s in self.lib.symbols.values() if s.extends == "!R")
        enrich.set_field(self.lib, s, "JLCPCB Part #", "C25804")
        enrich.set_field(self.lib, s, "MFR.Part #", "SOMETHING-ELSE")
        s.save()
        client = JLC(self.root / ".cache", opener=fake_opener({"wmsc.lcsc.com": LCSC_C25804,
                                                                "search=C25804": JLCSEARCH_C25804}))
        [r] = enrich.enrich(self.reload(), client, only=lambda n: n == s.name, write=True)
        self.assertTrue(any("MFR.Part #" in e for e in r.errors))
        self.assertEqual(self.reload().symbols[s.name].field("MFR.Part #"), "SOMETHING-ELSE")

    def test_same_mpn_ignores_leading_zeros(self):
        self.assertTrue(enrich.same_mpn("0532610371", "532610371"))
        self.assertFalse(enrich.same_mpn("0532610671", "A1251WR-S-6P"))


class TestManufacturers(LibTestCase):
    def test_lookup_ignores_case_and_punctuation(self):
        self.assertEqual(self.lib.canonical_manufacturer("TI"), "Texas Instruments")
        self.assertEqual(self.lib.canonical_manufacturer("UNI-ROYAL(Uniroyal Elec)"), "UNI-ROYAL")
        self.assertEqual(self.lib.canonical_manufacturer("murata electronics"), "Murata")
        self.assertEqual(self.lib.canonical_manufacturer("Texas Instruments"), "Texas Instruments")
        self.assertIsNone(self.lib.canonical_manufacturer("Acme Widgets"))

    def test_fix_rewrites_aliases_and_audit_flags_unknown_names(self):
        s1, s2 = [s for s in self.lib.symbols.values() if s.extends == "!R"][:2]
        enrich.set_field(self.lib, s1, "Manufacturer", "muRata")
        enrich.set_field(self.lib, s2, "Manufacturer", "Acme Widgets")
        s1.save()
        s2.save()
        lib = self.reload()
        flagged = {(i.rule, i.item) for i in rules.run(lib)}
        self.assertIn(("sym-manufacturer-alias", s1.name), flagged)
        self.assertIn(("sym-manufacturer-unknown", s2.name), flagged)
        fixes.apply(lib, ["sym-manufacturer-alias"], None, write=True)
        self.assertEqual(self.reload().symbols[s1.name].field("Manufacturer"), "Murata")

    def test_enrich_fills_canonical_name(self):
        s = next(s for s in self.lib.symbols.values() if s.extends == "!R")
        enrich.set_field(self.lib, s, "JLCPCB Part #", "C25804")
        enrich.set_field(self.lib, s, "MFR.Part #", "0603WAF1002T5E")
        enrich.set_field(self.lib, s, "Manufacturer", "")
        s.save()
        client = JLC(self.root / ".cache", opener=fake_opener({"wmsc.lcsc.com": LCSC_C25804,
                                                                "search=C25804": JLCSEARCH_C25804}))
        enrich.enrich(self.reload(), client, only=lambda n: n == s.name, write=True)
        self.assertEqual(self.reload().symbols[s.name].field("Manufacturer"), "UNI-ROYAL")


class TestNewPassive(LibTestCase):
    def test_search_prefers_basic(self):
        client = JLC(self.root / ".cache", opener=fake_opener({"resistors/list.json": RESISTORS_0603_4K7}))
        rows = create.find_resistors(client, "0603", "4k7", 1.0)
        self.assertEqual(rows[0]["lcsc"], 23162)

    def test_creates_clean_derived_symbol(self):
        part = resistor_part()
        part.code, part.params["Resistance"] = "C99999", "12kΩ"
        p = create.plan(self.lib, part)
        self.assertEqual((p.name, p.value, p.base), ("R_0603_12k", "12k", "!R"))
        self.assertEqual(p.footprint, f"{self.lib.name}:R_0603_1608M")
        create.write(create.build_symbol(self.lib, p))
        lib = self.reload()
        s = lib.symbols["R_0603_12k"]
        self.assertEqual(s.extends, "!R")
        self.assertEqual(s.field("JLCPCB Part #"), "C99999")
        self.assertEqual(s.field("Part Version"), create.NEW_PART_VERSION)
        self.assertEqual([f.name for f in s.fields if f.name in lib.cfg["symbol"]["fields"]["order"]],
                         [f for f in lib.cfg["symbol"]["fields"]["order"] if s.field(f) is not None])
        issues = [i for i in rules.run(lib) if i.item == "R_0603_12k" and i.severity == "error"]
        self.assertEqual(issues, [])

    def test_refuses_to_overwrite(self):
        p = create.plan(self.lib, resistor_part(), name="R_0603_10k")
        with self.assertRaises(Exception):
            create.write(create.build_symbol(self.lib, p))


class TestRename(LibTestCase):
    def test_rename_symbol_updates_children_and_blocks(self):
        base = "!R"
        child = next(s.name for s in self.lib.symbols.values() if s.extends == base)
        relink.rename_symbol(self.lib, base, "!Res", write=True)
        lib = self.reload()
        self.assertIn("!Res", lib.symbols)
        self.assertNotIn("!R", lib.symbols)
        self.assertEqual(lib.symbols[child].extends, "!Res")
        self.assertEqual(lib.load_errors, [])

    def test_rename_footprint_updates_symbols(self):
        users = [s.name for s in self.lib.symbols.values() if s.field("Footprint") == f"{self.lib.name}:R_0603_1608M"]
        self.assertTrue(users)
        relink.rename_footprint(self.lib, "R_0603_1608M", "R_0603_1608Metric", write=True)
        lib = self.reload()
        self.assertIn("R_0603_1608Metric", lib.footprints)
        for u in users:
            self.assertEqual(lib.symbols[u].field("Footprint"), f"{lib.name}:R_0603_1608Metric")
        used = {b.name: b.footprints for b in lib.blocks}
        self.assertFalse(any(fp.endswith(":R_0603_1608M") for fps in used.values() for fp in fps))

    def plant_stp_model(self) -> str:
        """Give one footprint a '.stp' model (independent of the repo's current state)."""
        prefix = self.lib.cfg["models"]["prefix"]
        fp = next(f for f in self.lib.footprints.values()
                  if len(f.models) == 1 and (self.lib.model_file_for(f.models[0]) or "") in self.lib.model_files)
        old = self.lib.model_file_for(fp.models[0])
        stp = "Planted_Model.stp"
        self.lib.model_files[old].rename(self.lib.model_dir / stp)
        fp.node.first("model").set_value(0, prefix + stp, string=True)
        fp.save()
        self.reload()
        return stp

    def test_rename_model_and_auto_plan(self):
        stp = self.plant_stp_model()
        plan = relink.auto_renames(self.lib)
        target = next(new for kind, old, new, _ in plan if kind == "model" and old == stp)
        relink.rename_model(self.lib, stp, target, write=True)
        lib = self.reload()
        self.assertIn(target, lib.model_files)
        self.assertNotIn(stp, lib.model_files)
        self.assertTrue(any(lib.model_file_for(m) == target for fp in lib.footprints.values() for m in fp.models))

    def test_case_only_rename(self):
        """R_..._54K9 -> R_..._54k9 must rename the file too (Windows paths compare case-insensitively)."""
        old = next(s.name for s in self.lib.symbols.values() if s.extends == "!R")
        new = old.swapcase().replace("!", "!")
        relink.rename_symbol(self.lib, old, new, write=True)
        names = [p.name for p in self.lib.sym_dir.iterdir()]
        self.assertIn(f"{new}.kicad_sym", names)
        self.assertNotIn(f"{old}.kicad_sym", names)

    def test_dry_run_writes_nothing(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        relink.rename_footprint(self.lib, "R_0603_1608M", "R_0603_X", write=False)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_house_footprint_name(self):
        self.assertEqual(relink.house_footprint_name("R_1206_3216Metric"), "R_1206_3216M")
        self.assertEqual(relink.house_footprint_name("SOIC-8_3.9x4.9mm_P1.27mm"), "SOIC-8_3.9x4.9mm_P1.27mm")


class TestVendorStock(LibTestCase):
    def test_copies_stock_footprint_and_model(self):
        share = self.root / "share"
        (share / "footprints" / "Resistor_SMD.pretty").mkdir(parents=True)
        (share / "3dmodels" / "Resistor_SMD.3dshapes").mkdir(parents=True)
        src_fp = self.lib.footprints["R_0603_1608M"].path.read_text(encoding="utf-8")
        src_fp = src_fp.replace('(footprint "R_0603_1608M"', '(footprint "R_4242_1111Metric"', 1)
        import re
        src_fp = re.sub(r'\(model "[^"]*"', '(model "${KICAD10_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_4242_1111Metric.step"', src_fp)
        (share / "footprints" / "Resistor_SMD.pretty" / "R_4242_1111Metric.kicad_mod").write_text(src_fp, encoding="utf-8")
        (share / "3dmodels" / "Resistor_SMD.3dshapes" / "R_4242_1111Metric.step").write_text("ISO-10303-21;", encoding="utf-8")
        s = next(s for s in self.lib.symbols.values() if s.extends == "!R")
        relink.set_field(self.lib, s, "Footprint", "Resistor_SMD:R_4242_1111Metric")
        s.save()
        changes, problems = relink.vendor_stock(self.reload(), share, write=True)
        lib = self.reload()
        self.assertIn("R_4242_1111M", lib.footprints)
        self.assertEqual(lib.symbols[s.name].field("Footprint"), f"{lib.name}:R_4242_1111M")
        self.assertIn("R_4242_1111M.step", lib.model_files)
        self.assertEqual(lib.footprints["R_4242_1111M"].models, [lib.cfg["models"]["prefix"] + "R_4242_1111M.step"])


class TestCsv(LibTestCase):
    def test_round_trip(self):
        out = self.root / "parts.csv"
        n = csvio.export_csv(self.lib, out)
        self.assertEqual(n, len(self.lib.symbols))
        with open(out, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        target = next(r for r in rows if r["Base"] == "!R")
        target["Datasheet"] = "https://example.com/new.pdf"
        with open(out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        results, problems = csvio.import_csv(self.reload(), out, write=False)
        self.assertEqual(len(results), 1, results)
        results, _ = csvio.import_csv(self.reload(), out, write=True)
        self.assertEqual(self.reload().symbols[target["Name"]].field("Datasheet"), "https://example.com/new.pdf")
        self.assertEqual(csvio.import_csv(self.reload(), out, write=False)[0], {})

    def test_import_keeps_standard_manufacturer_names(self):
        out = self.root / "parts.csv"
        csvio.export_csv(self.lib, out)
        with open(out, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        target = next(r for r in rows if r["Manufacturer"] == "UNI-ROYAL" or r["Manufacturer"].startswith("UNI-ROYAL"))
        target["Manufacturer"] = "UNI-ROYAL(Uniroyal Elec)"
        with open(out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        csvio.import_csv(self.reload(), out, write=True)
        self.assertEqual(self.reload().symbols[target["Name"]].field("Manufacturer"), "UNI-ROYAL")


class TestBaseline(LibTestCase):
    def test_baseline_hides_known_issues(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self._check_baseline()

    def _check_baseline(self):
        base = self.root / "baseline.json"
        self.assertEqual(cli.main(["--root", str(self.root), "audit", "--write-baseline", str(base)]), 0)
        self.assertTrue(json.loads(base.read_text(encoding="utf-8"))["issues"])
        self.assertEqual(cli.main(["--root", str(self.root), "audit", "--baseline", str(base)]), 0)
        # a new error must still fail
        s = next(s for s in self.lib.symbols.values() if s.extends == "!R")
        relink.set_field(self.lib, s, "JLCPCB Part #", "not-a-number")
        s.save()
        self.assertEqual(cli.main(["--root", str(self.root), "audit", "--baseline", str(base)]), 1)


if __name__ == "__main__":
    unittest.main()
