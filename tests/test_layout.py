"""Deterministic schematic planning without desktop or network access."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/eda-hardware-design/scripts"))
import layout
import place
import probe
from requirements_check import fingerprint


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.shape = {"uuid": "sym", "box": {"minX": -15, "maxX": 15, "minY": -8, "maxY": 8},
                      "pins": [["1", -15, 0, "left"], ["2", 15, 0, "right"]]}
        self.parts = {ref: {"lcsc": "C1", "role": "cap"} for ref in ("C1", "C2")}
        self.pins = {"assignments": [
            dict(ref=ref, net="SIG", pad="2", direction="passive") for ref in self.parts]}

    def plan(self, rules=None, pages=("A",)):
        return layout.arrange(self.parts, self.pins, pages, {"C1": json.dumps(self.shape)}, rules or {})

    def test_facing_pins_and_stable_order(self):
        rows, report = self.plan()
        self.assertEqual(rows[0]["y"], rows[1]["y"])
        self.assertEqual([row["rotation"] for row in rows], [0, 180])
        self.assertLess(rows[0]["x"], rows[1]["x"])
        self.assertEqual(report["without_assignments"], [])
        self.parts = dict(reversed(list(self.parts.items())))
        self.pins["assignments"].reverse()
        self.assertEqual(self.plan(), (rows, report))

    def test_keepouts_and_narrow_region(self):
        region = [100, 250, 260, 320]
        rules = {"groups": [{"page": "A", "refs": list(self.parts), "bounds": region}]}
        rows, _ = self.plan(rules)
        self.assertGreaterEqual(rows[1]["x"] - rows[0]["x"], 90)
        rules["keepouts"] = [{"page": "A", "bounds": region}]
        with self.assertRaisesRegex(layout.NoSpace, "no legal position"):
            self.plan(rules)

    def test_function_groups_and_cross_page_report(self):
        rules = {"groups": [{"page": "B", "refs": ["C1"]}, {"page": "A", "refs": ["C2"]}]}
        rows, report = self.plan(rules, ("A", "B"))
        self.assertEqual([r["page"] for r in rows], ["B", "A"])
        self.assertEqual(report["cross_page_nets"], ["SIG"])
        with self.assertRaisesRegex(ValueError, "each|Each"):
            self.plan(pages=("A", "B", "C"))

    def test_invalid_rules_and_geometry(self):
        for rules in ({"grid": True}, {"gap": 0}, {"margin": 20},
                      {"groups": [{"page": "X", "refs": ["C1"]}]},
                      {"groups": [{"page": "A", "refs": ["C1", "C1"]}]},
                      {"keepouts": [{"page": "A", "bounds": [0, 0, 100, 100]}]}):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                self.plan(rules)
        self.shape["pins"][1][0] = "1"
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.plan()

    def test_many_unassigned_parts_respect_clearances(self):
        self.parts.update({f"C{i}": self.parts["C1"] for i in range(3, 31)})
        keepout = (430, 380, 630, 510)
        rows, report = self.plan({"keepouts": [{"page": "A", "bounds": keepout}]})
        self.assertEqual(len(report["without_assignments"]), 28)
        obstacles = [keepout]
        for row in rows:
            x, y = row["x"], row["y"]
            self.assertEqual((x % 10, y % 10), (0, 0))
            rect = layout.rectangle([x-25, y-20, x+25, y+28], layout.AREA)
            self.assertTrue(all(layout.separated(rect, other, 40) for other in obstacles))
            obstacles.append(rect)

    def test_asymmetric_symbol_and_fractional_pins(self):
        self.shape["box"].update(minX=-50, maxX=20)
        self.shape["pins"][0][1] = -49.5
        _, box, offsets = list(layout.orientations(self.shape))[1]
        self.assertEqual(offsets["1"], (0, -49.5, 0, -1))
        self.assertLessEqual(box[1], -50)
        self.shape["pins"].append(["3", 1, 8, "top"])
        self.assertEqual(len(list(layout.orientations(self.shape))), 1)

    def test_stale_plan_and_pin_geometry(self):
        part = dict(lcsc="C1", mpn="Demo", manufacturer="Example", footprint="C0402", package="0402",
                    device_uuid="dev", footprint_uuid="fp", trace=[dict(role="cap", attributes={}, refs=["C1"])])
        bom = dict(items=[part])
        digest = fingerprint(layout.positions(bom))
        bom["placement_sha256"] = digest
        pinout = dict(placement_sha256=digest, assignments=[], devices=[])
        pages = [dict(type="schematic_page", name="A", uuid="page")]
        with patch("layout.symbols", return_value={"C1": json.dumps(self.shape)}):
            data, _ = layout.generate("eda", bom, pinout, pages, {}, 1)
        groups = place.prepare(bom, pinout, data, pages)
        row = dict(data["components"][0], page="page", lcsc="C1", mpn="Demo", footprint="C0402",
                   bom=True, pcb=True, id="id", symbol_id="s", device_id="d", footprint_id="f",
                   pins=[dict(number=n, x=0, y=0, rotation=0) for n in ("1", "2")])
        result = dict(components=[row], sources=[dict(ref="C1", library_uuid="lib", symbol_uuid="sym",
                       device_uuid="dev", footprint_uuid="fp", numbers=["1", "2"])])
        with self.assertRaisesRegex(probe.ProbeError, "planned position"):
            place.verify(groups, result, result)
        for changed, target in ((dict(pinout, nets=["new"]), pages), (pinout, [dict(pages[0], uuid="other")])):
            with self.assertRaisesRegex(ValueError, "stale"):
                place.prepare(bom, changed, data, target)
        data["auto"]["rules"]["gap"] = 70
        with self.assertRaisesRegex(ValueError, "rules changed"):
            place.prepare(bom, pinout, data, pages)
        data["auto"]["rules"].clear()
        data["components"][0]["x"] += 10
        with self.assertRaisesRegex(ValueError, "modified"):
            place.prepare(bom, pinout, data, pages)
