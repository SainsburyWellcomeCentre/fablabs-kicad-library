"""Tests for tools/fabstack (fab stackups, design rules, the template, stackup boards, order files).

    python -m unittest discover -s tools/tests -v

The DRC and jobset tests need kicad-cli and are skipped without it.
"""

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

from fablib import sexpr, setup  # noqa: E402
from fabstack import apply, check, cli, data, fetch_jlcpcb, generate, jobset, order  # noqa: E402

D = data.load()


def strip_comments(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


class TestData(unittest.TestCase):
    def test_stackups_add_up(self):
        """Every stackup is within the fab's tolerance of its nominal thickness, with known materials."""
        for s in D.stackups.values():
            with self.subTest(s.id):
                self.assertEqual(len(s.copper), s.layers)
                self.assertEqual(len(s.dielectrics), s.layers - 1)
                tol = max(0.1 * s.thickness, 0.1) + 0.05
                self.assertLess(abs(s.total() - s.thickness), tol, f"{s.total():.3f} mm")
                for diel in s.dielectrics:
                    for mat, t in diel.plies:
                        D.material(mat, s.layers)          # raises if the laminate doesn't list it
                        self.assertGreater(t, 0)

    def test_every_layer_count_has_stackups(self):
        counts = {s.layers for s in D.stackups.values()}
        self.assertTrue({2, 4, 6, 8, 10, 12}.issubset(counts), counts)
        self.assertGreater(len(D.stackups), 500)

    def test_laminate_by_layer_count(self):
        self.assertEqual(D.material("7628", 4)["laminate"], "NP-155F")
        self.assertEqual(D.material("1080", 10)["laminate"], "S1000-2M")
        self.assertEqual(D.material("7628", 10)["laminate"], "NP-155F")      # S1000-2M falls back for 7628
        self.assertEqual(D.material("core", 2)["epsilon_r"], 4.5)

    def test_rules_follow_capabilities(self):
        o = data.Options()
        self.assertEqual(data.rules_for(D, D.stackups["JLC04161H-7628"], o).board["min_track_width"], 0.09)
        self.assertEqual(data.rules_for(D, D.stackups["JLC-2L-1.6mm-1oz"], o).board["min_track_width"], 0.10)
        self.assertEqual(data.rules_for(D, D.stackups["JLC-2L-1.6mm-2oz"], o).board["min_track_width"], 0.16)
        heavy = next(s for s in D.stackups.values() if s.layers == 4 and s.outer_oz == 2)
        self.assertEqual(data.rules_for(D, heavy, o).board["min_track_width"], 0.15)
        mn = data.rules_for(D, D.stackups["JLC04161H-7628"], data.Options(profile="minimum"))
        self.assertEqual(mn.board["min_through_hole_diameter"], 0.15)
        self.assertFalse(any(r.name.startswith("JLC price") for r in mn.dru))

    def test_thin_board_vias_only_with_enig_or_osp(self):
        thin = D.stackups["JLC-2L-0.8mm-1oz"]
        enig = data.rules_for(D, thin, data.Options(profile="minimum", finish="ENIG")).board
        hasl = data.rules_for(D, thin, data.Options(profile="minimum", finish="HASL")).board
        self.assertEqual((enig["min_through_hole_diameter"], enig["min_via_diameter"]), (0.10, 0.20))
        self.assertEqual((hasl["min_through_hole_diameter"], hasl["min_via_diameter"]), (0.15, 0.25))

    def test_black_mask_needs_wider_dams(self):
        s = D.stackups["JLC-2L-1.6mm-1oz"]
        self.assertEqual(data.rules_for(D, s, data.Options(mask="black")).board["solder_mask_min_width"], 0.13)
        self.assertEqual(data.rules_for(D, s, data.Options()).board["solder_mask_min_width"], 0.10)

    def test_pad_rules(self):
        names = lambda s: {r.name: r for r in data.rules_for(D, D.stackups[s], data.Options()).dru}
        ml, two = names("JLC04161H-7628"), names("JLC-2L-1.6mm-1oz")
        self.assertEqual(ml["JLC: BGA pad to track"].min, 0.09)
        self.assertNotIn("JLC: BGA pad to track", two)
        self.assertNotIn("BGA", two["JLC: pad to track"].condition)   # 2-layer BGA pads get the normal 0.1 mm
        self.assertEqual(ml["JLC: SMD pad size"].severity, "warning")

    def test_unsupported_copper_is_refused(self):
        s = D.stackups["JLC-2L-1.6mm-1oz"]
        odd = data.Stackup("X", 2, 1.6, 3.5, 0, s.copper, s.dielectrics)
        with self.assertRaises(ValueError):
            data.rules_for(D, odd, data.Options())


class TestFetch(unittest.TestCase):
    @staticmethod
    def template(name, layers=4, ply=1.6, default=False, extra=None):
        lam = lambda kind, content: {"iaminationType": kind, "content": json.dumps(content), "sort": 0}
        items = [lam(1, {"LineThickness": "0.035mm", "lineMaterialType": "Copper"}),
                 lam(2, {"preMaterialType": "7628*1", "preThickness": "0.2104mm"}),
                 lam(3, {"coreBoardMaterialType1": "Copper", "coreBoardThickness1": "0.0152mm",
                         "coreBoardMaterialType2": "Core", "coreBoardThickness2": "1.065mm",
                         "coreBoardMaterialType3": "Copper", "coreBoardThickness3": "0.0152mm"}),
                 lam(2, {"preMaterialType": "7628*1", "preThickness": "0.2104mm"}),
                 lam(1, {"LineThickness": "0.035mm", "lineMaterialType": "Copper"})]
        if extra:
            items[3:3] = extra
        for i, it in enumerate(items):
            it["sort"] = i
        return {"templateName": name, "stencilLayer": layers, "stencilPly": ply, "defaultFlag": default,
                "enableFlag": True, "iaminationList": items}

    def test_parse(self):
        f = fetch_jlcpcb.parse_template(self.template("JLC04161H-7628"), 1, 0.5)
        self.assertEqual(f.copper, [0.035, 0.0152, 0.0152, 0.035])
        self.assertEqual([t for t, _ in f.dielectrics], ["prepreg", "core", "prepreg"])

    def test_bare_core_between_prepregs(self):
        """Layer type 9: a core without copper, pressed between two prepregs (JLC06161H-2116A and others)."""
        bare = {"iaminationType": 9, "content": json.dumps({"lightPlateThickness": "0.1mm",
                                                             "lightPlateMaterialType": "Core"})}
        pre = {"iaminationType": 2, "content": json.dumps({"preMaterialType": "1080*1", "preThickness": "0.0764mm"})}
        t = self.template("X", extra=[bare, pre])
        f = fetch_jlcpcb.parse_template(t, 1, 0.5)
        self.assertEqual(f.dielectrics[2][1], [("core", 0.1), ("1080", 0.0764), ("7628", 0.2104)])

    def test_bad_data_is_skipped_not_guessed(self):
        t = self.template("BAD")
        t["iaminationList"][1]["content"] = json.dumps({"preMaterialType": "7628*1", "preThickness": ""})
        with self.assertRaises(fetch_jlcpcb.BadTemplate):
            fetch_jlcpcb.parse_template(t, 1, 0.5)
        with self.assertRaises(fetch_jlcpcb.BadTemplate):
            fetch_jlcpcb.parse_template(self.template("THICK", ply=1.0), 1, 0.5)   # adds up to 1.6 mm

    def test_default_is_merged_into_its_twin_or_named_noreq(self):
        same = [self.template("JLC04161H-7628", default=True), self.template("JLC04161H-7628")]
        other = self.template("JLC04161H-7628", default=True)
        other["iaminationList"][1]["content"] = json.dumps({"preMaterialType": "7628*1", "preThickness": "0.2028mm"})
        answers = {(4, 1.6, 1, 0.5): same, (4, 1.6, 1, 1): [other, self.template("JLC04161H-7628")]}
        res = fetch_jlcpcb.fetch_all([4], fetch=lambda n, th, o, i: answers.get((n, th, o, i)), delay=0,
                                     log=lambda *a: None)
        ids = {f.id: f for f in res.stackups}
        self.assertTrue(ids["JLC04161H-7628"].default)
        self.assertIn("JLC04161H-NOREQ", ids)
        text = fetch_jlcpcb.to_toml(res)
        self.assertIn('id = "JLC04161H-NOREQ"', text)
        import tomllib
        self.assertEqual(len(tomllib.loads(text)["stackup"]), len(res.stackups))


class TestGenerate(unittest.TestCase):
    def test_stackup_boards_parse_and_match_the_stackup(self):
        for sid in ("JLC-2L-1.6mm-1oz", "JLC04161H-7628A", "JLC06161H-2116A", "JLC08161H-2116"):
            s = D.stackups[sid]
            with self.subTest(sid), tempfile.TemporaryDirectory() as tmp:
                pcb = generate.write_board(D, s, data.Options(), Path(tmp))
                self.assertEqual(pcb.relative_to(tmp).as_posix(), f"{s.layers}-layer/{sid}.kicad_pcb")
                self.assertEqual(sorted(p.name for p in pcb.parent.iterdir()),
                                 [f"{sid}.kicad_dru", f"{sid}.kicad_pcb", f"{sid}.kicad_pro"])   # what Import Settings reads
                root = sexpr.load(pcb).root
                self.assertEqual(apply.copper_layer_count(root), s.layers)
                stack = root.first("setup").first("stackup")
                diel = [n for n in stack.lists("layer") if n.value(0, "").startswith("dielectric")]
                self.assertEqual(len(diel), len(s.dielectrics))
                cu = [n for n in stack.lists("layer") if n.get("type") == "copper"]
                self.assertEqual([float(n.get("thickness")) for n in cu], s.copper)
                self.assertEqual(order.identify_stackup(D, order.read_board(pcb))[0].id, sid)
                sexpr.parse(strip_comments(pcb.with_suffix(".kicad_dru").read_text(encoding="utf-8")))
                pro = json.loads(pcb.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
                self.assertEqual(pro["board"]["design_settings"]["rules"]["min_track_width"],
                                 data.rules_for(D, s, data.Options()).board["min_track_width"])

    def test_board_names_carry_the_options(self):
        s = D.stackups["JLC04161H-1080"]
        self.assertEqual(generate.board_name(s, data.Options()), "JLC04161H-1080")
        self.assertEqual(generate.board_name(s, data.Options(profile="minimum", mask="black")),
                         "JLC04161H-1080-minimum-black")
        self.assertEqual(cli._options_of("JLC04161H-1080-minimum-black"), ("JLC04161H-1080", ["minimum", "black"]))
        self.assertEqual(cli._options_of("JLC06161H-NOREQ"), ("JLC06161H-NOREQ", []))

    def test_template(self):
        s = generate.template_stackup(D)
        self.assertEqual(s.id, "JLC04161H-7628")
        with tempfile.TemporaryDirectory() as tmp:
            folder = generate.write_template(D, s, data.Options(), Path(tmp))
            self.assertEqual(folder.name, "jlcpcb")
            self.assertEqual(sorted(p.name for p in folder.iterdir()),
                             ["board.kicad_dru", "board.kicad_pcb", "board.kicad_pro", "board.kicad_sch",
                              "jlcpcb-order.kicad_jobset", "meta", "swc.kicad_wks"])
            pro = json.loads((folder / "board.kicad_pro").read_text(encoding="utf-8"))
            self.assertEqual(pro["text_variables"], {"FAB": "JLCPCB"})     # the stackup is read from the board
            for editor in ("pcbnew", "schematic"):                         # the logo's drawing sheet
                self.assertEqual(pro[editor]["page_layout_descr_file"], "swc.kicad_wks")
            self.assertIn("(bitmap", (folder / "swc.kicad_wks").read_text(encoding="utf-8"))
            self.assertEqual((folder / "meta" / "icon.png").read_bytes(), generate.ICON_PNG.read_bytes())
            self.assertNotIn(s.id, (folder / "board.kicad_pcb").read_text(encoding="utf-8"))   # title block too
            info = (folder / "meta" / "info.html").read_text(encoding="utf-8")
            self.assertIn("<title>JLCPCB board</title>", info)
            self.assertIn("fabs/jlcpcb/stackups/", info)

    def test_shipped_template_and_boards_are_current(self):
        """templates/ and fabs/jlcpcb/stackups/ must be regenerated after editing fabs/jlcpcb/*.toml."""
        o = data.Options()
        hint = " - run: python tools/fabstack boards --all; python tools/fabstack template"
        want = {generate.board_path(D, s, o): s for s in cli.board_stackups(D)}
        have = set(generate.boards_dir(D).glob("*-layer/*.kicad_pcb"))
        self.assertEqual(sorted(str(p) for p in set(want) - have), [], "missing" + hint)
        self.assertEqual(sorted(str(p) for p in have - set(want)), [], "stale" + hint)
        for pcb, s in want.items():
            with self.subTest(s.id):
                rules = data.rules_for(D, s, o)
                self.assertEqual(pcb.with_suffix(".kicad_dru").read_text(encoding="utf-8").replace("\r\n", "\n"),
                                 generate.dru_text(D, s, o, rules), "out of date" + hint)
                pro = json.loads(pcb.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
                self.assertEqual(pro["net_settings"]["classes"], generate.netclasses_for(rules),
                                 "netclasses out of date" + hint)
                self.assertEqual(pro["schematic"]["bus_aliases"], generate.BUS_ALIASES,
                                 "bus_aliases out of date" + hint)
                self.assertEqual(order.read_board(pcb).stack, order.stackup_key(s), "out of date" + hint)
        self.assertEqual(sorted(p.name for p in cli.TEMPLATES_DIR.iterdir()), ["jlcpcb"], "stale" + hint)
        folder = cli.TEMPLATES_DIR / "jlcpcb"
        s = generate.template_stackup(D)
        rules = data.rules_for(D, s, o)
        for name, text in (("board.kicad_dru", generate.dru_text(D, s, o, rules)),
                           ("jlcpcb-order.kicad_jobset", jobset.jobset_text(D)),
                           ("meta/info.html", generate.info_html(D, s, o, rules)),
                           ("swc.kicad_wks", generate.drawing_sheet_text())):
            self.assertEqual((folder / name).read_text(encoding="utf-8").replace("\r\n", "\n"), text,
                             f"{name} out of date" + hint)
        self.assertEqual(order.read_board(folder / "board.kicad_pcb").stack, order.stackup_key(s), "out of date" + hint)
        self.assertEqual((folder / "meta" / "icon.png").read_bytes(), generate.ICON_PNG.read_bytes(), "out of date" + hint)


class TestJobset(unittest.TestCase):
    def test_jobset(self):
        js = jobset.jobset(D)
        types = [j["type"] for j in js["jobs"]]
        self.assertEqual(types, ["pcb_drc", "pcb_export_gerbers", "pcb_export_drill", "special_execute"])
        drc = js["jobs"][0]["settings"]
        self.assertEqual(drc["severity"], 0x30)                 # KiCad 10: warning 0x10 | error 0x20
        gerbers = js["jobs"][1]["settings"]
        copper = [n for n in gerbers["layers"] if n.endswith(".Cu")]
        self.assertEqual(len(copper), 32)                       # any board: KiCad plots only the layers it has
        self.assertEqual((copper[0], copper[1], copper[-1]), ("F.Cu", "In1.Cu", "B.Cu"))
        self.assertIn("Edge.Cuts", gerbers["layers"])
        self.assertTrue(gerbers["use_protel_file_extension"])
        cmd = js["jobs"][3]["settings"]["command"]
        self.assertIn('"${FABLABS_KICAD_LIBRARY}/tools/fabstack"', cmd)
        self.assertEqual(js["outputs"][0]["settings"]["output_path"], "jlcpcb-order")
        self.assertEqual(jobset.jobset_text(D), jobset.jobset_text(D))   # stable ids


class TestJoinedPads(unittest.TestCase):
    def test_stacked_symbol_pins_share_a_net(self):
        """USB-C: the symbol stacks GND (A1/A12/B1/B12) and VBUS (A4/A9/B4/B9); the data pins stay apart."""
        from fablib.rules import Library
        from fabstack.footprints import joined_pads

        usb = joined_pads(Library(TOOLS.parent))["TYPE-C_16PIN_2MD_073"]
        self.assertEqual(len({usb[p] for p in ("A1", "A12", "B1", "B12")}), 1)
        self.assertEqual(len({usb[p] for p in ("A4", "A9", "B4", "B9")}), 1)
        self.assertNotEqual(usb["A1"], usb["A4"])
        self.assertNotIn("A5", usb)


class TestApply(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        folder = generate.write_template(D, D.stackups["JLC-2L-1.0mm-1oz"], data.Options(), tmp, name="proj")
        (folder / "proj.kicad_pro").unlink()
        (folder / "jlcpcb-order.kicad_jobset").unlink()
        (folder / "proj.kicad_dru").write_text('(version 1)\n# mine\n(rule "keep me"\n\t(constraint track_width (min 0.11mm)))\n'
                                               '(rule "JLC: stale"\n\t(constraint track_width (min 9mm)))\n', encoding="utf-8")
        self.pro = folder / "proj.kicad_pro"

    def tearDown(self):
        self._tmp.cleanup()

    def test_apply_replaces_stackup_and_keeps_user_rules(self):
        apply.apply(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options(), self.pro, write=True)
        root = sexpr.load(self.pro.with_suffix(".kicad_pcb")).root
        core = next(n for n in root.first("setup").first("stackup").lists("layer") if n.get("type") == "core")
        self.assertEqual(core.get("thickness"), "1.53")
        dru = self.pro.with_suffix(".kicad_dru").read_text(encoding="utf-8")
        self.assertIn('"keep me"', dru)
        self.assertNotIn('"JLC: stale"', dru)
        pro = json.loads(self.pro.read_text(encoding="utf-8"))
        self.assertEqual(pro["board"]["design_settings"]["rules"]["min_track_width"], 0.10)
        self.assertEqual(pro["text_variables"], {"FAB": "JLCPCB"})
        self.assertTrue((self.pro.parent / "jlcpcb-order.kicad_jobset").exists())
        self.assertTrue(list((self.pro.parent / "proj-backups").glob("fabstack-*/proj.kicad_pcb")))
        # applying twice changes nothing more
        before = self.pro.with_suffix(".kicad_pcb").read_text(encoding="utf-8")
        apply.apply(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options(), self.pro, write=True)
        self.assertEqual(self.pro.with_suffix(".kicad_pcb").read_text(encoding="utf-8"), before)

    def test_existing_nets_are_not_reassigned(self):
        pro = generate.project_dict(D, D.stackups["JLC-2L-1.0mm-1oz"], data.Options(), "proj",
                                    data.rules_for(D, D.stackups["JLC-2L-1.0mm-1oz"], data.Options()))
        pro["net_settings"]["classes"] = [c for c in pro["net_settings"]["classes"] if c["name"] == "Default"]
        pro["net_settings"]["netclass_patterns"] = []
        self.pro.write_text(json.dumps(pro), encoding="utf-8")
        apply.apply(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options(), self.pro, write=True)
        after = json.loads(self.pro.read_text(encoding="utf-8"))["net_settings"]
        self.assertIn("Power", {c["name"] for c in after["classes"]})
        self.assertEqual(after["netclass_patterns"], [])

    def test_apply_turns_on_silk_clipping(self):
        apply.apply(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options(), self.pro, write=True)
        plot = sexpr.load(self.pro.with_suffix(".kicad_pcb")).root.first("setup").first("pcbplotparams")
        self.assertEqual(plot.get("subtractmaskfromsilk"), "yes")

    def test_layer_count_mismatch_is_refused(self):
        with self.assertRaisesRegex(apply.ApplyError, "fabs/jlcpcb/stackups/4-layer/JLC04161H-7628.kicad_pcb"):
            apply.apply(D, D.stackups["JLC04161H-7628"], data.Options(), self.pro, write=True)

    def test_stale_stackup_variable_is_dropped(self):
        pro = generate.project_dict(D, D.stackups["JLC-2L-1.0mm-1oz"], data.Options(), "proj",
                                    data.rules_for(D, D.stackups["JLC-2L-1.0mm-1oz"], data.Options()))
        pro["text_variables"]["FAB_STACKUP"] = "JLC-2L-1.0mm-1oz"
        self.pro.write_text(json.dumps(pro), encoding="utf-8")
        apply.apply(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options(), self.pro, write=True)
        self.assertNotIn("FAB_STACKUP", json.loads(self.pro.read_text(encoding="utf-8"))["text_variables"])

    def test_dry_run_writes_nothing(self):
        files = {p: p.read_bytes() for p in self.pro.parent.rglob("*") if p.is_file()}
        apply.apply(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options(), self.pro, write=False)
        self.assertEqual(files, {p: p.read_bytes() for p in self.pro.parent.rglob("*") if p.is_file()})


def _footprint(lib_id: str, ref: str, x: float, y: float, rot: float = 0, bottom: bool = False, attrs: str = "smd",
               fields: dict | None = None, pads: str = "") -> str:
    props = "".join(f' (property "{k}" "{v}" (at 0 0 0) (layer "F.Fab") (uuid "{uuid.uuid4()}"))'
                    for k, v in {"Reference": ref, "Value": "V", **(fields or {})}.items())
    return (f'(footprint "{lib_id}" (layer "{"B.Cu" if bottom else "F.Cu"}") (uuid "{uuid.uuid4()}") '
            f'(at {x} {y} {rot}){props} (attr {attrs}){pads})')


class TestOrder(unittest.TestCase):
    """The order step on a hand-made board (no KiCad needed)."""

    def make(self, stackup="JLC-2L-1.6mm-1oz", items=(), size=(40, 30), finish=None, drc=None,
             gerbers: bool | int = True):
        """gerbers: True = a Gerber for every copper layer, a number = for that many, False = none."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        o = data.Options(finish=finish) if finish else data.Options()
        folder = generate.write_template(D, D.stackups[stackup], o, tmp, name="board")
        pcb = folder / "board.kicad_pcb"
        outline = (f'(gr_rect (start 0 0) (end {size[0]} {size[1]}) (stroke (width 0.05) (type default)) '
                   f'(fill no) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))')
        pcb.write_text(pcb.read_text(encoding="utf-8").rstrip().rstrip(")") + "\n" + "\n".join([outline, *items]) + "\n)\n",
                       encoding="utf-8")
        self.work = folder / "work"
        (self.work / "gerbers").mkdir(parents=True)
        if gerbers:
            copper = D.stackups[stackup].layers if gerbers is True else gerbers
            names = ["board-F_Cu.gtl", "board-B_Cu.gbl", "board-PTH.drl"]
            names += [f"board-In{i}_Cu.g{i}" for i in range(1, copper - 1)]
            for name in names:
                (self.work / "gerbers" / name).write_text("x", encoding="utf-8")
        (self.work / "drc.json").write_text(json.dumps(drc or {"violations": []}), encoding="utf-8")
        return folder

    def run_order(self, folder):
        env = {k: v for k, v in os.environ.items() if k != order.WORK_VAR}
        with mock.patch.dict(os.environ, env, clear=True):
            return order.make_order(D, folder, self.work)

    def rows(self, name):
        with open(self.work / name, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def test_bom_cpl_and_zip(self):
        lib = "!fablabs-kicad-library"
        num = D.cfg["parts"]["number_field"]
        folder = self.make(items=[
            _footprint(f"{lib}:R_0603_1608M", "R1", 10, 10, fields={num: "C25804"}),
            _footprint(f"{lib}:R_0603_1608M", "R10", 12, 10, fields={num: "C25804"}),
            _footprint(f"{lib}:R_0603_1608M", "R2", 14, 10, fields={num: "C25804"}),
            _footprint(f"{lib}:SOT-23", "Q1", 20, 10, rot=90, fields={num: "C20526"}),
            _footprint(f"{lib}:SOT-23", "Q2", 20, 20, rot=90, bottom=True, fields={num: "C20526"}),
            _footprint("easyeda2kicad:SOT-23-3_L2.9", "Q3", 25, 20, rot=90, fields={num: "C20526"}),
            _footprint(f"{lib}:SOT-23", "Q4", 30, 20, rot=0, fields={num: "C20526", "JLCPCB Rotation Offset": "45"}),
            _footprint(f"{lib}:R_0603_1608M", "R3", 16, 10, attrs="smd dnp", fields={num: "C25804"}),
            _footprint(f"{lib}:R_0603_1608M", "R4", 18, 10, attrs="smd exclude_from_pos_files", fields={num: "C25804"}),
            _footprint(f"{lib}:R_0603_1608M", "R5", 18, 15),
        ])
        report = self.run_order(folder)
        self.assertEqual(report.errors, [])
        bom = {r["Designator"]: r for r in self.rows("board-bom.csv")}
        self.assertIn("R1,R2,R4,R10", bom)                      # natural order; DNP R3 left out
        self.assertEqual(bom["R1,R2,R4,R10"]["JLCPCB Part #"], "C25804")
        cpl = {r["Designator"]: r for r in self.rows("board-cpl.csv")}
        self.assertNotIn("R4", cpl)                               # excluded from position files
        self.assertNotIn("R3", cpl)
        self.assertEqual((cpl["Q1"]["Mid X"], cpl["Q1"]["Mid Y"], cpl["Q1"]["Layer"]), ("20", "-10", "Top"))
        self.assertEqual(cpl["Q1"]["Rotation"], "0")              # 90 + (-90)
        self.assertEqual(cpl["Q2"]["Layer"], "Bottom")
        self.assertEqual(cpl["Q2"]["Rotation"], "180")            # (180 - 90) - (-90)
        self.assertEqual(cpl["Q3"]["Rotation"], "90")             # converted from JLC's library: no correction
        self.assertEqual(cpl["Q4"]["Rotation"], "45")             # the part's own field wins
        self.assertTrue(any("R5" in w for w in report.warnings))  # no part number
        self.assertTrue(any("Q1 -90" in c for c in report.check))  # unverified correction listed
        self.assertTrue((self.work / "board-gerbers.zip").exists())
        self.assertFalse((self.work / "gerbers").exists())
        self.assertTrue((self.work / "order-check.txt").exists())

    def test_drc_errors_stop_the_order(self):
        drc = {"violations": [{"type": "clearance", "severity": "error", "items": []},
                              {"type": "clearance", "severity": "error", "excluded": True, "items": []},
                              {"type": "silk_overlap", "severity": "warning", "items": []}]}
        folder = self.make(drc=drc)
        report = self.run_order(folder)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("1 errors", report.errors[0])
        self.assertTrue(any("1 warnings" in w for w in report.warnings))
        self.assertFalse((self.work / "gerbers").exists())         # nothing that could be uploaded by mistake
        self.assertFalse((self.work / "board-gerbers.zip").exists())
        self.assertIn("ERRORS", (self.work / "order-check.txt").read_text(encoding="utf-8"))

    def test_board_checks(self):
        cases = [
            (dict(size=(2, 2)), "smallest"),
            (dict(size=(700, 100)), "largest"),
            (dict(stackup="JLC06161H-3313", finish="HASL"), "HASL is not available on 6-layer"),
            (dict(gerbers=False), "no Gerber files"),
            (dict(items=[_footprint("lib:CAST", "J1", 3, 3, attrs="through_hole",
                                    pads=' (pad "1" thru_hole circle (at 0 0) (size 1 1) (drill 0.5) '
                                         '(layers "*.Cu" "*.Mask") (property pad_prop_castellated))')],
                  size=(8, 8)), "castellated holes need a board"),
        ]
        for kwargs, expect in cases:
            with self.subTest(expect):
                report = self.run_order(self.make(**kwargs))
                self.assertTrue(any(expect in e for e in report.errors), report.errors)

    def test_order_form(self):
        report = self.run_order(self.make(stackup="JLC04161H-7628"))
        self.assertEqual(report.errors, [])
        form = dict(report.form)
        self.assertEqual(form["Layers"], "4")
        self.assertEqual(form["Layer stackup"], "JLC04161H-7628 (also the default)")
        self.assertEqual(form["Dimensions"], "40.0 x 30.0 mm")

    def test_stackup_is_read_from_the_board(self):
        """Import Settings changes the board's stackup but not the project's text variables."""
        folder = self.make(stackup="JLC06161H-3313")
        form = dict(self.run_order(folder).form)
        self.assertEqual(form["Layer stackup"], "JLC06161H-3313 (or JLC06161H-3313A: the same layers)")
        self.assertEqual(form["Copper weight"], "1 oz outer, 0.5 oz inner")
        two = dict(self.run_order(self.make(stackup="JLC-2L-1.6mm-2oz")).form)
        self.assertEqual((two["PCB thickness"], two["Copper weight"]), ("1.6 mm", "2 oz outer"))

    def test_unknown_stackup_is_a_warning(self):
        folder = self.make(stackup="JLC04161H-7628")
        pcb = folder / "board.kicad_pcb"
        pcb.write_text(pcb.read_text(encoding="utf-8").replace("(thickness 0.2104)", "(thickness 0.2)", 1),
                       encoding="utf-8")
        report = self.run_order(folder)
        self.assertNotIn("Layer stackup", dict(report.form))
        self.assertTrue(any("not one of JLCPCB's" in w for w in report.warnings), report.warnings)

    def test_missing_inner_layer_gerbers_stop_the_order(self):
        report = self.run_order(self.make(stackup="JLC06161H-3313", gerbers=4))
        self.assertTrue(any("Gerbers for 4 copper layers, but the board has 6" in e for e in report.errors),
                        report.errors)

    def test_cli_exit_code(self):
        folder = self.make(drc={"violations": [{"type": "clearance", "severity": "error", "items": []}]})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(order.WORK_VAR, None)
            with mock.patch("sys.stdout"):
                rc = cli.main(["order", "--project", str(folder), "--out", str(self.work)])
        self.assertEqual(rc, order.VIOLATIONS_EXIT)


@unittest.skipUnless(check.find_kicad_cli(), "kicad-cli not installed")
class TestKiCadDrc(unittest.TestCase):
    def test_footprint_check_finds_silk_on_pads(self):
        from fabstack.footprints import check_footprints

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
            res = check_footprints(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options(), check.find_kicad_cli(),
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
        for sid in ("JLC-2L-1.6mm-1oz", "JLC-2L-1.6mm-2oz", "JLC04161H-7628"):
            for profile in data.PROFILES:
                with self.subTest(sid=sid, profile=profile):
                    self.assertEqual(check.check(D, D.stackups[sid], data.Options(profile=profile), cli_path), [])


def _kicad_cli_version() -> tuple[int, ...]:
    cli_path = check.find_kicad_cli()
    if not cli_path:
        return ()
    out = subprocess.run([cli_path, "version"], capture_output=True, text=True).stdout
    return setup.version_tuple(out.strip())


@unittest.skipUnless(_kicad_cli_version() >= setup.KICAD_MIN_FOR_JOBSETS,
                     "needs kicad-cli 10.0.5 or later (earlier versions mangle the jobset's quoted command)")
@unittest.skipUnless(sys.platform == "win32" or shutil.which("python"), "the jobset runs `python`")
class TestOrderJobset(unittest.TestCase):
    """The template's jobset, run by KiCad itself: DRC, Gerbers, drill, then `fabstack order`."""

    def run_jobset(self, stackup: str) -> tuple[Path, str]:
        """A project from the template whose board then takes `stackup`'s board and rules, as Board Setup ->
        Import Settings does (it leaves the project's jobset and text variables alone)."""
        num = D.cfg["parts"]["number_field"]
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = generate.write_template(D, generate.template_stackup(D), data.Options(), tmp)
        imported = generate.write_board(D, D.stackups[stackup], data.Options(), tmp / "boards")
        shutil.copy(imported, folder / "board.kicad_pcb")
        shutil.copy(imported.with_suffix(".kicad_dru"), folder / "board.kicad_dru")
        pcb = folder / "board.kicad_pcb"
        items = [f'(gr_rect (start 0 0) (end 30 20) (stroke (width 0.05) (type default)) (fill no) '
                 f'(layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))',
                 _footprint("!fablabs-kicad-library:R_0603_1608M", "R1", 10, 10, fields={num: "C25804"},
                            pads=' (pad "1" smd roundrect (at -0.8 0) (size 0.9 0.95) (layers "F.Cu" "F.Mask" "F.Paste") '
                                 '(roundrect_rratio 0.25))'
                                 ' (pad "2" smd roundrect (at 0.8 0) (size 0.9 0.95) (layers "F.Cu" "F.Mask" "F.Paste") '
                                 '(roundrect_rratio 0.25))')]
        pcb.write_text(pcb.read_text(encoding="utf-8").rstrip().rstrip(")") + "\n" + "\n".join(items) + "\n)\n",
                       encoding="utf-8")
        env = {**os.environ, "FABLABS_KICAD_LIBRARY": str(TOOLS.parent)}
        env.pop(order.WORK_VAR, None)
        p = subprocess.run([check.find_kicad_cli(), "jobset", "run", "-f", str(folder / "jlcpcb-order.kicad_jobset"),
                            str(folder / "board.kicad_pro")], cwd=folder, env=env, capture_output=True, text=True)
        log = (p.stdout + p.stderr)[-3000:]
        self.assertEqual(p.returncode, 0, log)
        out = folder / "jlcpcb-order"
        for name in ("board-gerbers.zip", "board-bom.csv", "board-cpl.csv", "order-check.txt", "drc.json"):
            self.assertTrue((out / name).exists(), f"{name} missing\n{log}")
        self.assertIn("C25804", (out / "board-bom.csv").read_text(encoding="utf-8"))
        return out, log

    def copper_gerbers(self, out: Path) -> list[str]:
        import zipfile
        with zipfile.ZipFile(out / "board-gerbers.zip") as z:
            return sorted(n for n in z.namelist() if Path(n).stem.endswith("_Cu"))

    def test_template_board(self):
        out, _ = self.run_jobset(generate.template_stackup(D).id)
        self.assertEqual(len(self.copper_gerbers(out)), 4)
        self.assertIn("JLC04161H-7628", (out / "order-check.txt").read_text(encoding="utf-8"))

    def test_after_importing_another_layer_count(self):
        for sid, layers in (("JLC06161H-1080", 6), ("JLC-2L-1.6mm-1oz", 2)):
            with self.subTest(sid):
                out, log = self.run_jobset(sid)
                self.assertEqual(len(self.copper_gerbers(out)), layers, log)
                check_txt = (out / "order-check.txt").read_text(encoding="utf-8")
                self.assertRegex(check_txt, rf"Layers +{layers}\n")
                if layers > 2:
                    self.assertIn(sid, check_txt)


if __name__ == "__main__":
    unittest.main()
