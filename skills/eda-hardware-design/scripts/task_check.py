#!/usr/bin/env python3
"""Check hardware task coverage and dependencies before user approval."""

import argparse
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
import re
import sys

from requirements_check import check_brief, check_fields, check_text, fingerprint, read_json


TASK_FIELDS = {
    "id", "title", "requirement_ids", "depends_on", "deliverable", "acceptance", "blockers",
}
BOARD_STEPS = {
    "bom": (),
    "pinout": ("bom",),
    "schematic": ("pinout",),
    "schematic_check": ("schematic",),
    "rules": (),
    "placement": ("schematic_check", "rules"),
    "routing": ("placement",),
    "pcb_check": ("routing",),
    "fabrication": ("pcb_check",),
}


def check_board_flow(flow, graph, order, issues):
    if flow is None:
        return
    check_fields(flow, BOARD_STEPS.keys(), "board_flow")
    for step, key in flow.items():
        if not isinstance(key, str):
            raise ValueError(f"board_flow.{step} must be a task ID")
        if key not in graph:
            issues.append(f"board_flow.{step} references unknown task {key!r}")
    milestones = set(flow.values())
    if len(milestones) != len(flow):
        issues.append("Use a separate task for each board_flow step")
    if issues:
        return

    # Track only board milestones, even across intermediate or blocked tasks.
    upstream = {}
    for key in order:
        upstream[key] = set()
        for parent in graph[key]:
            upstream[key].update(upstream[parent])
            if parent in milestones:
                upstream[key].add(parent)
    for step, parents in BOARD_STEPS.items():
        for parent in parents:
            if flow[parent] not in upstream[flow[step]]:
                issues.append(f"{step} ({flow[step]}) must depend on {parent} ({flow[parent]})")


def check_task(task, index, issues):
    location = f"tasks[{index}]"
    check_fields(task, TASK_FIELDS, location)
    if not isinstance(task["id"], str) or not re.fullmatch(r"TASK-[1-9][0-9]*", task["id"]):
        raise ValueError(f"{location}.id must use the form TASK-1, TASK-2, ...")
    for field in ("title", "deliverable", "acceptance"):
        check_text(task[field], f"{location}.{field}", issues)
    for field in ("requirement_ids", "depends_on", "blockers"):
        values = task[field]
        if not isinstance(values, list):
            raise ValueError(f"{location}.{field} must be a JSON array")
        for pos, value in enumerate(values):
            check_text(value, f"{location}.{field}[{pos}]", issues)
        if len(values) != len(set(values)):
            issues.append(f"{location}.{field} has duplicate entries")
    if not task["requirement_ids"]:
        issues.append(f"{location} must reference at least one requirement")


def schedule(tasks, graph, order):
    levels = {}
    waves = []
    blocked_by = {}
    for key in order:
        reasons = {f"{key}: {reason}" for reason in tasks[key]["blockers"]}
        for parent in graph[key]:
            reasons.update(blocked_by.get(parent, []))
        if reasons:
            blocked_by[key] = sorted(reasons)
            continue

        level = max((levels[parent] + 1 for parent in graph[key]), default=0)
        levels[key] = level
        if level == len(waves):
            waves.append([])
        waves[level].append(key)
    return waves, blocked_by


def check_plan(brief, plan):
    review = check_brief(brief)
    if not review["ok"]:
        return {**review, "source": "requirements"}

    check_fields(plan, {"brief_sha256", "board_flow", "tasks"}, "Task plan", {"prototype_checks"})
    digest = plan["brief_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("brief_sha256 must be the 64 lowercase hex digits from the confirmed brief")
    if digest != review["brief_sha256"]:
        return {
            "ok": False,
            "source": "brief_sha256",
            "issues": ["Brief differs from the plan. Restore the confirmed JSON or review and confirm the changes."],
            "waves": [],
            "blocked_by": {},
        }
    if not isinstance(plan["tasks"], list):
        raise ValueError("tasks must be a JSON array")
    issues = []
    if not plan["tasks"]:
        issues.append("Include at least one task")

    requirements = {item["id"]: item["priority"] for item in brief["requirements"]}
    tasks = {}
    covered = set()
    for index, task in enumerate(plan["tasks"]):
        check_task(task, index, issues)
        key = task["id"]
        if key in tasks:
            issues.append(f"Duplicate task ID {key}")
        tasks[key] = task
        for ref in task["requirement_ids"]:
            if ref not in requirements:
                issues.append(f"{key} references unknown requirement {ref!r}")
            covered.add(ref)

    for key, task in tasks.items():
        for parent in task["depends_on"]:
            if parent not in tasks:
                issues.append(f"{key} depends on unknown task {parent!r}")

    checks = plan.get("prototype_checks", [])
    if not isinstance(checks, list):
        raise ValueError("prototype_checks must be an array")
    seen = set()
    for row in checks:
        keys = {"source_sha256", "issue", "task_id", "decision", "risk", "verification"}
        check_fields(row, keys, "prototype_checks")
        for key in sorted(keys):
            check_text(row[key], f"prototype_checks.{key}", issues)
        if not re.fullmatch(r"[a-f0-9]{64}", row["source_sha256"]):
            issues.append("Invalid prototype source digest")
        if row["task_id"] not in tasks or row["issue"] in seen:
            issues.append("Unknown prototype verification task or duplicate issue")
        seen.add(row["issue"])

    omitted_preferences = []
    for ref, priority in requirements.items():
        if ref not in covered:
            if priority == "必须":
                issues.append(f"Missing required coverage for {ref}")
            else:
                omitted_preferences.append(ref)

    waves, blocked_by = [], {}
    if not issues:
        graph = {key: task["depends_on"] for key, task in tasks.items()}
        try:
            order = list(TopologicalSorter(graph).static_order())
            check_board_flow(plan["board_flow"], graph, order, issues)
            if not issues:
                waves, blocked_by = schedule(tasks, graph, order)
        except CycleError as exc:
            issues.append("Dependency cycle: " + " -> ".join(exc.args[1]))

    return {
        "ok": not issues,
        "brief_sha256": digest,
        "plan_sha256": fingerprint(plan) if not issues else None,
        "issues": issues,
        "omitted_preferences": omitted_preferences,
        "waves": waves,
        "blocked_by": blocked_by,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Exit 0: ready for review, 1: unresolved issues, 2: invalid input.",
    )
    parser.add_argument("--requirements", type=Path, help="Confirmed design brief JSON file.")
    parser.add_argument("--plan", type=Path, help="Task plan JSON file, or - for UTF-8 stdin.")
    parser.add_argument(
        "--stdin", action="store_true",
        help="Read one UTF-8 JSON object containing brief and plan from stdin.",
    )
    args = parser.parse_args(argv)
    if args.stdin:
        if args.requirements or args.plan:
            parser.error("Use --stdin alone or supply both file paths")
    elif not args.requirements or not args.plan:
        parser.error("Supply --requirements and --plan together, or use --stdin")

    try:
        if args.stdin:
            bundle = read_json(sys.stdin.buffer.read(), "stdin")
            check_fields(bundle, {"brief", "plan"}, "Input")
            brief, plan = bundle["brief"], bundle["plan"]
        else:
            brief = read_json(args.requirements.read_bytes(), args.requirements)
            raw = sys.stdin.buffer.read() if args.plan == Path("-") else args.plan.read_bytes()
            plan = read_json(raw, args.plan)
        result = check_plan(brief, plan)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
