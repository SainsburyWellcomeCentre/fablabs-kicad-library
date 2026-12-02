"""Tests for tools/jlcstack (JLCPCB stackups and design rules).

    python -m unittest discover -s tools/tests -v

The DRC test needs kicad-cli and is skipped without it.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

from fablib import sexpr  # noqa: E402
from jlcstack import apply, check, cli, data, generate  # noqa: E402

D = data.load()


def strip_comments(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


class TestData(unittest.TestCase):
    def test_stackups_add_up(self):
        """Every stackup is within JLC's +-10 % of its nominal thickness and has one dielectric per gap."""
        for s in D.stackups.values():
            with self.subTest(s.id):
                self.assertEqual(len(s.dielectrics), s.layers - 1)
                total = s.total(D.copper_mm(1, False), D.copper_mm(0.5, True))
                self.assertLess(abs(total - s.thickness) / s.thickness, 0.10, f"{total:.3f} mm")
                for diel in s.dielectrics:
                    for mat, t in diel.plies:
                        self.assertIn(mat, D.stack_cfg["materials"])
                        self.assertGreater(t, 0)

    def test_rules_follow_capabilities(self):
        o = data.Options()
        self.assertEqual(data.rules_for(D, D.stackups["JLC04161H-7628"], o).board["min_track_width"], 0.09)
        self.assertEqual(data.rules_for(D, D.stackups["JLC-2L-1.6mm"], o).board["min_track_width"], 0.10)
        self.assertEqual(data.rules_for(D, D.stackups["JLC04161H-7628"], data.Options(outer_oz=2)).board["min_track_width"], 0.15)
        mn = data.rules_for(D, D.stackups["JLC04161H-7628"], data.Options(profile="minimum"))
        self.assertEqual(mn.board["min_through_hole_diameter"], 0.15)
        self.assertFalse(any(r.name.startswith("JLC price") for r in mn.dru))

    def test_unsupported_copper_is_refused(self):
        with self.assertRaises(ValueError):
            data.rules_for(D, D.stackups["JLC-2L-1.6mm"], data.Options(outer_oz=3.5))


class TestGenerate(unittest.TestCase):
    def test_files_parse_and_match_the_stackup(self):
        for sid in ("JLC-2L-1.6mm", "JLC04161H-7628A", "JLC06161H-3313B"):
            s = D.stackups[sid]
            with self.subTest(sid), tempfile.TemporaryDirectory() as tmp:
                folder = generate.write_template(D, s, data.Options(), Path(tmp))
                root = sexpr.load(folder / f"{sid}.kicad_pcb").root
                self.assertEqual(apply.copper_layer_count(root), s.layers)
                stack = root.first("setup").first("stackup")
                diel = [n for n in stack.lists("layer") if n.value(0, "").startswith("dielectric")]
                self.assertEqual(len(diel), len(s.dielectrics))
                sexpr.parse(strip_comments((folder / f"{sid}.kicad_dru").read_text(encoding="utf-8")))
                pro = json.loads((folder / f"{sid}.kicad_pro").read_text(encoding="utf-8"))
                self.assertEqual(pro["board"]["design_settings"]["rules"]["min_track_width"],
                                 data.rules_for(D, s, data.Options()).board["min_track_width"])
                self.assertTrue((folder / "meta" / "info.html").exists())

    def test_shipped_templates_are_current(self):
        """templates/ must be regenerated (`jlcstack template --all`) after editing jlcpcb/*.toml."""
        for sid in cli.SHIPPED:
            s = D.stackups[sid]
            path = cli.TEMPLATES_DIR / sid / f"{sid}.kicad_dru"
            with self.subTest(sid):
                self.assertTrue(path.exists(), f"{path} missing - run: python tools/jlcstack template --all")
                want = generate.dru_text(D, s, data.Options(), data.rules_for(D, s, data.Options()))
                self.assertEqual(path.read_text(encoding="utf-8").replace("\r\n", "\n"), want,
                                 "out of date - run: python tools/jlcstack template --all")


class TestJoinedPads(unittest.TestCase):
    def test_stacked_symbol_pins_share_a_net(self):
        """USB-C: the symbol stacks GND (A1/A12/B1/B12) and VBUS (A4/A9/B4/B9); the data pins stay apart."""
        from fablib.rules import Library
        from jlcstack.footprints import joined_pads

        usb = joined_pads(Library(TOOLS.parent))["TYPE-C_16PIN_2MD_073"]
        self.assertEqual(len({usb[p] for p in ("A1", "A12", "B1", "B12")}), 1)
        self.assertEqual(len({usb[p] for p in ("A4", "A9", "B4", "B9")}), 1)
        self.assertNotEqual(usb["A1"], usb["A4"])
        self.assertNotIn("A5", usb)


