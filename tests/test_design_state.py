"""Regression tests for reviewed revisions and read-only EDA preflight."""

from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/eda-hardware-design/scripts"
sys.path.insert(0, str(SCRIPTS))
import bom
import probe
from requirements_check import fingerprint


class RevisionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.brief = {
            "goal": "音频采集板", "notes": [], "open_questions": [],
            "requirements": [{
                "id": "REQ-1", "category": "音频", "priority": "必须",
                "statement": "两颗同型号数字麦克风", "acceptance": "核对型号和输出接口",
                "hardware": [{"role": "mic", "count": 2, "attributes": {"output": "digital"},
                              "same_model": True}],
            }],
        }
        task = {"id": "TASK-1", "title": "选型", "depends_on": [], "requirement_ids": ["REQ-1"],
                "blockers": [], "deliverable": "用料清单", "acceptance": "逐项核对"}
        self.plan = {"brief_sha256": fingerprint(self.brief), "board_flow": None, "tasks": [
            task, dict(task, id="TASK-2", title="复核", depends_on=["TASK-1"])]}
        self.part = {
            "role": "mic", "attributes": {"output": "digital"}, "refs": ["MIC1", "MIC2"],
            "manufacturer": "Example", "mpn": "DM1", "lcsc": None, "package": "LGA",
            "evidence": "模拟手册第 3 页", "reason": "数字接口", "quote": None,
            "requirement_ids": ["REQ-1"],
        }
        self.selection = {"plan_sha256": fingerprint(self.plan), "task_id": "TASK-1",
                          "completed": [], "boards": 2, "specified": {}, "parts": [self.part]}

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def cli(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", SCRIPTS / "design_state.py", "--project",
                            self.root, *args], capture_output=True, encoding="utf-8")
        self.assertEqual(p.returncode, code, p.stderr + p.stdout[:500])
        return json.loads(p.stderr if code == 2 else p.stdout)

    def approve(self):
        review = self.cli("propose", self.write("brief.json", self.brief))
        self.cli("confirm", review["brief_sha256"])
        self.cli("approve", self.write("plan.json", self.plan), fingerprint(self.plan))

    def generate(self, *args, code=0):
        return self.cli("bom", self.write("selection.json", self.selection), *args, code=code)

    def test_change_impact_and_invalidation(self):
        self.approve()
        self.generate()
        for stage in ("pinout", "schematic", "pcb"):
            self.write(stage, {})
            self.cli("record", stage, stage)
        self.brief["requirements"][0].update(statement="四颗模拟麦克风", hardware=[
            {"role": "mic", "count": 4, "attributes": {"output": "analog"}}])
        proposal = self.cli("propose", self.write("new.json", self.brief))
        self.assertEqual(proposal["impact"]["tasks"], ["TASK-1", "TASK-2"])
        self.assertEqual(proposal["impact"]["refs"], ["MIC1", "MIC2"])
        self.assertIn("REQ-1.hardware", proposal["impact"]["changes"])
        self.generate(code=2)
        self.cli("confirm", self.plan["brief_sha256"], code=2)
        self.cli("confirm", proposal["brief_sha256"])
        status = self.cli("status")
        self.assertEqual(list(status["current"]), ["brief"])
        self.assertEqual({e["stage"] for e in status["stale"]},
                         {"brief", "plan", "bom", "pinout", "schematic", "pcb"})
        self.cli("approve", self.root / "plan.json", fingerprint(self.plan), code=1)

    def test_bad_candidate_preserves_current_and_blocks_downstream(self):
        self.approve()
        current = self.generate()
        self.part.update(refs=["MIC1", "MIC2", "MIC3", "MIC4"], attributes={"output": "analog"})
        self.generate(code=1)
        candidate = self.generate("--candidate", "--pending", "接口变更", code=1)
        self.assertIn("digital", str(candidate["issues"]))
        self.assertIn("expected 2, got 4", str(candidate["issues"]))
        status = self.cli("status")
        self.assertEqual(status["current"]["bom"]["revision"], current["revision"])
        self.assertEqual(status["pending"], ["接口变更"])
        self.assertFalse((self.root / status["current"]["candidate"]["path"]).with_suffix(".csv").exists())
        self.cli("record", "pinout", self.write("pins.json", {}), code=2)
        self.assertEqual(self.cli("cancel")["next"], "pinout")

    def test_same_model_and_key_function(self):
        self.part["refs"] = ["MIC1"]
        self.selection["parts"].append(dict(self.part, refs=["MIC2"], mpn="DM2"))
        self.brief["requirements"][0]["hardware"].append(
            {"role": "record_key", "count": 1, "attributes": {"function": "dedicated"}})
        self.plan["brief_sha256"] = fingerprint(self.brief)
        self.selection["plan_sha256"] = fingerprint(self.plan)
        self.selection["parts"].append(dict(self.part, refs=["SW1"], role="record_key",
                                            attributes={"function": "shared"}))
        result = bom.build(self.brief, self.plan, self.selection)
        self.assertIn("same model", str(result["issues"]))
        self.assertIn("dedicated", str(result["issues"]))

    def test_catalog_supplement_and_integrity(self):
        self.approve()
        self.part["lcsc"] = "C123"
        raw = {"mode": "lcsc", "ok": True, "items": [{
            "lcsc": "C123", "manufacturer": "", "mpn": "DM1", "package": "LGA",
            "device_uuid": "dev1", "footprint": "LGA4", "footprint_uuid": "pad1"}]}
        raw["catalog_sha256"] = fingerprint(raw)
        path = self.write("raw.json", raw)
        self.generate("--catalog", path, code=1)
        self.part["sources"] = {"manufacturer": "厂商手册第 1 页"}
        result = self.generate("--catalog", path)
        trace = result["items"][0]["trace"][0]
        self.assertEqual(trace["identity_sources"]["manufacturer"], "厂商手册第 1 页")
        self.assertEqual(trace["identity_sources"]["mpn"], "EDA")
        raw["items"][0]["manufacturer"] = "Example"
        self.assertIn("Catalog changed", str(self.generate("--catalog", self.write("raw.json", raw), code=1)))
        raw["items"][0]["manufacturer"] = "Other"
        del raw["catalog_sha256"]
        raw["catalog_sha256"] = fingerprint(raw)
        self.assertIn("differs", str(self.generate("--catalog", self.write("raw.json", raw), code=1)))

    def test_price_only_preserves_pinout_and_changed_package_invalidates(self):
        self.approve()
        self.part["quote"] = {"source": "示例行 1", "date": "2025-01-01", "quantity": 4,
                              "unit_cny": "2", "stock": 10}
        self.generate()
        self.cli("record", "pinout", self.write("pins.json", {}))
        self.part["quote"]["unit_cny"] = "1"
        candidate = self.generate("--candidate")
        self.assertEqual(candidate["comparison"]["per_board_delta_cny"], "-2")
        result = self.generate()
        self.assertEqual(result["next"], "schematic")
        self.assertEqual(result["comparison"]["delta_cny"], "-4")
        self.part.update(package="LGA2", quote=None)
        result = self.generate()
        self.assertEqual(result["next"], "pinout")
        self.assertIsNone(result["comparison"]["delta_cny"])
        self.assertEqual(result["comparison"]["after"]["priced_lines"], 0)
        self.assertEqual(result["comparison"]["review_pinout_footprint_and_peripherals"], ["MIC1", "MIC2"])

    def test_specified_parts_and_edited_csv(self):
        self.approve()
        self.selection["specified"] = {"MIC1": {"mpn": "DM1"}}
        self.generate()
        self.selection["specified"] = {}
        self.assertIn("omitted", str(self.generate(code=1)))
        current = self.cli("status")["current"]["bom"]
        (self.root / current["path"]).with_suffix(".csv").write_text("manual", encoding="utf-8")
        self.assertIn("modified artifact", self.cli("status", code=2)["error"])

    def test_pending_cannot_be_silently_dropped(self):
        self.approve()
        self.generate("--candidate", "--pending", "复核封装")
        self.assertEqual(self.generate("--candidate")["pending"], ["复核封装"])
        self.generate(code=2)
        result = self.generate("--resolved", "已按封装图复核")
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["resolution"], "已按封装图复核")

    def test_locks_survive_unrelated_requirement_change(self):
        self.approve()
        self.selection["specified"] = {"MIC1": {"mpn": "DM1"}}
        self.generate()
        self.brief["notes"].append("保留安装孔")
        self.plan["brief_sha256"] = fingerprint(self.brief)
        self.approve()
        self.selection.update(specified={}, plan_sha256=fingerprint(self.plan))
        self.assertIn("omitted", str(self.generate(code=1)))
        self.brief["notes"].append("取消 MIC1 指定型号")
        proposal = self.cli("propose", self.write("new.json", self.brief))
        self.cli("confirm", proposal["brief_sha256"], "--release", "MIC1")
        self.assertEqual(self.cli("status")["specified"], {})

    def test_legacy_preview_and_state_integrity(self):
        del self.brief["requirements"][0]["hardware"]
        self.cli("propose", self.write("old.json", self.brief), code=2)
        self.brief["requirements"][0]["hardware"] = []
        self.cli("propose", self.write("brief.json", self.brief))
        (self.root / "design-state.json").unlink()
        self.assertIn("Missing or outdated", self.cli("status", code=2)["error"])
        self.write("design-state.json", {"schema": 1, "revision": 1})
        self.assertIn("differs", self.cli("status", code=2)["error"])


class PreflightTests(unittest.TestCase):
    @patch("probe.time.sleep")
    def test_empty_project_retry_and_block(self, sleep):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "empty.eprj3"
            path.touch()
            stderr = StringIO()
            with patch("probe.find_eda"), patch("probe.probe", return_value={"pages": []}) as read:
                with redirect_stderr(stderr):
                    self.assertEqual(probe.main(["--project", str(path), "--require-schematic"]), 1)
                self.assertEqual(read.call_count, 2)
            self.assertEqual(json.loads(stderr.getvalue())["status"], "blocked")

    @patch("probe.time.sleep")
    def test_retry_on_tree_only(self, sleep):
        ready = {"pages": [{"type": "schematic_page"}]}
        with patch("probe.probe", side_effect=[probe.ProbeError("project tree did not become ready"), ready]):
            self.assertEqual(probe.require_schematic("eda", None, 1), ready)
        with patch("probe.probe", side_effect=probe.ProbeError("Could not close EDA session")) as read:
            with self.assertRaises(probe.ProbeError):
                probe.require_schematic("eda", None, 1)
            self.assertEqual(read.call_count, 1)


if __name__ == "__main__":
    unittest.main()
