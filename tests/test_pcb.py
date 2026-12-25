"""PCB initialization checks. Desktop tests use isolated synthetic projects only."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_design_state as fixtures
from test_complex_schematic import prepare_complex, invoke
import erc
import pcb
import pcb_layout
import pcb_route
import wire


class FormatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.epcb2"
        self.lines = ['{"type":"DOCHEAD"}||{"docType":"PCB","editVersion":"4.1.128","uuid":"id"}|']
        errors = []
        for key in ("PREFERENCE", "DRC", "PROHIBITEDREGION", "PARTITION"):
            if key == "PREFERENCE":
                header = {"type": key, "id": key}
                body = dict(lastTrackWidth=10, lastViaDiameter=24, routingMode="SURROUND", snap=True)
                field = "preferenceConfig"
            else:
                header = {"type": "PRIMITIVE", "id": f'["PRIMITIVE","{key}",0]'}
                body = {"color": "#FFCC00"}
                field = "display"
            self.lines.append(json.dumps(header) + "||" + json.dumps(body) + "|")
            errors.append(dict(header, docType="PCB", docUuid="id", docIndex=0, fileLine=len(self.lines),
                               severity="error", code="SCHEMA_REQUIRED", field=field))
        self.path.write_text("\n".join(self.lines), encoding="utf-8")
        docs = [dict(docType="PCB", uuid="id", index=0, startLine=1, records=5, deleted=False)]
        self.strict = dict(ok=False, docs=docs, summary=dict(error=4, warning=0, info=0), problems=errors)
        self.compat = dict(ok=True, docs=docs, summary=dict(error=0, warning=4, info=0),
                           problems=[dict(p, severity="warning") for p in errors])

    def check(self, version="4.1.128", calls=1):
        with patch("probe.run_cli", side_effect=[self.strict, self.compat]) as run:
            report = pcb.validate_format("eda", self.path, 10, "id", version)
        self.assertEqual(run.call_count, calls)
        self.assertNotIn("--lenient", run.call_args_list[0].args[1])
        if calls == 2:
            self.assertEqual(run.call_args.args[1][-2:], ["--lenient", "true"])
        return report

    def test_clean_file_only_uses_strict(self):
        self.strict.update(ok=True, summary=dict(error=0, warning=0, info=0), problems=[])
        self.assertTrue(self.check()["ok"])

    def test_native_metadata_preserves_strict_diagnostics(self):
        report = self.check(calls=2)
        self.assertTrue(report["ok"])
        self.assertFalse(report["strict"]["ok"])
        self.assertEqual(report["strict"]["problems"], self.strict["problems"])
        self.assertEqual(report["problems"], self.compat["problems"])

    def test_140_only_accepts_matching_four_native_records(self):
        self.path.write_text("\n".join(self.lines).replace("4.1.128", "4.1.140"), encoding="utf-8")
        self.assertFalse(self.check("4.1.128")["ok"])
        report = self.check("4.1.140", calls=2)
        self.assertEqual(report["mode"], "editor_4.1.140")
        self.assertFalse(report["strict"]["ok"])
        self.strict["summary"]["error"] = 5
        self.assertFalse(self.check("4.1.140")["ok"])

    def test_reject_wrong_editor_or_file_version(self):
        self.assertFalse(self.check("4.1.140")["ok"])
        self.assertFalse(self.check("4.1.129")["ok"])
        self.path.write_text("\n".join(self.lines).replace("4.1.128", "4.1.127"), encoding="utf-8")
        self.assertFalse(self.check()["ok"])

    def test_reject_extra_truncated_or_unrelated_diagnostics(self):
        self.strict["summary"]["error"] = 5
        self.assertFalse(self.check()["ok"])
        self.strict["summary"]["error"] = 4
        for change in (dict(code="REF_MISSING"), dict(docUuid="other"), dict(fileLine=3),
                       dict(id="other"), dict(field="padNumber"), dict(docType="FOOTPRINT")):
            with self.subTest(change=change), patch.dict(self.strict["problems"][0], change):
                self.assertFalse(self.check()["ok"])

    def test_reject_non_color_record(self):
        self.path.write_text("\n".join(self.lines).replace('"color":', '"pick":true,"color":'), encoding="utf-8")
        self.assertFalse(self.check()["ok"])

    def test_reject_changed_validation_result(self):
        self.compat["problems"][0]["field"] = "different"
        self.assertFalse(self.check(calls=2)["ok"])


class StackupTests(unittest.TestCase):
    def setUp(self):
        self.rules = pcb.load(fixtures.SCRIPTS.parent / "assets/pcb-impedance.template.json")
        self.physical = self.rules["physical_stack"]
        self.nets = {"GND", "CLK", "D_P", "D_N"}

    def test_microstrip_examples(self):
        pcb.validate_rules(self.rules)
        plan = pcb.physical_plan(self.rules, self.nets)["physical_plan"]
        self.assertFalse(plan["fabrication_verified"])
        self.assertAlmostEqual(plan["calculated_mm"], 1.6)
        single, pair = plan["microstrip_estimates"]
        self.assertEqual((single["width_mm"], single["estimated_ohm"]), (0.301, 50.0172))
        self.assertEqual((pair["width_mm"], pair["estimated_ohm"]), (0.266, 90.0747))
        target = self.rules["impedance"][1]
        target.pop("gap_mm")
        target["width_mm"] = pair["width_mm"]
        solved = pcb.physical_plan(self.rules)["physical_plan"]["microstrip_estimates"][1]
        self.assertEqual(solved["gap_mm"], 0.199)
        self.assertAlmostEqual(solved["estimated_ohm"], 90, delta=0.1)

    def test_invalid_stackup(self):
        for bad in (dict(source=" "), dict(thickness_mm=2), dict(tolerance_mm=False),
                    dict(copper_mm=[0.035]), dict(dielectrics=[]),
                    dict(dielectrics=[dict(thickness_mm=0.18, er=1)] * 3)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pcb.validate_rules(dict(self.rules, physical_stack=dict(self.physical, **bad)))
        del self.rules["physical_stack"]
        with self.assertRaisesRegex(ValueError, "physical_stack"):
            pcb.validate_rules(self.rules)

    def test_invalid_signal_constraints(self):
        pair = self.rules["impedance"][1]
        for bad in (dict(reference_id=15), dict(layer_id=15), dict(layer_id=True),
                    dict(nets=["X", "CLK"]), dict(nets=["GND", "D_N"]), dict(nets=["CLK", "D_N"]),
                    dict(gap_mm=0.01), dict(width_mm=0.09), dict(width_mm=0.4),
                    dict(target_ohm=200), dict(tolerance_pct=100)):
            self.rules["impedance"][1] = dict(pair, **bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pcb.physical_plan(self.rules, self.nets)

    def test_compare_editor_stack(self):
        layers = []
        for i, thickness in enumerate(self.physical["copper_mm"]):
            layers.append(dict(kind="copper", thickness=thickness / 0.0254))
            if i < 3:
                gap = self.physical["dielectrics"][i]
                layers.append(dict(kind="dielectric", thickness=gap["thickness_mm"] / 0.0254,
                                   permittivity=gap["er"]))
        actual = dict(unit="mil", layers=[dict(kind="other"), *layers], totalThickness=99)
        self.assertEqual(pcb.physical_differences(self.rules, actual), [])
        layers[1]["permittivity"] = 4.8
        layers[4]["thickness"] = 2
        differences = pcb.physical_differences(self.rules, actual)
        self.assertEqual([(d["kind"], d["index"], d["field"]) for d in differences],
                         [("dielectric", 1, "er"), ("copper", 3, "thickness_mm")])
        with self.assertRaisesRegex(ValueError, "unit"):
            pcb.physical_differences(self.rules, dict(actual, unit="unknown"))

    def test_no_ordinary_routing_for_controlled_nets(self):
        with self.assertRaisesRegex(ValueError, "Controlled impedance"):
            pcb_route.settings({}, self.rules, self.nets)


class PcbTests(unittest.TestCase):
    def setUp(self):
        self.rules = pcb.load(fixtures.SCRIPTS.parent / "assets/pcb-rules.template.json")
        self.outline = pcb.validate_rules(self.rules)
        self.spec = ({"C1"}, {"GND"}, {("C1", "1"): "GND", ("C1", "2"): None})
        self.parts = {"C1": ("C1523", "C0402", "fp")}
        self.pads = [{"padNumber": "1", "net": "GND"}, {"padNumber": "2", "net": ""}]
        self.item = {"ref": "C1", "lcsc": "C1523", "footprint": {"name": "C0402", "uuid": "fp"},
                     "pads": self.pads}
        pins = {pad["padNumber"]: {"number": pad["padNumber"], "net": pad["net"]} for pad in self.pads}
        self.export = {"version": "2.0.0", "components": {"c": {
            "props": {"Designator": "C1"}, "pinInfoMap": pins}}}
        self.data = {"items": [self.item], "outline": [self.outline.copy()],
                     "stack": [{"layerId": n} for n in (1, 15, 16, 2)],
                     "width": {"minValue": 0.1499997, "defaultValue": 0.25, "maxValue": 2.000001},
                     "gap": 0.15999968, "netlist": json.dumps(self.export)}

    def verify(self, reopened=True):
        pcb.verify_board(self.data, self.rules, self.outline, self.spec, self.parts, reopened=reopened)

    def test_rules_and_conversion(self):
        self.assertAlmostEqual(self.outline[3] * 0.0254, 60)
        self.assertAlmostEqual(self.outline[4] * 0.0254, 40)
        pcb.validate_rules(dict(self.rules, copper_layers=2))
        for bad in ({"copper_layers": 3}, {"height_mm": False}, {"track_gap_mm": 0},
                    {"width_mm": float("inf")}, {"unknown": 1},
                    {"track_mm": dict(self.rules["track_mm"], preferred=3)}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pcb.validate_rules(dict(self.rules, **bad))

    def test_stack_must_persist(self):
        self.verify()
        self.data["stack"].pop()
        self.verify(reopened=False)
        with self.assertRaisesRegex(ValueError, "stack"):
            self.verify()

    def test_inner_plane_plan_and_net_validation(self):
        self.assertEqual([row["role"] for row in pcb.stack_plan(self.rules)],
                         ["signal", "unassigned", "unassigned", "signal"])
        rules = dict(self.rules, inner_planes={"ground_net": "GND", "power_net": "3V3"})
        pcb.validate_rules(rules)
        self.assertEqual(pcb.stack_plan(rules, {"GND", "3V3"})[1:3], [
            {"layer_id": 15, "role": "ground_reference", "net": "GND"},
            {"layer_id": 16, "role": "power_plane", "net": "3V3"},
        ])
        with self.assertRaisesRegex(ValueError, "Unknown inner plane nets"):
            pcb.stack_plan(rules, {"GND"})
        for invalid in (dict(rules, copper_layers=2), dict(rules, inner_planes=None),
                        dict(rules, inner_planes={"ground_net": "GND", "power_net": "GND"})):
            with self.subTest(rules=invalid), self.assertRaises(ValueError):
                pcb.validate_rules(invalid)

    def test_even_layer_counts_and_explicit_roles(self):
        for n in range(2, 33, 2):
            rules = dict(self.rules, copper_layers=n)
            pcb.validate_rules(rules)
            self.assertEqual([p["layer_id"] for p in pcb.stack_plan(rules)], [1, *range(15, n + 13), 2])
        for n in (True, 0, 6.0, 7, 34):
            with self.assertRaises(ValueError):
                pcb.validate_rules(dict(self.rules, copper_layers=n))
        ground = dict(role="ground_reference", net="GND")
        signal = dict(role="signal")
        layers = [ground, signal, signal, ground]
        rules = dict(self.rules, copper_layers=6, inner_layers=layers)
        self.assertEqual(pcb.stack_plan(rules, {"GND"})[-2]["net"], "GND")
        for invalid in (layers[:3], None, [ground, signal, signal, dict(role="power_plane", net="GND")],
                        [ground, signal, signal, dict(role="signal", net="GND")]):
            with self.assertRaises(ValueError):
                pcb.validate_rules(dict(rules, inner_layers=invalid))
        with self.assertRaisesRegex(ValueError, "Unknown inner"):
            pcb.stack_plan(rules, {"VCC"})

    def test_four_edges_and_multiple_notches(self):
        cuts = [[20, 0, 23, 4], [56, 8, 60, 14], [4, 0, 10, 3],
                [20, 36, 24, 40], [0, 8, 4, 14]]
        outline = pcb.validate_rules(dict(self.rules, edge_notches_mm=cuts))
        self.assertEqual(outline, pcb.validate_rules(dict(self.rules, edge_notches_mm=cuts[::-1])))
        self.assertEqual(outline[2], "L")
        coords = [round(x * 0.0254, 5) for x in outline[:2] + outline[3:]]
        points = list(zip(coords[::2], coords[1::2]))
        self.assertEqual(points[0], points[-1])
        self.assertEqual(len(points), 25)
        area = 0
        for (x, y), (u, v) in zip(points, points[1:]):
            self.assertNotEqual(x == u, y == v)
            area += (x * v - y * u) / 2
        self.assertEqual(area, 60 * 40 - 12 - 24 - 18 - 16 - 24)

    def test_notched_readback(self):
        path = pcb.validate_rules(dict(self.rules, edge_notches_mm=[[10, 36, 18, 40]]))
        coords = path[:2] + path[3:-2]
        pairs = list(zip(coords[::2], coords[1::2]))
        for order in (pairs[::-1], pairs[3:] + pairs[:3]):
            actual = [*order[0], "L", *(v for xy in order[1:] for v in xy), *order[0]]
            self.assertTrue(pcb.same_outline(actual, path))
            for i in (2, 5, -1):
                changed = actual.copy()
                changed[i] = "ARC" if i == 2 else actual[i] + 0.001
                self.assertFalse(pcb.same_outline(changed, path))

    def test_notches_must_be_separate_and_on_one_edge(self):
        for cuts in (None, [[1, 1, 5, 5]], [[0, 0, 4, 4]], [[0, 2, 60, 3]],
                     [[0, 1, 4, 5], [4, 0, 8, 3]], [[0, 2, 5, 8], [1, 0, 4, 5]],
                     [[0, 2, 1e-7, 4]], [[0, False, 1, 2]], [[0, 2, 2, 41]]):
            with self.subTest(cuts=cuts), self.assertRaises(ValueError):
                pcb.validate_rules(dict(self.rules, edge_notches_mm=cuts))

    def test_wrong_outline_and_gap(self):
        self.data["outline"][0][3] += 1
        with self.assertRaisesRegex(ValueError, "outline"):
            self.verify()
        self.data["outline"] = [self.outline]
        self.data["gap"] = 0.12
        with self.assertRaisesRegex(ValueError, "track rules"):
            self.verify()

    def test_footprint_and_pad_identity(self):
        for item in (dict(self.item, lcsc="C1"), dict(self.item, footprint={"uuid": "other"}),
                     dict(self.item, pads=self.pads[:1]), dict(self.item, pads=self.pads * 2),
                     dict(self.item, pads=[self.pads[0], dict(self.pads[1], net="GND")])):
            self.data["items"] = [item]
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.verify()

    def test_pcb_netlist_must_match_even_when_pads_match(self):
        self.export["components"]["c"]["pinInfoMap"]["2"]["net"] = "GND"
        self.data["netlist"] = json.dumps(self.export)
        with self.assertRaisesRegex(ValueError, "netlist"):
            self.verify()

    def test_no_wiring_no_copy(self):
        case = fixtures.RevisionTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.board_to_pinout()
        with redirect_stderr(StringIO()):
            self.assertEqual(pcb.main(["--project", str(case.root)]), 2)
        self.assertFalse(list(case.root.glob("pcb-r*")))

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in PCB synchronization")
    def test_desktop_pcb(self):
        self.desktop_pcb(recessed=False)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in recessed USB connector")
    def test_desktop_recessed(self):
        # Match the test library outline exactly. These are not fabrication dimensions.
        self.rules["edge_notches_mm"] = [[6.100338, 0, 13.900678, 4.40182]]
        self.desktop_pcb(recessed=True)

    def desktop_pcb(self, recessed):
        case = fixtures.RevisionTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        spec = prepare_complex(case)
        result = invoke(case, wire, "--connections", case.write("spec.json", spec),
                        "--label-net", "3V3", "--label-net", "VBUS", "--label-net", "GND")
        case.cli("record", "schematic", result["path"])
        self.assertTrue(invoke(case, erc)["strict_passed"])
        wired = (case.root / result["path"]).parent
        case.generate("--grade", "schematic", "--coverage", case.root / "coverage.json",
                      "--catalog", case.root / "catalog.json", "--connections", wired / "connections.json",
                      "--netlist", wired / "verified.enet")
        case.cli("complete", "TASK-4", case.write("review.json", {"simulated": True}))
        with self.assertRaisesRegex(ValueError, "blocked"):
            pcb.preflight(pcb.Project(case.root))
        case.cli("complete", "TASK-5", case.write("rules-pcb.json", self.rules))
        self.assertEqual(invoke(case, pcb, "--plan-only")["components"], 11)
        self.assertFalse(list(case.root.glob("pcb-r*")))
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status = pcb.main(["--project", str(case.root)])
        self.assertEqual(status, 0, output.getvalue()[:800])
        report = json.loads(output.getvalue())
        self.assertTrue(report["sync_verified"])
        self.assertEqual((report["components"], report["nets"], report["pads"], report["nc"]), (11, 7, 80, 37))
        self.assertEqual(report["status"], "pcb_initialized")
        self.assertEqual(report["format"]["summary"]["error"], 0)
        if report["format"]["mode"] in ("editor_4.1.128", "editor_4.1.140"):
            self.assertEqual(report["format"]["strict"]["summary"]["error"], 4)
            self.assertEqual(report["format"]["summary"]["warning"], 4)
        folder = (case.root / report["path"]).parent
        before = {p: pcb.checksum(p) for p in folder.rglob("*") if p.is_file()}
        checked = invoke(case, pcb, "--recheck")
        self.assertTrue(checked["rechecked"])
        self.assertEqual(checked["format"], report["format"])
        self.assertEqual(before, {p: pcb.checksum(p) for p in folder.rglob("*") if p.is_file()})
        self.assertIn("initialization", case.cli("complete", "TASK-6", report["path"], code=2)["error"])
        self.assertNotIn("TASK-6", case.cli("status")["completed"])
        with redirect_stderr(StringIO()):
            self.assertEqual(pcb.main(["--project", str(case.root)]), 2)
        layout_rules = pcb.load(fixtures.SCRIPTS.parent / "assets/pcb-layout.template.json")
        if recessed:
            del layout_rules["fixed_mm"]["J1"]
            layout_rules["recessed"] = dict(ref="J1", notch_index=0, max_overhang_mm=1)
        flags = ["--rules", case.write("layout.json", layout_rules)]
        preview = invoke(case, pcb_layout, *flags, "--plan-only")
        self.assertFalse(list(case.root.glob("pcb-layout-r*")))
        self.assertEqual([item["ref"] for item in preview["footprint_outlines"]], ["J1"])
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status = pcb_layout.main(["--project", str(case.root), *map(str, flags)])
        self.assertEqual(status, 1, output.getvalue()[:800])
        layout = json.loads(output.getvalue())
        self.assertEqual(preview["planned_mm"], layout["planned_mm"])
        self.assertEqual(layout["status"], "pcb_layout_review")
        review = layout["mechanical"]
        self.assertFalse(review["ok"])
        self.assertFalse(review["footprint_outlines"][0]["closed"])
        if recessed:
            profile = review["footprint_outlines"][0]["edge_profile"]
            self.assertEqual(profile["offset_mm"], 0)
            self.assertAlmostEqual(layout["actual_mm"]["J1"]["y"], 3.301238, places=5)
            self.assertLess(layout["actual_mm"]["J1"]["bounds"][1], 0)
            self.assertTrue(pcb.same_outline(review["joined_path_mil"], preview["joined_path_mil"]))
        else:
            self.assertIsNone(review["joined_path_mil"])
        self.assertEqual(review["unconnected_count"], 43)
        self.assertEqual(len(review["issues"]), 9)
        self.assertEqual({i["pads"][0] for i in review["issues"]},
                         {f"J1.{n}" for n in (1, 2, 3, 4, 5, 7, 8, 10, 11)})
        for issue in review["issues"]:
            self.assertEqual(issue["outlines"], ["J1"])
            self.assertLess(issue["actual_mm"], issue["required_mm"])
        self.assertEqual(len(layout["actual_mm"]), 11)
        self.assertEqual(layout["actual_mm"]["C2"]["rotation"], 90)
        self.assertAlmostEqual(layout["actual_mm"]["J1"]["x"], 10, places=5)
        self.assertEqual(before, {p: pcb.checksum(p) for p in folder.rglob("*") if p.is_file()})
        self.assertNotIn("TASK-6", case.cli("status")["completed"])
        case.cli("complete", "TASK-6", layout["path"], code=2)
        netlist = (folder / "pcb.enet").read_bytes()
        (folder / "pcb.enet").write_text("changed", encoding="utf-8")
        with redirect_stderr(StringIO()), patch("probe.invoke_headless") as invoke_eda:
            self.assertEqual(pcb.main(["--project", str(case.root), "--recheck"]), 2)
            invoke_eda.assert_not_called()
        case.cli("complete", "TASK-6", layout["receipt"], code=2)
        (folder / "pcb.enet").write_bytes(netlist)
        case.cli("complete", "TASK-6", layout["receipt"], code=2)
        self.assertNotIn("TASK-6", case.cli("status")["completed"])
