"""Regression tests for the design brief and board planning CLIs."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1] / "skills" / "eda-hardware-design"


class PlanningTests(unittest.TestCase):
    def invoke(self, name, data, *args, code=0):
        proc = subprocess.run(
            [sys.executable, "-B", str(SKILL / "scripts" / name), *args],
            input=json.dumps(data, ensure_ascii=False).encode(), capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        return json.loads(proc.stderr if code == 2 else proc.stdout)

    def setUp(self):
        self.brief = json.loads((SKILL / "assets/design-requirements.template.json").read_bytes())
        self.brief.update(goal="验证传感器", notes=["只做一台样机"])
        self.brief["requirements"][0].update(
            category="采样", priority="必须", statement="每秒采样", acceptance="一分钟收到 60 组数据",
        )
        review = self.invoke("requirements_check.py", self.brief, "--requirements", "-")
        self.plan = json.loads((SKILL / "assets/task-plan.template.json").read_bytes())
        self.plan["brief_sha256"] = review["brief_sha256"]
        template = self.plan["tasks"].pop()
        for number, (step, parents) in enumerate([
            ("bom", []), ("pinout", [1]), ("schematic", [2]), ("schematic_check", [3]),
            ("rules", []), ("placement", [4, 5]), ("routing", [6]), ("pcb_check", [7]),
            ("fabrication", [8]),
        ], 1):
            key = f"TASK-{number}"
            self.plan["board_flow"][step] = key
            self.plan["tasks"].append(dict(
                template, id=key, title=step, requirement_ids=["REQ-1"],
                depends_on=[f"TASK-{i}" for i in parents],
                deliverable=step + " 记录", acceptance="核对采样要求",
            ))

    def check(self, code=0):
        bundle = {"brief": self.brief, "plan": self.plan}
        return self.invoke("task_check.py", bundle, "--stdin", code=code)

    def test_version_diff_and_stale_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = Path(tmp) / "需求 v1.json"
            previous.write_text(json.dumps(self.brief, sort_keys=True, indent=2), encoding="utf-8-sig")
            result = self.invoke("task_check.py", self.plan, "--requirements", previous, "--plan", "-")
            self.assertTrue(result["ok"])
            self.brief["notes"].clear()
            self.assertEqual(self.check(1)["source"], "brief_sha256")
            self.brief["requirements"][0]["acceptance"] = "两分钟收到 120 组数据"
            diff = self.invoke("requirements_check.py", self.brief, "--requirements", "-", "--previous", previous)
            self.assertEqual(diff["previous_sha256"], self.plan["brief_sha256"])
            self.assertEqual(diff["changes"], ["notes", "REQ-1.acceptance"])
            self.assertFalse(self.check(1)["waves"])

    def test_open_questions_have_no_fingerprint(self):
        self.brief["open_questions"] = ["采样频率是多少？"]
        result = self.invoke("requirements_check.py", self.brief, "--requirements", "-", code=1)
        self.assertNotIn("brief_sha256", result)
        self.assertEqual(self.check(1)["source"], "requirements")

    def test_missing_or_invalid_fingerprint(self):
        self.plan["brief_sha256"] = ""
        self.assertIn("brief_sha256", self.check(2)["error"])
        del self.plan["brief_sha256"]
        self.assertIn("brief_sha256", self.check(2)["error"])

    def test_changed_requirement_cannot_reuse_old_plan(self):
        self.brief["requirements"][0]["acceptance"] = "两分钟收到 120 组数据"
        self.assertEqual(self.check(1)["source"], "brief_sha256")

    def test_board_dependencies_and_blockers(self):
        tasks = self.plan["tasks"]
        self.assertEqual(self.check()["waves"][0], ["TASK-1", "TASK-5"])
        tasks.append(dict(tasks[5], id="TASK-10", blockers=["需结构图"]))
        tasks[5]["depends_on"] = ["TASK-10"]
        self.assertIn("TASK-9", self.check()["blocked_by"])
        tasks[-1]["depends_on"] = ["TASK-5"]
        self.assertIn("schematic_check", self.check(1)["issues"][0])

    def test_each_board_dependency_is_required(self):
        for task in self.plan["tasks"]:
            original = task["depends_on"]
            for parent in original:
                with self.subTest(task=task["id"], parent=parent):
                    task["depends_on"] = [key for key in original if key != parent]
                    self.assertFalse(self.check(1)["waves"])
            task["depends_on"] = original

    def test_duplicate_missing_and_partial_steps(self):
        flow = self.plan["board_flow"]
        flow["fabrication"] = flow["pcb_check"]
        self.assertFalse(self.check(1)["waves"])
        del flow["fabrication"]
        self.assertIn("fabrication", self.check(2)["error"])
        self.plan.update(board_flow=None, tasks=self.plan["tasks"][:1])
        self.assertEqual(self.check()["waves"], [["TASK-1"]])


if __name__ == "__main__":
    unittest.main()
