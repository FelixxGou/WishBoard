"""Offline checks for component selection, supplied parts and BOM output."""

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1] / "skills" / "eda-hardware-design"
sys.path.insert(0, str(SKILL / "scripts"))
import bom
import part_search
import probe
from requirements_check import fingerprint


class SelectionTests(unittest.TestCase):
    def setUp(self):
        req = dict(id="REQ-1", category="显示", priority="必须", statement="显示状态", acceptance="可见状态图标")
        self.brief = dict(goal="显示板", requirements=[req], notes=[], open_questions=[])
        self.task = dict(id="TASK-1", title="选型", depends_on=[], requirement_ids=["REQ-1"],
                         blockers=[], deliverable="初版 BOM", acceptance="复核封装")
        self.plan = dict(brief_sha256=fingerprint(self.brief), board_flow=None, tasks=[self.task])
        self.selection = json.loads((SKILL / "assets/selection.template.json").read_bytes())
        self.selection.update(task_id="TASK-1", boards=2, plan_sha256=fingerprint(self.plan))
        self.part = self.selection["parts"][0]
        self.part.update(refs=["DS1"], requirement_ids=["REQ-1"], manufacturer="示例厂",
                         mpn="TEST-D", package="FPC", reason="接口匹配", evidence="图纸 A 第 2 页")
        self.item = dict(manufacturer="示例厂", mpn="TEST-D", package="FPC", lcsc="C123",
                         device_uuid="test-device", footprint_uuid="test-footprint", footprint="FPC-TEST")
        self.catalog = dict(ok=True, mode="lcsc", items=[self.item])

    def build(self):
        return bom.build(self.brief, self.plan, self.selection, self.catalog)

    def test_exact_lookup_filters_near_hits_and_reads_both_formats(self):
        props = {"Supplier Part": "C123", "Manufacturer Part": "TEST-D"}
        hit = dict(otherProperty=props, footprint=dict(name="FPC", uuid="id"), supplierId="C124")
        near = dict(otherProperty={"Supplier Part": "C1234"})
        response = {"version": "test", "results": [[near, hit]]}
        result = part_search.catalog(response, ["C123"], True)
        self.assertEqual([row["lcsc"] for row in result["items"]], ["C123"])
        self.assertEqual(result["items"][0]["footprint"], "FPC")
        self.assertEqual(part_search.normalize(dict(footprintName="QFN"))["footprint"], "QFN")
        self.assertFalse(part_search.catalog(response, ["C999"], True)["ok"])

    def test_close_after_search_error(self):
        with patch.object(probe, "run_cli", side_effect=[{"sessionId": "test"}, probe.ProbeError("failed"), None]) as cli:
            with self.assertRaises(probe.ProbeError):
                probe.invoke_headless("eda", "code", {}, 1)
            self.assertEqual(cli.call_args.args[1], ["session", "close", "--session", "test", "--destroy"])

    def test_user_specified_and_external_parts(self):
        self.selection["specified"] = {"DS1": {"mpn": "TEST-D"}}
        result = self.build()
        self.assertEqual(result["items"][0]["specified_refs"], ["DS1"])
        self.assertIsNone(result["total_cny"])
        self.assertTrue(result["warnings"])
        self.part["mpn"] = "OTHER"
        self.assertFalse(self.build()["ok"])
        self.part["refs"] = ["DS2"]
        self.assertIn("Missing specified part DS1", self.build()["issues"])

    def test_library_mismatches_and_ambiguous_results(self):
        self.part["lcsc"] = "C123"
        self.assertTrue(self.build()["ok"])
        for field in ("package", "manufacturer", "mpn", "footprint_uuid", "lcsc"):
            with self.subTest(field=field), patch.dict(self.item, {field: None}):
                self.assertFalse(self.build()["ok"])
        self.catalog["mode"] = "keyword"
        self.assertFalse(self.build()["ok"])
        self.catalog.update(mode="lcsc", items=[self.item, self.item])
        self.assertFalse(self.build()["ok"])

    def test_stale_blocked_or_unfinished_plan(self):
        self.task["blockers"] = ["缺少规格"]
        self.assertFalse(self.build()["ok"])
        self.selection["plan_sha256"] = fingerprint(self.plan)
        self.assertFalse(self.build()["ok"])
        self.task["blockers"] = []
        self.plan["tasks"].append(dict(self.task, id="TASK-2"))
        self.task["depends_on"] = ["TASK-2"]
        self.selection["plan_sha256"] = fingerprint(self.plan)
        self.assertFalse(self.build()["ok"])
        self.selection["completed"] = ["TASK-2"]
        self.assertTrue(self.build()["ok"])
        self.brief["notes"].append("变更")
        self.assertFalse(self.build()["ok"])

    def test_duplicate_refs_and_unknown_requirements(self):
        self.selection["parts"].append(dict(self.part))
        self.assertFalse(self.build()["ok"])
        self.selection["parts"].pop()
        self.part["requirement_ids"] = ["REQ-2"]
        self.assertFalse(self.build()["ok"])

    def test_grouping_prices_shortage_and_partial_costs(self):
        self.selection["parts"].append(dict(self.part, refs=["DS2"]))
        self.part["quote"] = dict(source="测试报价单", date="2025-01-01", quantity=4, stock=3, unit_cny="0.13")
        result = self.build()
        self.assertEqual(result["total_cny"], "0.52")
        self.assertEqual(result["items"][0]["quantity"], 4)
        self.assertTrue(any("short by 1" in w for w in result["warnings"]))
        self.selection["parts"].append(dict(self.part, refs=["DS3"], mpn="OTHER", quote=None))
        self.assertIsNone(self.build()["total_cny"])
        self.selection["boards"] = 3
        self.assertFalse(self.build()["ok"])

    def test_csv_locks_output_and_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            supplied, output = Path(tmp) / "指定.csv", Path(tmp) / "初版.csv"
            args = [sys.executable, "-B", str(SKILL / "scripts/bom.py"), "--input", "-",
                    "--provided", str(supplied), "--csv", str(output)]
            self.part["reason"] = "=1+2"
            data = json.dumps(dict(brief=self.brief, plan=self.plan, selection=self.selection)).encode()
            def run(expected):
                proc = subprocess.run(args, input=data, capture_output=True, timeout=10)
                self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
                return json.loads(proc.stderr if expected == 2 else proc.stdout)
            supplied.write_text("位号,型号,数量\nDS1,OTHER,1\n", encoding="utf-8-sig")
            self.assertFalse(run(1)["ok"])
            self.assertFalse(output.exists())
            supplied.write_text("位号,型号,数量\nDS1,TEST-D,2\n", encoding="utf-8")
            self.assertIn("quantity", run(2)["error"])
            supplied.write_text("位号,型号,数量\nDS1,TEST-D,1\n", encoding="utf-8")
            self.assertTrue(run(0)["ok"])
            with output.open(encoding="utf-8-sig", newline="") as handle:
                row = next(csv.DictReader(handle))
                self.assertEqual(row["reason"], "'=1+2")
                self.assertEqual(row["specified_refs"], "DS1")
            self.assertFalse(run(2)["ok"])

    def test_separate_files_and_user_supplied_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.part.update(lcsc="C123", refs=["DS1", "DS2"])
            args = [sys.executable, "-B", str(SKILL / "scripts/bom.py")]
            for name, data in (("requirements", self.brief), ("plan", self.plan),
                               ("selection", self.selection), ("catalog", self.catalog)):
                path = directory / (name + ".json")
                path.write_text(json.dumps(data), encoding="utf-8-sig")
                args.extend(["--" + name, str(path)])
            supplied = directory / "original.csv"
            supplied.write_text('Designator,Manufacturer Part Number,LCSC Part #,Qty\n"DS1,DS2",TEST-D,C123,2\n')
            result = subprocess.run([*args, "--provided", str(supplied)], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            row = json.loads(result.stdout)["items"][0]
            self.assertEqual(row["specified_refs"], ["DS1", "DS2"])
            self.assertEqual(row["quantity"], 4)


if __name__ == "__main__":
    unittest.main()