class TestApply(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        folder = generate.write_template(D, D.stackups["JLC-2L-1.0mm"], data.Options(), tmp, name="proj")
        (folder / "proj.kicad_pro").unlink()
        (folder / "proj.kicad_dru").write_text('(version 1)\n# mine\n(rule "keep me"\n\t(constraint track_width (min 0.11mm)))\n'
                                               '(rule "JLC: stale"\n\t(constraint track_width (min 9mm)))\n', encoding="utf-8")
        self.pro = folder / "proj.kicad_pro"

    def tearDown(self):
        self._tmp.cleanup()

    def test_apply_replaces_stackup_and_keeps_user_rules(self):
        apply.apply(D, D.stackups["JLC-2L-1.6mm"], data.Options(), self.pro, write=True)
        root = sexpr.load(self.pro.with_suffix(".kicad_pcb")).root
        core = next(n for n in root.first("setup").first("stackup").lists("layer") if n.get("type") == "core")
        self.assertEqual(core.get("thickness"), "1.53")
        dru = self.pro.with_suffix(".kicad_dru").read_text(encoding="utf-8")
        self.assertIn('"keep me"', dru)
        self.assertNotIn('"JLC: stale"', dru)
        pro = json.loads(self.pro.read_text(encoding="utf-8"))
        self.assertEqual(pro["board"]["design_settings"]["rules"]["min_track_width"], 0.10)
        self.assertTrue(list((self.pro.parent / "proj-backups").glob("jlcstack-*/proj.kicad_pcb")))
        # applying twice changes nothing more
        before = self.pro.with_suffix(".kicad_pcb").read_text(encoding="utf-8")
        apply.apply(D, D.stackups["JLC-2L-1.6mm"], data.Options(), self.pro, write=True)
        self.assertEqual(self.pro.with_suffix(".kicad_pcb").read_text(encoding="utf-8"), before)

    def test_apply_turns_on_silk_clipping(self):
        apply.apply(D, D.stackups["JLC-2L-1.6mm"], data.Options(), self.pro, write=True)
        plot = sexpr.load(self.pro.with_suffix(".kicad_pcb")).root.first("setup").first("pcbplotparams")
        self.assertEqual(plot.get("subtractmaskfromsilk"), "yes")

    def test_layer_count_mismatch_is_refused(self):
        with self.assertRaises(apply.ApplyError):
            apply.apply(D, D.stackups["JLC04161H-7628"], data.Options(), self.pro, write=True)

    def test_dry_run_writes_nothing(self):
        files = {p: p.read_bytes() for p in self.pro.parent.rglob("*") if p.is_file()}
        apply.apply(D, D.stackups["JLC-2L-1.6mm"], data.Options(), self.pro, write=False)
        self.assertEqual(files, {p: p.read_bytes() for p in self.pro.parent.rglob("*") if p.is_file()})


@unittest.skipUnless(check.find_kicad_cli(), "kicad-cli not installed")
class TestKiCadDrc(unittest.TestCase):
    def test_footprint_check_finds_silk_on_pads(self):
        from jlcstack.footprints import check_footprints

        good = TOOLS.parent / "!fablabs-kicad-library.pretty" / "R_0603_1608M.kicad_mod"
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "BAD.kicad_mod"
            bad.write_text(
                '(footprint "BAD" (version 20260206) (generator "pcbnew") (layer "F.Cu")'
                ' (attr smd)'
                ' (fp_line (start -2 0.6) (end 2 0.6) (stroke (width 0.15) (type solid)) (layer "F.SilkS"))'
                ' (pad "1" smd rect (at 0 0) (size 1 0.8) (layers "F.Cu" "F.Mask" "F.Paste")))\n', encoding="utf-8")
            # rings exactly at JLC's 2-layer recommended 0.25 mm must pass; 0.1 mm must not
            ring = Path(tmp) / "RINGS.kicad_mod"
            ring.write_text(
                '(footprint "RINGS" (version 20260206) (generator "pcbnew") (layer "F.Cu") (attr through_hole)'
                ' (pad "1" thru_hole circle (at 0 0) (size 2.5 2.5) (drill 2) (layers "*.Cu" "*.Mask"))'
                ' (pad "2" thru_hole circle (at 6 0) (size 1.4 1.4) (drill 0.9) (layers "*.Cu" "*.Mask")))\n',
                encoding="utf-8")
            thin = Path(tmp) / "THIN.kicad_mod"
            thin.write_text(
                '(footprint "THIN" (version 20260206) (generator "pcbnew") (layer "F.Cu") (attr through_hole)'
                ' (pad "1" thru_hole circle (at 0 0) (size 1.2 1.2) (drill 1) (layers "*.Cu" "*.Mask")))\n',
                encoding="utf-8")
            # USB-C style: A1 and B12 drawn on top of each other. Fine when the symbol joins them, a short if not.
            stacked = ('(footprint "{}" (version 20260206) (generator "pcbnew") (layer "F.Cu") (attr smd)'
                       ' (pad "A1" smd rect (at 0 0) (size 0.6 1.2) (layers "F.Cu" "F.Mask" "F.Paste"))'
                       ' (pad "B12" smd rect (at 0 0) (size 0.6 1.2) (layers "F.Cu" "F.Mask" "F.Paste")))\n')
            joined, loose = Path(tmp) / "JOINED.kicad_mod", Path(tmp) / "LOOSE.kicad_mod"
            joined.write_text(stacked.format("JOINED"), encoding="utf-8")
            loose.write_text(stacked.format("LOOSE"), encoding="utf-8")
            res = check_footprints(D, D.stackups["JLC-2L-1.6mm"], data.Options(), check.find_kicad_cli(),
                                   [good, bad, ring, thin, joined, loose], "lib",
                                   joined={"JOINED": {"A1": "A1", "B12": "A1"}})
        self.assertIn("silk_over_copper", {t for _, t, _ in res["BAD"].violations})
        self.assertEqual(res["JOINED"].violations, [])
        self.assertIn("shorting_items", {t for _, t, _ in res["LOOSE"].violations})
        self.assertIn("R_0603_1608M", res)
        self.assertNotIn("annular_width", {t for _, t, _ in res["RINGS"].violations})
        self.assertIn("annular_width", {t for _, t, _ in res["THIN"].violations})

    def test_planted_violations_are_caught(self):
        cli_path = check.find_kicad_cli()
        for sid in ("JLC-2L-1.6mm", "JLC04161H-7628"):
            for profile in data.PROFILES:
                with self.subTest(sid=sid, profile=profile):
                    self.assertEqual(check.check(D, D.stackups[sid], data.Options(profile=profile), cli_path), [])


if __name__ == "__main__":
    unittest.main()
