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

    def test_reject_wrong_editor_or_file_version(self):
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
        if report["format"]["mode"] == "editor_4.1.128":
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
        flags = ["--rules", fixtures.SCRIPTS.parent / "assets/pcb-layout.template.json"]
        preview = invoke(case, pcb_layout, *flags, "--plan-only")
        self.assertFalse(list(case.root.glob("pcb-layout-r*")))
        layout = invoke(case, pcb_layout, *flags)
        self.assertEqual(preview["planned_mm"], layout["planned_mm"])
        self.assertEqual(layout["status"], "pcb_layout_verified")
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
        case.cli("complete", "TASK-6", layout["receipt"])
        self.assertIn("TASK-6", case.cli("status")["completed"])
        (case.root / layout["path"]).write_text("changed", encoding="utf-8")
        self.assertIn("modified artifact", case.cli("status", code=2)["error"])
