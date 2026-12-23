"""Strict rule results and pin checks, without a desktop client."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/eda-hardware-design/scripts"))
import erc


class ElectricalTests(unittest.TestCase):
    def setUp(self):
        self.spec = {"components": ["U1", "U2"], "nets": {
            "CLK": [{"ref": "U1", "pin": "1"}, {"ref": "U2", "pin": "1"}]},
            "nc": [{"ref": "U1", "pin": "2"}]}
        self.devices = {ref: {"props": {"Designator": ref}, "pinInfoMap": {
            "1": {"number": "1", "net": "CLK"}}} for ref in self.spec["components"]}
        self.devices["U1"]["pinInfoMap"]["2"] = {"number": "2", "net": ""}
        self.pinout = {"devices": [{"ref": "U1", "pads": [{"pad": "2", "reserved": True}]}],
                       "assignments": [{"ref": ref, "pad": "1", "net": "CLK", "direction": direction}
                                       for ref, direction in (("U1", "out"), ("U2", "in"))]}
        self.item = {"primitiveId": "p1", "sheet": "page", "designator": "U1", "name": "2"}
        self.warn = {"type": "warn", "rule": "CHECKFLOATPIN", "primitives": [self.item]}

    def evaluate(self, rows, passed=False):
        data = json.dumps({"version": "2.0.0", "components": self.devices})
        return erc.evaluate(dict(netlist=data, rows=rows, passed=passed),
                            {"page": "A"}, self.spec, self.pinout)

    def test_consistency_and_missing_details(self):
        self.assertTrue(self.evaluate([], True)["ok"])
        for rows, passed in ((True, True), ([], False), ([self.warn], True),
                             ([], 1), ([dict(self.warn, type="unknown")], False)):
            with self.subTest(rows=rows), self.assertRaises(erc.probe.ProbeError):
                self.evaluate(rows, passed)

    def test_declared_nc_never_becomes_a_strict_pass(self):
        report = self.evaluate([self.warn])
        self.assertFalse(report["ok"])
        self.assertEqual(report["status"], "review_nc")
        self.assertEqual(report["matched_nc"], self.spec["nc"])
        self.assertEqual(report["violations"], [self.warn])
        for bad in (dict(self.warn, primitives=[]), dict(self.warn, type="fatalError"),
                    dict(self.warn, type="error"), dict(self.warn, rule="OTHER"),
                    dict(self.warn, primitives=[dict(self.item, name="1")]),
                    dict(self.warn, primitives=[dict(self.item, sheet="unknown")])):
            with self.subTest(bad=bad):
                self.assertEqual(self.evaluate([self.warn, bad])["status"], "failed")

    def test_netlist_and_reserved_pins_even_on_clean_desktop(self):
        self.devices["U1"]["pinInfoMap"]["2"]["net"] = "CLK"
        self.devices["U2"]["pinInfoMap"]["1"]["net"] = "OTHER"
        report = self.evaluate([], True)
        self.assertEqual(report["status"], "failed")
        self.assertEqual({issue["code"] for issue in report["electrical_issues"]},
                         {"assignment_mismatch", "reserved_pin"})
        self.assertFalse(report["comparison"]["ok"])
        self.assertEqual(self.evaluate([self.warn])["matched_nc"], [])

    def test_undeclared_pin_on_unlisted_net(self):
        self.devices["U2"]["pinInfoMap"]["3"] = {"number": "3", "net": "EXTRA"}
        report = self.evaluate([], True)
        self.assertFalse(report["ok"])
        self.assertEqual(report["comparison"]["differences"][0]["code"], "undeclared_pin")

    def test_drivers(self):
        for second in ("out", "open_drain"):
            self.pinout["assignments"][1]["direction"] = second
            report = self.evaluate([self.warn])
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["electrical_issues"][0]["code"], "driver_conflict")
        self.pinout["assignments"][0]["direction"] = "open_drain"
        self.assertTrue(self.evaluate([], True)["ok"])
