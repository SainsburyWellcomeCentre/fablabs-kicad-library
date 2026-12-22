"""Tests for tools/fabstack/impedance.py, including parity against JLCPCB's live Si9000 calculator.

    python -m unittest tools/tests/test_impedance.py -v

Golden reference widths were collected directly from JLCPCB's impedance calculator
backend (Polar Si9000) on 2026-12-22 for the stackup parameters in fabs/jlcpcb/stackups.toml.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

from fabstack import apply, data, generate, impedance  # noqa: E402

D = data.load()
MIL = 0.0254

# (label, stackup_id, kind, target_ohms, jlc_w1_mm, gap_or_clearance_mm)
GOLDEN_OUTER = [
    ("7628 SE 50",      "JLC04161H-7628",   "SE",   50.0,  0.3499, None),
    ("7628 SE 75",      "JLC04161H-7628",   "SE",   75.0,  0.1355, None),
    ("7628 CPWG 50",    "JLC04161H-7628",   "CPWG", 50.0,  0.2946, 0.20),
    ("7628 Diff 85",    "JLC04161H-7628",   "DIFF", 85.0,  0.2787, 0.15),
    ("7628 Diff 90",    "JLC04161H-7628",   "DIFF", 90.0,  0.2404, 0.15),
    ("7628 Diff 100",   "JLC04161H-7628",   "DIFF", 100.0, 0.1780, 0.15),
    ("7628 Diff 120",   "JLC04161H-7628",   "DIFF", 120.0, 0.1281, 0.20),
    ("2116 SE 50",      "JLC04161H-2116",   "SE",   50.0,  0.1868, None),
    ("2116 CPWG 50",    "JLC04161H-2116",   "CPWG", 50.0,  0.1740, 0.20),
    ("2116 Diff 90",    "JLC04161H-2116",   "DIFF", 90.0,  0.1606, 0.15),
    ("2116 Diff 100",   "JLC04161H-2116",   "DIFF", 100.0, 0.1225, 0.15),
    ("3313 SE 50",      "JLC04161H-3313",   "SE",   50.0,  0.1568, None),
    ("3313 CPWG 50",    "JLC04161H-3313",   "CPWG", 50.0,  0.1485, 0.20),
    ("3313 Diff 90",    "JLC04161H-3313",   "DIFF", 90.0,  0.1414, 0.15),
    ("3313 Diff 100",   "JLC04161H-3313",   "DIFF", 100.0, 0.1083, 0.15),
    ("1080 SE 50",      "JLC04161H-1080",   "SE",   50.0,  0.1187, None),
    ("1080 CPWG 50",    "JLC04161H-1080",   "CPWG", 50.0,  0.1148, 0.20),
    ("1080 Diff 90",    "JLC04161H-1080",   "DIFF", 90.0,  0.1148, 0.15),
    ("1080 Diff 100",   "JLC04161H-1080",   "DIFF", 100.0, 0.0882, 0.15),
    ("2oz 7628 SE 50",  "JLC04162H-7628",   "SE",   50.0,  0.3316, None),
    ("2oz 7628 Diff 90","JLC04162H-7628",   "DIFF", 90.0,  0.2463, 0.20),
    ("2oz 7628 Diff 100","JLC04162H-7628",  "DIFF", 100.0, 0.1824, 0.20),
    ("2L 1.6 SE 50",    "JLC-2L-1.6mm-1oz", "SE",   50.0,  2.7976, None),
    ("2L 1.6 CPWG 50",  "JLC-2L-1.6mm-1oz", "CPWG", 50.0,  0.8826, 0.20),
    ("2L 1.6 Diff 90",  "JLC-2L-1.6mm-1oz", "DIFF", 90.0,  0.4785, 0.15),
    ("2L 1.6 Diff 100", "JLC-2L-1.6mm-1oz", "DIFF", 100.0, 0.3008, 0.15),
    ("2L 1.6 Diff 120", "JLC-2L-1.6mm-1oz", "DIFF", 120.0, 0.1310, 0.15),
    ("7628 DCPWG 85",   "JLC04161H-7628",   "DIFF_CPWG", 85.0,  0.2603, 0.15),
    ("7628 DCPWG 90",   "JLC04161H-7628",   "DIFF_CPWG", 90.0,  0.2232, 0.15),
    ("7628 DCPWG 100",  "JLC04161H-7628",   "DIFF_CPWG", 100.0, 0.1635, 0.15),
    ("7628 DCPWG 120",  "JLC04161H-7628",   "DIFF_CPWG", 120.0, 0.1155, 0.20),
    ("2116 DCPWG 90",   "JLC04161H-2116",   "DIFF_CPWG", 90.0,  0.1567, 0.15),
    ("2116 DCPWG 100",  "JLC04161H-2116",   "DIFF_CPWG", 100.0, 0.1191, 0.15),
    ("3313 DCPWG 90",   "JLC04161H-3313",   "DIFF_CPWG", 90.0,  0.1390, 0.15),
    ("3313 DCPWG 100",  "JLC04161H-3313",   "DIFF_CPWG", 100.0, 0.1062, 0.15),
    ("1080 DCPWG 90",   "JLC04161H-1080",   "DIFF_CPWG", 90.0,  0.1137, 0.15),
    ("2oz 7628 DCPWG 90",  "JLC04162H-7628", "DIFF_CPWG", 90.0, 0.2227, 0.20),
    ("2oz 7628 DCPWG 100", "JLC04162H-7628", "DIFF_CPWG", 100.0, 0.1619, 0.20),
    ("2L 1.6 DCPWG 85",  "JLC-2L-1.6mm-1oz", "DIFF_CPWG", 85.0,  0.3842, 0.15),
    ("2L 1.6 DCPWG 90",  "JLC-2L-1.6mm-1oz", "DIFF_CPWG", 90.0,  0.3082, 0.15),
    ("2L 1.6 DCPWG 100", "JLC-2L-1.6mm-1oz", "DIFF_CPWG", 100.0, 0.2038, 0.15),
    ("2L 1.6 DCPWG 120", "JLC-2L-1.6mm-1oz", "DIFF_CPWG", 120.0, 0.0954, 0.15),
]


class TestJlcpcbParity(unittest.TestCase):
    def test_outer_layer_parity(self):
        for label, sid, kind, target, w_jlc, gap in GOLDEN_OUTER:
            with self.subTest(label):
                g = impedance.outer_geometry(D, D.stackups[sid])
                if kind == "SE":
                    fn = lambda w: impedance.coated_microstrip_z0(
                        g.h1, g.er1, w, w - g.etch_delta, g.t1, g.c1, g.c2, g.c_er)
                elif kind == "CPWG":
                    fn = lambda w: impedance.cpwg_coated_z0(
                        g.h1, g.er1, w, w - g.etch_delta, gap, g.t1, g.c1, g.c2, g.c_er, g1=20.0 * MIL)
                elif kind == "DIFF_CPWG":
                    fn = lambda w: impedance.diff_cpwg_coated_zdiff(
                        g.h1, g.er1, w, w - g.etch_delta, gap, 0.20, g.t1, g.c1, g.c2, g.c3, g.c_er,
                        g1=4.0 * g.h1)
                else:
                    fn = lambda w: impedance.diff_coated_microstrip_zdiff(
                        g.h1, g.er1, w, w - g.etch_delta, gap, g.t1, g.c1, g.c2, g.c3, g.c_er)
                z = fn(w_jlc)
                pct = abs(z - target) / target * 100.0
                self.assertLess(pct, 1.0, f"{label}: Z={z:.2f} vs {target} ({pct:.2f}%)")
                w_bem = impedance.solve_width(fn, target, max(g.etch_delta + 0.01, 0.02), max(8.0 * g.h1, 5.0))
                self.assertIsNotNone(w_bem)
                self.assertLess(abs(w_bem - w_jlc), 0.02, f"{label}: W={w_bem:.4f} vs JLC {w_jlc:.4f} mm")

    def test_offset_stripline_parity(self):
        # JLC golden: H1=0.1328 (Er=4.1), H2=0.55 (Er=4.6), T1=0.6 mil, dW=0.5 mil
        h1, er1, h2, er2 = 0.1328, 4.1, 0.55, 4.6
        t1, dw = 0.6 * MIL, 0.5 * MIL
        for label, target, w_jlc, gap in (
            ("SL SE 50",    50.0,  0.1686, None),
            ("SL Diff 90",  90.0,  0.1426, 0.15),
            ("SL Diff 100", 100.0, 0.1082, 0.15),
        ):
            with self.subTest(label):
                if gap is None:
                    z = impedance.offset_stripline_z0(h1, er1, h2, er2, w_jlc, w_jlc - dw, t1)
                else:
                    z = impedance.diff_offset_stripline_zdiff(h1, er1, h2, er2, w_jlc, w_jlc - dw, gap, t1)
                pct = abs(z - target) / target * 100.0
                self.assertLess(pct, 0.5, f"{label}: Z={z:.2f} vs {target} ({pct:.2f}%)")

    def test_stripline_geometry_from_stackup(self):
        g = impedance.stripline_geometry(D, D.stackups["JLC06161H-3313"], layer=3, up_ref=2, down_ref=4)
        self.assertLessEqual(g.h1, g.h2)
        self.assertGreater(g.t1, 0)
        with self.assertRaises(ValueError):
            impedance.stripline_geometry(D, D.stackups["JLC06161H-3313"], layer=1, up_ref=1, down_ref=2)


class TestImpedancePresets(unittest.TestCase):
    def test_7628_has_all_presets_within_drc_limits(self):
        s = D.stackups["JLC04161H-7628"]
        rules = data.rules_for(D, s, data.Options())
        names = [p.name for p in rules.impedance]
        self.assertEqual(names, [
            "50R_SE", "50R_CPWG", "75R_SE",
            "85R_Diff", "85R_Diff_CPWG",
            "90R_Diff", "90R_Diff_CPWG",
            "100R_Diff", "100R_Diff_CPWG",
            "120R_Diff", "120R_Diff_CPWG",
        ])
        tw = rules.board["min_track_width"]
        for p in rules.impedance:
            self.assertGreaterEqual(p.track_width, tw)
            self.assertGreaterEqual(p.clearance, tw)
            self.assertLess(abs(p.achieved_ohms - p.target_ohms) / p.target_ohms, 0.02)
            if p.kind == "DIFF_CPWG":
                self.assertEqual(p.clearance, 0.20)
                self.assertIsNotNone(p.diff_pair_gap)

    def test_unmanufacturable_presets_are_omitted(self):
        s = D.stackups["JLC04161H-1080"]
        names = {p.name for p in data.rules_for(D, s, data.Options()).impedance}
        self.assertIn("50R_SE", names)
        self.assertIn("90R_Diff", names)
        self.assertIn("90R_Diff_CPWG", names)
        self.assertNotIn("75R_SE", names)
        self.assertNotIn("120R_Diff", names)
        self.assertNotIn("120R_Diff_CPWG", names)

    def test_diff_cpwg_is_narrower_than_diff_microstrip(self):
        presets = {p.name: p for p in data.rules_for(D, D.stackups["JLC04161H-7628"], data.Options()).impedance}
        self.assertLess(presets["90R_Diff_CPWG"].track_width, presets["90R_Diff"].track_width)
        self.assertEqual(presets["90R_Diff_CPWG"].clearance, 0.20)

    def test_no_protocol_names_in_presets(self):
        for p in data.rules_for(D, D.stackups["JLC04161H-7628"], data.Options()).impedance:
            for proto in ("USB", "RS485", "CAN", "PCIE", "ETH", "HDMI", "LVDS"):
                self.assertNotIn(proto, p.name.upper())

    def test_two_layer_cpwg_is_much_narrower_than_microstrip(self):
        presets = {p.name: p for p in data.rules_for(D, D.stackups["JLC-2L-1.6mm-1oz"], data.Options()).impedance}
        self.assertGreater(presets["50R_SE"].track_width, 2.5)
        self.assertLess(presets["50R_CPWG"].track_width, 1.0)
        self.assertEqual(presets["50R_CPWG"].clearance, 0.20)

    def test_apply_updates_preset_netclasses_and_keeps_user_classes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = generate.write_template(D, D.stackups["JLC04161H-7628"], data.Options(), Path(tmp), name="p")
            pro_path = folder / "p.kicad_pro"
            pro = json.loads(pro_path.read_text(encoding="utf-8"))
            pro["net_settings"]["classes"].append(generate.netclass({"name": "MyCustom", "priority": 5, "track_width": 0.33}))
            pro["net_settings"]["netclass_patterns"] = []
            pro_path.write_text(json.dumps(pro), encoding="utf-8")

            apply.apply(D, D.stackups["JLC04161H-3313"], data.Options(), pro_path, write=True)
            after_pro = json.loads(pro_path.read_text(encoding="utf-8"))
            after = after_pro["net_settings"]
            by_name = {c["name"]: c for c in after["classes"]}
            self.assertIn("MyCustom", by_name)
            self.assertEqual(by_name["MyCustom"]["track_width"], 0.33)
            self.assertEqual(after["netclass_patterns"], [])
            # 50R_SE narrowed from 7628 (~0.352 mm) to 3313 (~0.158 mm)
            self.assertAlmostEqual(by_name["50R_SE"]["track_width"], 0.158, places=2)
            # bus aliases present
            aliases = after_pro["schematic"]["bus_aliases"]
            for bus in ("I2C", "SPI", "USB", "RS485"):
                self.assertIn(bus, aliases)

    def test_apply_preserves_user_bus_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = generate.write_template(D, D.stackups["JLC04161H-7628"], data.Options(), Path(tmp), name="p")
            pro_path = folder / "p.kicad_pro"
            pro = json.loads(pro_path.read_text(encoding="utf-8"))
            pro["schematic"]["bus_aliases"] = {"I2C": ["SCL_CUSTOM", "SDA_CUSTOM"], "MYBUS": ["X", "Y"]}
            pro_path.write_text(json.dumps(pro), encoding="utf-8")

            apply.apply(D, D.stackups["JLC04161H-7628"], data.Options(), pro_path, write=True)
            aliases = json.loads(pro_path.read_text(encoding="utf-8"))["schematic"]["bus_aliases"]
            self.assertEqual(aliases["I2C"], ["SCL_CUSTOM", "SDA_CUSTOM"])
            self.assertEqual(aliases["MYBUS"], ["X", "Y"])
            self.assertIn("SPI", aliases)
            self.assertIn("USB", aliases)
            self.assertIn("RS485", aliases)


if __name__ == "__main__":
    unittest.main()
