"""Isolated stress fixture. Tests drawing fidelity only, never electrical suitability for manufacture."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import unittest

import test_design_state as fixtures
import bom
import erc
import layout
import part_search
import place
import probe
import wire
from requirements_check import fingerprint


def complex_fixture():
    parts = {"C8734": ["U1"], "C51118": ["U2"], "C40940": ["J1"], "C15850": ["C1", "C2"],
             "C14663": ["C3", "C4", "C5", "C6", "C7"], "C17414": ["R1"]}
    nets = {
        "VBUS": "J1.1 U2.1 U2.3 C1.1",
        "USB_DM": "J1.2 U1.32", "USB_DP": "J1.3 U1.33",
        "3V3": "U2.5 C2.1 U1.1 U1.9 U1.24 U1.36 U1.48 C3.1 C4.1 C5.1 C6.1",
        "GND": ("J1.5 J1.6 J1.7 J1.8 J1.9 J1.10 J1.11 U2.2 C1.2 C2.2 U1.8 U1.23 U1.35 U1.47 "
                "C3.2 C4.2 C5.2 C6.2 C7.2 R1.2"),
        "NRST": "U1.7 C7.1", "BOOT0": "U1.44 R1.1",
    }
    nc = {"U1": "2 3 4 5 6 10 11 12 13 14 15 16 17 18 19 20 21 22 25 26 27 28 29 30 31 34 37 38 39 40 41 42 43 45 46",
          "U2": "4", "J1": "4"}
    spec = {"components": [ref for refs in parts.values() for ref in refs],
            "nets": {n: [dict(zip(("ref", "pin"), endpoint.split("."))) for endpoint in pins.split()]
                     for n, pins in nets.items()},
            "nc": [dict(ref=r, pin=p) for r, pins in nc.items() for p in pins.split()]}
    assignments = [dict(ref=p["ref"], pad=p["pin"], function="terminal", net=net, direction="passive")
                   for net, pins in spec["nets"].items() for p in pins]
    rules = {"gap": 60, "groups": [
        {"page": "电源", "refs": ["J1"], "bounds": [90, 300, 340, 690]},
        {"page": "电源", "refs": ["U2", "C1", "C2"], "bounds": [360, 290, 1010, 700]},
        {"page": "MCU", "refs": ["U1"], "bounds": [390, 260, 770, 720]},
        {"page": "MCU", "refs": ["C3", "C4", "C7"], "bounds": [80, 260, 360, 720]},
        {"page": "MCU", "refs": ["C5", "C6", "R1"], "bounds": [800, 260, 1090, 720]}]}
    return parts, spec, assignments, rules


def prepare_complex(case):
    parts, spec, assignments, rules = complex_fixture()
    params = dict(queries=list(parts), exact=True, limit=5)
    raw = probe.invoke_headless(probe.find_eda(None), part_search.SEARCH, params, 90)
    catalog = part_search.catalog(raw, params["queries"], True)
    catalog["catalog_sha256"] = fingerprint(catalog)
    by_code = {row["lcsc"]: row for row in catalog["items"]}
    case.assertEqual(set(parts), set(by_code))
    case.brief["goal"] = "原理图压力测试，仅检查几何与网表"
    hardware, selection = [], []
    for role, (code, refs) in zip(("mcu", "ldo", "usb", "bulk", "bypass", "boot"), parts.items()):
        hardware.append(dict(role=role, count=len(refs), attributes={}))
        identity = {k: by_code[code][k] for k in bom.IDENTITY}
        selection.append(dict(case.part, **identity, role=role, attributes={}, refs=refs, reason="模拟用料"))
    case.brief["requirements"][0].update(category="测试", statement="双页多引脚与电源网络",
                                         acceptance="回读全部引脚与网络", hardware=hardware)
    case.plan["brief_sha256"] = fingerprint(case.brief)
    case.selection["parts"] = selection
    case.approve_board()
    checks = {k: dict(refs=[], evidence="模拟覆盖", missing=[])
              for k in ("power", "peripherals", "protection", "connectors", "assembly")}
    case.generate("--coverage", case.write("coverage.json", checks),
                  "--catalog", case.write("catalog.json", catalog))
    devices = []
    for part in selection:
        for ref in part["refs"]:
            pads = [dict(pad=a["pad"], resource=a["pad"], functions=["terminal"], reserved=False)
                    for a in assignments if a["ref"] == ref]
            devices.append(dict(ref=ref, mpn=part["mpn"], source="模拟引脚表", pads=pads))
    pins = dict(case.pins(), nets=list(spec["nets"]), assignments=assignments, devices=devices)
    case.cli("record", "pinout", case.write("pins.json", pins))
    case.init_cli()
    invoke(case, layout, "--rules", case.write("rules.json", rules), "--output", "auto.json")
    invoke(case, place, "--layout", case.root / "auto.json")
    return spec


def invoke(case, module, *flags):
    output = StringIO()
    with redirect_stdout(output), redirect_stderr(output):
        status = module.main(["--project", str(case.root), "--timeout", "120", *map(str, flags)])
    case.assertEqual(status, 0, output.getvalue()[:1800])
    return json.loads(output.getvalue())


class ComplexSchematicTests(unittest.TestCase):
    def test_fixture_pin_coverage(self):
        parts, spec, assignments, rules = complex_fixture()
        refs, nets, pins = wire.netlist_check.parse_requirements(spec)
        self.assertEqual((len(refs), len(nets), len(pins), len(assignments)), (11, 7, 80, 43))
        self.assertEqual({n for (ref, n) in pins if ref == "U1"}, {str(i) for i in range(1, 49)})
        self.assertEqual({n for (ref, n) in pins if ref == "J1"}, {str(i) for i in range(1, 12)})
        self.assertEqual({p["net"] for p in assignments}, nets)
        self.assertEqual({r for group in rules["groups"] for r in group["refs"]}, refs)
        self.assertEqual(pins["U1", "32"], pins["J1", "2"])
        self.assertEqual(pins["U1", "33"], pins["J1", "3"])
        self.assertNotEqual(pins["U1", "32"], pins["U1", "33"])

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in EDA MCU and USB")
    def test_desktop_mcu_usb(self):
        case = fixtures.RevisionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        spec = prepare_complex(case)
        args = ["--connections", case.write("spec.json", spec),
                "--label-net", "3V3", "--label-net", "VBUS", "--label-net", "GND"]
        preview = invoke(case, wire, *args, "--plan-only")
        self.assertFalse(list(case.root.glob("wired-r*")))
        result = invoke(case, wire, *args)
        for key in ("routes", "labels", "label_nets"):
            self.assertEqual(result[key], preview[key])
        self.assertEqual(len(result["nc_markers"]), len(spec["nc"]))
        for page, routes in result["routes"].items():
            self.assertGreater(sum(r["net"] == "GND" for r in routes), 1)
            labels = [a for a in result["labels"][page] if a["kind"] == "net"]
            self.assertCountEqual([a["route"] for a in labels], range(len(routes)))
            for label in labels:
                self.assertEqual(label["owner"], routes[label["route"]]["net"])
        self.assertEqual(result["comparison"]["differences"], [])
        case.cli("record", "schematic", result["path"])
        report = invoke(case, erc)
        self.assertTrue(report["strict_passed"])
        self.assertEqual(report["violations"], [])
