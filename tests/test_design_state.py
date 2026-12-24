"""Regression tests for reviewed revisions and read-only EDA preflight."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/eda-hardware-design/scripts"
sys.path.insert(0, str(SCRIPTS))
import bom
import design_state
import erc
import pinout_check
import part_search
import place
import layout as auto_layout
import probe
import schematic
import wire
from requirements_check import fingerprint


class RevisionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.brief = {
            "goal": "音频采集板", "specified": {}, "notes": [], "open_questions": [],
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

    def decide(self, action, digest):
        output = StringIO()
        with patch.object(sys, "argv", ["design_state", "--project", str(self.root), action, digest]), \
                patch("project_review.decision", return_value={"method": "simulated"}) as decision, \
                redirect_stdout(output):
            self.assertEqual(design_state.main(), 0)
        decision.assert_called_once()
        return json.loads(output.getvalue())

    def pins(self):
        status = self.cli("status")
        result = json.loads((self.root / status["current"]["bom"]["path"]).read_text(encoding="utf-8"))
        return {"placement_sha256": result["placement_sha256"], "nets": ["CLK"],
                "devices": [{"ref": "MIC1", "mpn": "DM1", "source": "数据手册表 1",
                             "pads": [{"pad": "1", "resource": "GPIO1",
                                       "functions": ["clock"], "reserved": False}]}],
                "assignments": [{"ref": "MIC1", "pad": "1", "function": "clock",
                                 "net": "CLK", "direction": "in"}]}

    def approve(self):
        review = self.cli("propose", self.write("brief.json", self.brief))
        self.decide("confirm", review["brief_sha256"])
        plan = self.cli("plan", self.write("plan.json", self.plan))
        self.decide("approve", plan["plan_sha256"])

    def generate(self, *args, code=0):
        return self.cli("bom", self.write("selection.json", self.selection), *args, code=code)

    def test_receipt_is_reused_without_opening_another_dialog(self):
        draft = self.cli("propose", self.write("brief.json", self.brief))
        first = self.decide("confirm", draft["brief_sha256"])
        self.assertTrue(first["recorded"])
        self.assertEqual(first["next"], "plan")
        same = self.cli("confirm", draft["brief_sha256"])
        self.assertTrue(same["already_recorded"])
        self.assertEqual(same["revision"], first["revision"])
        plan = self.cli("plan", self.write("plan.json", self.plan))
        result = self.decide("approve", plan["plan_sha256"])
        self.assertEqual(result["next"], "bom")
        again = self.cli("approve", plan["plan_sha256"])
        self.assertEqual(result["decision"], again["decision"])
        self.assertEqual(result["revision"], again["revision"])

    def test_review_decline_and_failed_publication_do_not_advance(self):
        draft = self.cli("propose", self.write("brief.json", self.brief))
        for func, error in (("project_review.decision", ValueError("declined")),
                            ("design_state.os.replace", OSError("save failed"))):
            with patch.object(sys, "argv", ["design_state", "--project", str(self.root),
                                             "confirm", draft["brief_sha256"]]), \
                    patch("project_review.decision", return_value={"method": "simulated"}), \
                    patch(func, side_effect=error), redirect_stderr(StringIO()):
                self.assertEqual(design_state.main(), 2)
            status = self.cli("status")
            self.assertEqual(list(status["current"]), ["proposal"])
            self.assertEqual(status["revision"], draft["revision"])

    def test_review_sections_and_key_states(self):
        item = self.brief["requirements"][0]
        item["hardware"].append({"role": "功能键", "count": 1, "attributes": {}})
        self.cli("propose", self.write("brief.json", self.brief), code=1)
        self.brief["controls"] = [{"role": "功能键", "actions": {
            "待机": {"短按": "启动", "长按": "设置"}, "工作": {"短按": "停止"}}}]
        result = self.cli("propose", self.write("brief.json", self.brief), code=1)
        self.assertIn("长按", str(result["issues"]))
        self.brief["controls"][0]["actions"]["工作"]["长按"] = "禁用"
        draft = self.cli("propose", self.write("brief.json", self.brief))
        text = (self.root / draft["review"]).read_text(encoding="utf-8")
        for label in ("同一型号", "功能键", "长按 → 禁用", "验收"):
            self.assertIn(label, text)
        self.assertNotIn('{"role"', text)

    def test_new_project_never_reuses_old_root(self):
        self.approve()
        self.cli("init", code=2)
        with tempfile.TemporaryDirectory() as parent:
            path = Path(parent) / "new"
            project = design_state.Project(path, new=True)
            self.assertEqual(project.current, {})
            self.assertTrue(path.is_dir())
            self.assertNotIn("specified", project.state)
            with self.assertRaisesRegex(ValueError, "unused"):
                design_state.Project(path, new=True)
        self.assertIn("plan", self.cli("status")["current"])

    def test_source_conflicts_are_deduplicated_with_evidence(self):
        self.approve()
        self.write("a.txt", {})
        row = {"file": "a.txt", "version": "A", "part": "DM1", "page": "1",
               "field": "mode", "value": "X", "kind": "spec"}
        catalog = self.cli("sources", self.write("index.json", [row, dict(
            row, page="2", kind="reference", value="Y")]))
        self.generate("--candidate")
        result = self.cli("status")
        self.assertEqual(result["report"].count(catalog["issues"][0]), 1)
        self.assertEqual(len(result["blockers"]), 1)
        self.assertEqual(len(result["blockers"][0]["evidence"]), 2)
        self.assertEqual(result["blockers"][0]["blocks"], "设计 BOM")
        self.assertIn("参考", result["report"])

    def test_prototype_exception_bound_to_reviewed_source_and_stage(self):
        self.write("a.txt", {})
        row = {"file": "a.txt", "version": "A", "part": "DM1", "page": "1",
               "field": "mode", "value": None}
        index = self.cli("sources", self.write("index.json", [row]))
        self.plan["prototype_checks"] = [{
            "source_sha256": index["source_sha256"], "issue": index["issues"][0],
            "decision": "试制样机保留两种装配", "task_id": "TASK-2",
            "risk": "可能无法进入调试模式", "verification": "测试两种启动顺序并记录结果"}]
        self.selection["plan_sha256"] = fingerprint(self.plan)
        self.approve()
        self.assertEqual(self.cli("status")["blockers"][0]["blocks"], "生产 BOM")
        self.assertIn("prototype_checks", self.generate())
        self.assertIn("Prototype", self.generate("--grade", "production", code=2)["error"])
        self.cli("sources", self.write("index.json", [dict(row, version="B")]))
        self.assertEqual(self.cli("status")["blockers"][0]["blocks"], "设计 BOM")
        self.assertIn("Source issues", self.generate(code=2)["error"])
        self.cli("plan", self.root / "plan.json", code=2)

    def test_interactive_only_and_bound_review(self):
        draft = self.cli("propose", self.write("brief.json", self.brief))
        self.assertIn("Interactive", self.cli("confirm", draft["brief_sha256"], code=2)["error"])
        self.assertNotIn("brief", self.cli("status")["current"])
        self.decide("confirm", draft["brief_sha256"])
        self.cli("approve", fingerprint(self.plan), code=2)
        proposal = self.cli("plan", self.write("plan.json", self.plan))
        md = self.root / proposal["review"]
        text = md.read_text(encoding="utf-8")
        for row in self.plan["tasks"]:
            self.assertIn(row["title"], text)
            self.assertIn(row["id"], text)
        self.plan["tasks"][0]["title"] = "新任务"
        self.cli("approve", fingerprint(self.plan), code=2)
        self.cli("approve", proposal["plan_sha256"], code=2)
        md.write_text("different plan", encoding="utf-8")
        self.assertIn("modified", self.cli("approve", proposal["plan_sha256"], code=2)["error"])

    def test_open_questions_are_archived_and_visible(self):
        self.brief["open_questions"] = ["接口未确认"]
        draft = self.cli("propose", self.write("draft.json", self.brief), code=1)
        self.assertEqual(draft["next"], "clarify")
        self.assertIn("接口未确认", self.cli("status")["report"])
        self.cli("confirm", fingerprint(self.brief), code=2)
        self.brief["open_questions"] = []
        updated = self.cli("propose", self.write("new.json", self.brief))
        self.assertEqual(updated["impact"]["previous_questions"], ["接口未确认"])
        self.assertIn("open_questions", updated["impact"]["draft_changes"])

    def test_brief_locks_apply_to_first_candidate(self):
        self.brief["specified"] = {"MIC1": {"mpn": "DM1"}}
        self.plan["brief_sha256"] = fingerprint(self.brief)
        self.selection["plan_sha256"] = fingerprint(self.plan)
        self.approve()
        self.part["mpn"] = "OTHER"
        self.assertIn("specified", str(self.generate("--candidate", code=1)))
        self.part["mpn"] = "DM1"
        self.assertIn("MIC1", self.generate("--candidate")["specified"])

    def test_candidate_cannot_drop_first_specified_part(self):
        self.approve()
        self.selection["specified"] = {"MIC1": {"mpn": "DM1"}}
        self.generate("--candidate")
        self.selection["specified"] = {}
        self.part["mpn"] = "OTHER"
        self.assertIn("omitted", str(self.generate("--candidate", code=1)))
        self.cli("cancel")
        self.generate(code=1)

    def test_evidence_and_progress(self):
        self.plan["tasks"][1]["depends_on"] = []
        self.plan["tasks"][0]["depends_on"] = ["TASK-2"]
        self.selection.update(plan_sha256=fingerprint(self.plan), completed=["TASK-2"])
        self.approve()
        self.generate(code=2)
        self.cli("complete", "TASK-2", self.write("review.json", {"checked": True}))
        self.generate("--candidate")
        self.cli("record", "pinout", self.write("free.md", {}), code=2)
        status = self.cli("status")
        self.assertEqual(status["completed"], ["TASK-2"])
        self.assertIn("TASK-1 · 选型 · 未完成", status["report"])
        self.assertEqual((self.root / status["progress"]).read_text(encoding="utf-8"), status["report"])
        self.generate()
        self.cli("record", "pinout", self.root / "free.md", code=2)

    def test_source_conflict_blocks_publication(self):
        self.approve()
        self.write("spec.txt", {"voltage": "3.3"})
        row = {"file": "spec.txt", "part": "DM1", "page": "1", "version": "A",
               "field": "voltage", "value": "3.3"}
        index = [row, dict(row, page="2", value="5"), dict(row, field="timing", value=None)]
        result = self.cli("sources", self.write("sources.json", index))
        self.assertEqual(len(result["issues"]), 2)
        self.assertEqual(len(self.generate("--candidate")["pending"]), 2)
        self.generate("--resolved", "缺少证据", code=2)
        self.cli("sources", self.write("sources.json", [row]), code=2)
        self.cli("sources", self.root / "sources.json", "--resolved", "已核对修订版")
        self.generate()
        self.write("spec.txt", {})
        self.cli("status", code=2)

    def test_pinout_conflicts_and_scope(self):
        self.approve()
        result = self.generate()
        data = self.pins()
        self.assertTrue(pinout_check.check_pinout(result, data)["ok"])
        data["assignments"].append(dict(data["assignments"][0], pad="2", direction="out"))
        data["assignments"][0]["direction"] = "out"
        data["devices"][0]["pads"].append(dict(data["devices"][0]["pads"][0], pad="2", reserved=True))
        data["nets"].append("DATA")
        data["placement_sha256"] = "stale"
        issues = self.cli("record", "pinout", self.write("bad.json", data), code=1)["issues"]
        for keyword in ("duplicate", "reserved", "DATA", "different BOM", "drivers"):
            self.assertIn(keyword, str(issues))
        self.assertNotIn("pinout", self.cli("status")["current"])

    def init_cli(self, code=0):
        out = StringIO()
        args = ["--project", str(self.root), "--name", "双页测试", "--page", "电源", "--page", "MCU"]
        if os.environ.get("WISHBOARD_TEST_EDA") == "1":
            args.extend(["--timeout", "150"])
        with redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(schematic.main(args), code, out.getvalue())
        return json.loads(out.getvalue())

    def test_init_requires_reviewed_current_board(self):
        with patch("probe.find_eda") as executable:
            self.init_cli(code=2)
            self.board_to_pinout()
            self.generate("--candidate")
            self.assertIn("review_candidate", self.init_cli(code=2)["error"])
            self.cli("cancel")
            self.write(self.cli("status")["current"]["pinout"]["path"], {})
            self.assertIn("modified", self.init_cli(code=2)["error"])
            executable.assert_not_called()

    def test_init_blocks_online_and_never_repeats_failed_write(self):
        self.board_to_pinout()
        with patch("probe.find_eda", return_value="eda"), \
                patch("probe.run_cli", side_effect=[{"mode": "ONLINE"}, {"mode": "HALF_OFFLINE"}]), \
                patch("probe.invoke_headless", side_effect=probe.ProbeError("timeout")) as write:
            self.assertNotIn("directory", self.init_cli(code=1))
            failure = self.init_cli(code=1)
            self.assertTrue(Path(failure["directory"]).is_dir())
            self.init_cli(code=2)
            write.assert_called_once()
            self.assertEqual(self.cli("status")["next"], "schematic")

    def test_failed_page_validation_leaves_no_receipt(self):
        self.board_to_pinout()

        def create(exe, code, params, timeout, file):
            for name in params["names"]:
                self.write(Path(file).parent / (name + ".esch2"), {"blank": True})

        with patch("probe.find_eda", return_value="eda"), patch("probe.invoke_headless", side_effect=create), \
                patch("probe.require_schematic"), patch("schematic.verify_pages"), \
                patch("probe.run_cli", side_effect=[{"mode": "HALF_OFFLINE"}, {"ok": True}, {"ok": False}]):
            failure = self.init_cli(code=1)
        folder = Path(failure["directory"])
        self.assertIn("format validation", failure["error"])
        self.assertFalse((folder / "wishboard-init.json").exists())
        self.assertEqual(len(list(folder.glob("*.esch2"))), 2)
        self.assertIn("Missing initialization", self.cli(
            "record", "schematic", next(folder.glob("*.eprj3")), code=2)["error"])

    def test_stale_initialized_folder_cannot_be_registered(self):
        self.board_to_pinout()
        (self.root / "eda-r0001").mkdir()
        path = self.write("eda-r0001/test.eprj3", {})
        failure = self.cli("record", "schematic", path, code=2)
        self.assertIn("different pinout revision", failure["error"])
        self.assertEqual(self.cli("status")["next"], "schematic")

    def test_init_and_registration_bind_real_page_files(self):
        self.board_to_pinout()

        def create(exe, code, params, timeout, file):
            for name in params["names"]:
                self.write(Path(file).parent / (name + ".esch2"), {"blank": True})
            return {"ids": ["a", "b"], "board": "B", "schematic": "S"}

        def read(exe, path, timeout):
            return {"ok": True, "version": "4.1.128",
                    "project": {"uuid": probe.project_uuid(path), "name": path.stem},
                    "pages": [{"type": "schematic_page", "uuid": uuid, "name": name,
                               "board": "B", "schematic": "S"} for uuid, name in zip("ab", ["电源", "mcu"])]}

        with patch("probe.find_eda", return_value="eda"), patch("probe.invoke_headless", side_effect=create), \
                patch("probe.require_schematic", side_effect=read), \
                patch("probe.run_cli", side_effect=[{"mode": "OFFLINE"}, {"ok": True}, {"ok": True}]) as cli:
            result = self.init_cli()
            self.assertEqual(cli.call_count, 3)
            self.init_cli(code=2)
        path = self.root / result["path"]
        self.assertFalse(result["schematic_complete"])
        self.assertEqual(self.cli("status")["next"], "schematic")
        self.assertIn("blank", self.cli("record", "schematic", path, code=2)["error"])
        for name in result["blank_files"]:
            self.write(path.parent / name, {"edited": True})
        self.cli("record", "schematic", path)
        self.write(path.parent / name, {"later": True})
        self.assertIn("modified", self.cli("status", code=2)["error"])

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in desktop EDA test")
    def test_desktop_schematic(self):
        self.board_to_pinout()
        result = self.init_cli()
        self.assertEqual(len(result["blank_files"]), 2)
        self.assertEqual(self.cli("status")["next"], "schematic")
        self.init_cli(code=2)
        self.assertIn("blank", self.cli("record", "schematic", result["path"], code=2)["error"])

    def test_schematic_names(self):
        for name in ("../outside", "bad\\name", "a.", " ", "CON", "NUL.txt", "A:B"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                schematic.validate_names(name, ["ok"])
            with self.subTest(page=name), self.assertRaises(ValueError):
                schematic.validate_names("ok", [name])
        with self.assertRaises(ValueError):
            schematic.validate_names("测试", ["MCU", "mcu"])

    def test_schematic_readback_must_match(self):
        path = self.root / "test.eprj3"
        created = {"ids": ["a"], "board": "B", "schematic": "S"}
        page = {"type": "schematic_page", "uuid": "a", "board": "B", "schematic": "S", "name": "VCC"}
        result = {"pages": [page], "project": {"name": path.stem, "uuid": probe.project_uuid(path)}}
        schematic.verify_pages(result, path, ["vcc"], created)
        for pages in ([], [page, page], *([dict(page, **{k: "other"})] for k in page)):
            with self.subTest(pages=pages), self.assertRaises(probe.ProbeError):
                schematic.verify_pages(dict(result, pages=pages), path, ["vcc"], created)
        result["project"]["uuid"] = "other"
        with self.assertRaises(probe.ProbeError):
            schematic.verify_pages(result, path, ["vcc"], created)

    def desktop_capacitors(self, refs):
        params = {"queries": ["C1523"], "exact": True, "limit": 5}
        raw = probe.invoke_headless(probe.find_eda(None), part_search.SEARCH, params, 60)
        catalog = part_search.catalog(raw, params["queries"], True)
        catalog["catalog_sha256"] = fingerprint(catalog)
        part, = catalog["items"]
        self.brief["goal"] = "双页放置测试"
        self.brief["requirements"][0].update(category="测试", statement="同型号电容",
            acceptance="复核位号和引脚", hardware=[{"role": "cap", "count": len(refs), "attributes": {}}])
        self.plan["brief_sha256"] = fingerprint(self.brief)
        self.part.update({key: part[key] for key in bom.IDENTITY})
        self.part.update(role="cap", attributes={}, refs=refs, reason="双页验证")
        self.approve_board()
        checks = {key: {"refs": [], "evidence": "模拟测试", "missing": []}
                  for key in ("power", "peripherals", "protection", "connectors", "assembly")}
        self.generate("--coverage", self.write("coverage.json", checks),
                      "--catalog", self.write("catalog.json", catalog))
        pins = self.pins()
        pins["nets"] = [f"N{i}" for i in range(len(refs) // 2)]
        pins["devices"], pins["assignments"] = [], []
        for i, ref in enumerate(refs):
            pad = "1" if i % 2 and i != 3 else "2"
            pins["devices"].append(dict(ref=ref, mpn=part["mpn"], source="模拟引脚表",
                                        pads=[dict(pad=pad, resource=pad, functions=["cap"], reserved=False)]))
            pins["assignments"].append(dict(ref=ref, pad=pad, net=pins["nets"][i//2],
                                            function="cap", direction="passive"))
        self.cli("record", "pinout", self.write("pinout.json", pins))
        return pins, self.init_cli()

    def desktop_layout(self):
        refs = ["C17", "C18", "C19", "C20"]
        self.desktop_capacitors(refs)
        rules = self.write("rules.json", {
            "groups": [{"page": "电源", "refs": refs[:2], "bounds": [300, 350, 860, 630]},
                       {"page": "MCU", "refs": refs[2:]}],
            "keepouts": [{"page": "MCU", "bounds": [70, 240, 180, 340]}]})
        args = ["--project", str(self.root)]
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(auto_layout.main(args + ["--rules", str(rules), "--output", "auto.json"]),
                             0, output.getvalue())
        planned = json.loads(output.getvalue())
        self.assertEqual(planned["page_counts"], {"电源": 2, "MCU": 2})
        self.assertEqual(planned["cross_page_nets"], [])
        self.assertFalse(list(self.root.glob("placed-r*")))
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(place.main(args + ["--layout", str(self.root / "auto.json")]), 0, out.getvalue())
        placed = json.loads(out.getvalue())
        self.assertEqual(placed["layout_rules"], design_state.load(rules))
        rows = placed["components"]
        for row in planned["components"]:
            actual = rows[row["ref"]]
            self.assertEqual((actual["x"], actual["y"]), (row["x"], row["y"]))
        self.assertEqual(rows["C20"]["rotation"], 180)
        for a, b in (refs[:2], refs[2:]):
            pin_a = next(p for p in rows[a]["pins"] if p["number"] == "2")
            pin_b = next(p for p in rows[b]["pins"] if p["number"] == ("2" if b == "C20" else "1"))
            self.assertEqual(pin_a["y"], pin_b["y"])
            self.assertLess(pin_a["x"], pin_b["x"])
        self.assertEqual(self.cli("status")["next"], "schematic")

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in EDA automatic layout")
    def test_desktop_layout(self):
        self.desktop_layout()

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in EDA schematic wiring")
    def test_desktop_wiring(self):
        self.desktop_wiring(nc=True)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in EDA strict ERC")
    def test_desktop_erc(self):
        self.desktop_wiring(nc=False)

    def desktop_wiring(self, nc):
        self.desktop_layout()

        def pin(ref, number):
            return {"ref": ref, "pin": str(number)}

        spec = {"components": ["C17", "C18", "C19", "C20"], "nets": {
            "N0": [pin("C17", 2), pin("C18", 1)], "N1": [pin("C19", 2), pin("C20", 2)],
            "LINK": [pin("C17", 1), pin("C19", 1)]}, "nc": [pin("C18", 2), pin("C20", 1)]}
        if not nc:
            spec["nets"]["RETURN"] = spec["nc"]
            spec["nc"] = []
        args = ["--project", str(self.root), "--connections", str(self.write("nets.json", spec)),
                "--timeout", "150"]
        original = {p: design_state.checksum(p) for p in self.root.glob("placed-r*/**/*.esch2")}
        if nc:
            # A completely unwired control must still flag both declared and unintended floats.
            placed = next(self.root.glob("placed-r*/*.eprj3"))
            # Even opening the editor for a read can rewrite a page. Keep the placement receipt valid.
            source = shutil.copytree(placed.parent, self.root / "unwired-control") / placed.name
            pages = design_state.load(next(self.root.glob("eda-r*/wishboard-init.json")))["pages"]
            groups = [{"page": p["uuid"], "name": p["name"]} for p in pages if p["type"] == "schematic_page"]
            params = dict(groups=groups, projectId=probe.project_uuid(source.resolve()), timeout=55000)
            response = probe.invoke_headless(probe.find_eda(None), erc.CHECK, params, 60, source.resolve().as_posix())
            control = erc.evaluate(response, {g["page"]: g["name"] for g in groups}, spec,
                                   design_state.Project(self.root).read("pinout"))
            self.assertFalse(control["strict_passed"])
            self.assertEqual(control["status"], "failed")
            self.assertEqual(control["matched_nc"], spec["nc"])
            self.assertTrue(control["comparison"]["differences"])
        preview = StringIO()
        with redirect_stdout(preview), redirect_stderr(preview):
            self.assertEqual(wire.main(args + ["--plan-only"]), 0, preview.getvalue())
        planned = json.loads(preview.getvalue())
        markers = planned["nc_markers"]
        self.assertEqual(set(planned["labels"]), set(planned["routes"]))
        for page, labels in planned["labels"].items():
            self.assertCountEqual([row["owner"] for row in labels if row["kind"] == "net"],
                                  [row["net"] for row in planned["routes"][page]])
            self.assertEqual(sum(row["key"] == "Designator" for row in labels), 2)
            self.assertEqual(sum(row["value"] == "={Value}" for row in labels), 2)
        self.assertCountEqual([dict(ref=m["ref"], pin=m["pin"]) for m in markers], spec["nc"])
        self.assertFalse(list(self.root.glob("wired-r*")))
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            self.assertEqual(wire.main(args), 0, out.getvalue())
        result = json.loads(out.getvalue())
        self.assertTrue(original)
        self.assertTrue(all(design_state.checksum(p) == digest for p, digest in original.items()))
        self.assertEqual(self.cli("status")["next"], "schematic")
        self.assertEqual(result["comparison"]["differences"], [])
        self.assertEqual(result["labels"], planned["labels"])
        self.assertCountEqual(markers, [{k: v for k, v in m.items() if k != "pin_id"}
                                        for m in result["nc_markers"]])
        self.assertEqual(len({m["page"] for m in markers}), len(spec["nc"]))
        path = self.root / result["path"]
        _, actual = wire.netlist_check.parse_netlist(design_state.load(path.parent / "verified.enet"))
        self.assertEqual(actual, wire.netlist_check.parse_requirements(spec)[2])
        with redirect_stderr(StringIO()):
            self.assertEqual(wire.main(args), 2)
        self.assertEqual(self.cli("record", "schematic", path)["next"], "erc")
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(erc.main(["--project", str(self.root)]), 0, output.getvalue())
        report = json.loads(output.getvalue())
        self.assertEqual(report["status"], "passed", report)
        self.assertTrue(report["strict_passed"])
        self.assertEqual(report["violations"], [])
        self.assertEqual(len(report["pages"]), 2)
        self.assertEqual(self.cli("status")["current"]["erc"]["sha256"], report["sha256"])
        self.write(path.parent / "verified.enet", {})
        self.assertIn("modified", self.cli("status", code=2)["error"])

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in EDA system library test")
    def test_desktop_placement(self):
        pins, init = self.desktop_capacitors(["C17", "C18"])
        layout = {"placement_sha256": pins["placement_sha256"], "components": [
            {"ref": ref, "page": page, "x": 300, "y": 500, "rotation": angle, "mirror": mirror}
            for ref, page, angle, mirror in [("C17", "电源", 0, False), ("C18", "MCU", 90, True)]]}
        args = ["--project", str(self.root), "--layout", str(self.write("layout.json", layout))]
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(place.main(args), 0, output.getvalue())
        result = json.loads(output.getvalue())
        self.assertEqual(set(result["components"]), {"C17", "C18"})
        self.assertEqual(len(result["components"]["C18"]["pins"]), 2)
        self.assertFalse(result["schematic_complete"])
        self.assertEqual(self.cli("status")["next"], "schematic")
        self.assertIn("placement-only", self.cli("record", "schematic", result["path"], code=2)["error"])
        self.assertIn("blank", self.cli("record", "schematic", init["path"], code=2)["error"])
        with redirect_stderr(StringIO()):
            self.assertEqual(place.main(args), 2)

    def approve_board(self):
        stages = ["bom", "pinout", "schematic", "schematic_check", "rules",
                  "placement", "routing", "pcb_check", "fabrication"]
        flow = dict(zip(stages, (f"TASK-{i}" for i in range(1, 10))))
        self.plan["board_flow"] = flow
        template = self.plan["tasks"][0]
        self.plan["tasks"] = [dict(template, id=flow[stage], title=stage,
                                  depends_on=[flow[stages[i-1]]] if i else [])
                              for i, stage in enumerate(stages)]
        self.selection["plan_sha256"] = fingerprint(self.plan)
        self.approve()

    def board_to_pinout(self):
        self.approve_board()
        self.generate(code=2)
        self.cli("complete", "TASK-1", self.write("note.md", {}), code=2)
        core = self.generate("--candidate")
        self.assertEqual(core["grade"], "core")
        self.generate("--grade", "core", code=2)
        checks = {k: {"refs": [], "evidence": "模拟资料，不涉及", "missing": []}
                  for k in ("power", "peripherals", "protection", "connectors", "assembly")}
        checks["peripherals"]["missing"] = ["补偏置"]
        self.generate("--coverage", self.write("groups.json", checks), code=2)
        checks["peripherals"]["missing"] = []
        coverage = self.write("groups.json", checks)
        self.assertEqual(self.generate("--coverage", coverage)["grade"], "design")
        self.cli("record", "pinout", self.write("pins.json", self.pins()))
        return coverage

    def test_erc_archive_review_and_invalidation(self):
        coverage = self.board_to_pinout()
        rev = self.cli("status")["current"]["pinout"]["revision"]
        folder = self.root / f"wired-r{rev:04d}"
        folder.mkdir()
        path = self.write(folder / "check.eprj3", {})
        page = self.write(folder / "A.esch2", {})
        pins = [{"ref": ref, "pin": "1"} for ref in self.part["refs"]]
        nc = [{"ref": "MIC1", "pin": "2"}]
        spec = self.write(folder / "connections.json", {"components": self.part["refs"],
                          "nets": {"CLK": pins}, "nc": nc})
        devices = {ref: {"props": {"Designator": ref}, "pinInfoMap": {
            "1": {"number": "1", "net": "CLK"}}} for ref in self.part["refs"]}
        devices["MIC1"]["pinInfoMap"]["2"] = {"number": "2", "net": ""}
        export = self.write(folder / "verified.enet", {"version": "2.0.0", "components": devices})
        self.write(folder / "wishboard-wiring.json", {
            "path": path.relative_to(self.root).as_posix(), "pinout_revision": rev,
            "status": "wiring_verified", "comparison": {"ok": True},
            "wired_files": {page.name: design_state.checksum(page)},
            "checksums": {p.name: design_state.checksum(p) for p in (spec, export, path)}})
        self.assertEqual(self.cli("record", "schematic", path)["next"], "erc")
        self.generate("--grade", "schematic", "--coverage", coverage, "--connections", spec,
                      "--netlist", export)
        review = self.write("manual.json", {})
        self.cli("complete", "TASK-4", review, code=2)
        item = {"primitiveId": "p", "sheet": "A", "designator": "MIC1", "name": "2"}
        row = {"type": "warn", "rule": "CHECKFLOATPIN", "primitives": [item]}

        def check(rule):
            data = {"rows": [rule], "passed": False, "netlist": export.read_text("utf-8")}
            tree = {"version": "test", "pages": [{"uuid": "A", "name": "A", "type": "schematic_page"}]}
            out = StringIO()
            with patch.object(probe, "find_eda"), patch.object(probe, "require_schematic", return_value=tree), \
                    patch.object(probe, "invoke_headless", return_value=data) as invoke, \
                    redirect_stdout(out), redirect_stderr(out):
                self.assertEqual(erc.main(["--project", str(self.root)]), 1, out.getvalue())
            self.assertFalse(Path(invoke.call_args.args[-1]).exists())
            return json.loads(out.getvalue())

        failed = check(dict(row, type="error"))
        self.assertEqual(failed["next"], "review_erc")
        self.cli("complete", "TASK-4", review, code=2)
        result = check(row)
        self.assertEqual(result["next"], "review_nc")
        self.assertIn("MIC1.2", self.cli("status")["report"])
        evidence = {"erc_sha256": result["sha256"], "reviewed_nc": nc, "review": "模拟核对"}
        for bad in (dict(erc_sha256=failed["sha256"]), dict(reviewed_nc=[]), dict(review=" ")):
            self.cli("complete", "TASK-4", self.write(review, {**evidence, **bad}), code=2)
        self.cli("complete", "TASK-4", self.write(review, evidence))
        status = self.cli("status")
        self.assertNotIn("MIC1.2", status["report"])
        self.assertIn("已登记 NC 人工复核", status["report"])
        extra = self.write(folder / "B.esch2", {})
        self.assertIn("pages changed", self.cli("status", code=2)["error"])
        extra.unlink()
        self.generate("--grade", "design", "--coverage", coverage)
        state = self.cli("status")
        self.assertNotIn("erc", state["current"])
        self.assertNotIn("TASK-4", state["completed"])
        self.assertEqual(sum(row["stage"] == "erc" for row in state["stale"]), 2)

    def test_grade_coverage_and_netlist(self):
        coverage = self.board_to_pinout()
        self.cli("record", "schematic", self.write("a.esch2", {"review": "example"}))
        net = {"version": "2.0.0", "components": {
            ref: {"props": {"Designator": ref}, "pinInfoMap": {"1": {"number": "1", "net": "CLK"}}}
            for ref in self.part["refs"]}}
        requirements = {"components": self.part["refs"], "nc": [],
                        "nets": {"CLK": [{"ref": ref, "pin": "1"} for ref in self.part["refs"]]}}
        flags = ["--coverage", coverage, "--connections", self.write("nets.json", requirements),
                 "--netlist", self.write("board.enet", net)]
        self.cli("complete", "TASK-4", self.write("review.md", {}), code=2)
        result = self.generate("--grade", "schematic", *flags)
        self.assertTrue(result["coverage"]["checked_against_netlist"])
        self.generate("--grade", "production", *flags, code=2)
        self.cli("record", "pcb", self.write("a.epcb2", {"review": "example"}), code=2)
        for n in range(4, 9):
            self.cli("complete", f"TASK-{n}", self.write(f"review-{n}.json", {"checked": n}))
        self.cli("record", "pcb", self.root / "a.epcb2")
        self.cli("complete", "TASK-9", self.write("package.txt", {}), code=2)
        self.assertEqual(self.generate("--grade", "production", *flags)["grade"], "production")
        self.cli("complete", "TASK-9", self.root / "package.txt")
        self.assertEqual(len(self.cli("status")["completed"]), 9)
        net["components"]["MIC1"]["pinInfoMap"]["1"]["net"] = "WRONG"
        self.write("board.enet", net)
        self.generate("--grade", "production", *flags, code=2)
        self.generate("--coverage", coverage)
        state = self.cli("status")
        self.assertEqual(state["completed"], ["TASK-1", "TASK-2"])
        self.assertNotIn("pcb", state["current"])
        self.assertNotIn("schematic", state["current"])

    def test_legacy_project_needs_new_review(self):
        self.approve()
        self.selection["specified"] = {"MIC1": {"mpn": "DM1"}}
        self.generate("--candidate")
        state = json.loads((self.root / "design-state.json").read_text(encoding="utf-8"))
        for key in ("brief", "plan"):
            del state["current"][key]["decision"]
        del state["specified"]
        self.write("design-state.json", state)
        self.write(f".wishboard/r{state['revision']:04d}/design-state.json", state)
        status = self.cli("status")
        self.assertEqual(status["next"], "review_legacy")
        self.assertEqual(status["completed"], [])
        self.assertIn("MIC1", status["specified"])
        self.generate(code=2)
        self.approve()
        self.selection["specified"] = {}
        self.generate("--candidate", code=1)

    def test_project_root_and_report_integrity(self):
        self.approve()
        status = self.cli("status")
        sub = self.root / "nested"
        sub.mkdir()
        with self.assertRaisesRegex(ValueError, "nested"):
            design_state.Project(sub)
        self.write(status["progress"], {})
        self.assertIn("progress report", self.cli("status", code=2)["error"])

    def test_change_impact_and_invalidation(self):
        self.approve()
        self.generate()
        self.cli("record", "pinout", self.write("pins.json", self.pins()))
        for stage, ext in (("schematic", ".esch2"), ("pcb", ".epcb2")):
            self.cli("record", stage, self.write(stage + ext, {}))
        self.brief["requirements"][0].update(statement="四颗模拟麦克风", hardware=[
            {"role": "mic", "count": 4, "attributes": {"output": "analog"}}])
        proposal = self.cli("propose", self.write("new.json", self.brief))
        self.assertEqual(proposal["impact"]["tasks"], ["TASK-1", "TASK-2"])
        self.assertEqual(proposal["impact"]["refs"], ["MIC1", "MIC2"])
        self.assertIn("REQ-1.hardware", proposal["impact"]["changes"])
        self.generate(code=2)
        self.cli("confirm", self.plan["brief_sha256"], code=2)
        self.decide("confirm", proposal["brief_sha256"])
        status = self.cli("status")
        self.assertEqual(list(status["current"]), ["brief"])
        self.assertEqual({e["stage"] for e in status["stale"]},
                         {"brief", "plan", "bom", "pinout", "schematic", "pcb"})
        self.cli("plan", self.root / "plan.json", code=1)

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
        self.cli("record", "pinout", self.write("pins.json", self.pins()))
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
        proposal = self.cli("propose", self.write("new.json", self.brief), "--release", "MIC1")
        self.decide("confirm", proposal["brief_sha256"])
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
