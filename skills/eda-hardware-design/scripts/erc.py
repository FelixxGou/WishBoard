#!/usr/bin/env python3
"""Run strict EasyEDA Pro schematic checks on a disposable copy of the registered wiring."""

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile

from design_state import Project, checksum, dump, load
import netlist_check
import place
import probe
from requirements_check import read_json


CHECK = "const groups = __CLI__.args.groups;\n" + place.CANVAS_CODE + """
if (current.data.filter(x => (x.schematic ?? x).page?.length).length !== 1)
    throw new Error("ERC requires one schematic");
for (const g of groups) await open(g.page);
const rows = await eda.sch_Drc.check(true, false, true);
const passed = await eda.sch_Drc.check(true, false, false);
const file = await eda.sch_ManufactureData.getNetlistFile("verified", "JLCEDA");
if (!file) throw new Error("ERC netlist export failed");
return {rows, passed, netlist:await file.text()};
"""


def electrical_issues(pinout, actual):
    issues, outputs = [], {}
    for device in pinout["devices"]:
        for pad in device["pads"]:
            key = device["ref"], pad["pad"]
            if pad["reserved"] and actual.get(key) is not None:
                issues.append({"code": "reserved_pin", **netlist_check.endpoint_fields(key)})
    for row in pinout["assignments"]:
        key = row["ref"], row["pad"]
        net = actual.get(key)
        if net != row["net"]:
            issues.append({"code": "assignment_mismatch", **netlist_check.endpoint_fields(key),
                           "expected_net": row["net"], "actual_net": net})
        if net and row["direction"] in ("out", "open_drain"):
            outputs.setdefault(net, []).append({**netlist_check.endpoint_fields(key),
                                                "direction": row["direction"]})
    for net, pins in sorted(outputs.items()):
        if len(pins) > 1 and any(p["direction"] == "out" for p in pins):
            issues.append({"code": "driver_conflict", "net": net, "pins": pins})
    return issues


def evaluate(result, pages, connections, pinout):
    rows, passed = result["rows"], result["passed"]
    if not isinstance(rows, list) or type(passed) is not bool or passed != (not rows):
        raise probe.ProbeError("Missing or inconsistent strict SCH_Drc results. Check verbose API support")
    expected = netlist_check.parse_requirements(connections)
    export = read_json(result["netlist"].encode("utf-8"), "ERC netlist")
    actual = netlist_check.parse_netlist(export)
    comparison = netlist_check.compare(*expected, *actual)
    for key in sorted(actual[1].keys() - expected[2].keys()):
        if actual[1][key] not in expected[1]:  # Checked nets already report net_unexpected_pin.
            comparison["differences"].append({"code": "undeclared_pin", **netlist_check.endpoint_fields(key),
                                              "actual_net": actual[1][key]})
    comparison["ok"] = not comparison["differences"]
    issues = electrical_issues(pinout, actual[1])
    counts = {"fatalError": 0, "error": 0, "warn": 0}
    review, only_nc = set(), bool(rows)
    for row in rows:
        level, rule, items = row["type"], row["rule"], row["primitives"]
        if (level not in counts or not isinstance(rule, str) or not rule.strip()
                or not isinstance(items, list)):
            raise probe.ProbeError("Invalid SCH_Drc violation details")
        counts[level] += 1
        if level != "warn" or rule != "CHECKFLOATPIN" or not items:
            only_nc = False
            continue
        for item in items:
            key = item.get("designator"), item.get("name")
            if (item.get("sheet") in pages and item.get("primitiveId")
                    and key in expected[2] and expected[2][key] is None
                    and key in actual[1] and actual[1][key] is None and key not in review):
                review.add(key)
            else:
                only_nc = False
    status = "failed"
    if comparison["ok"] and not issues:
        if passed:
            status = "passed"
        elif only_nc:
            status = "review_nc"
    return {"ok": status == "passed", "status": status, "strict_passed": passed,
            "pages": pages, "rule_counts": counts, "violations": rows, "comparison": comparison,
            "electrical_issues": issues, "matched_nc": [netlist_check.endpoint_fields(k) for k in sorted(review)]}


def inspect(exe, path, timeout, pinout):
    folder = path.parent
    if (any(f.is_symlink() or f.resolve() != f for f in folder.rglob("*"))
            or list(folder.glob("*.eprj3")) != [path]):
        raise ValueError("Use a local wired folder without links and with a single .eprj3")
    with tempfile.TemporaryDirectory(prefix="wishboard-erc-") as temp:
        copy = shutil.copytree(folder, Path(temp).resolve() / "project") / path.name
        tree = probe.require_schematic(exe, copy, timeout)
        pages = {p["uuid"]: p["name"] for p in tree["pages"] if p["type"] == "schematic_page"}
        groups = [{"page": k, "name": v} for k, v in pages.items()]
        params = {"groups": groups, "projectId": probe.project_uuid(copy), "timeout": timeout * 1000}
        result = probe.invoke_headless(exe, CHECK, params, timeout, copy.as_posix())
        report = evaluate(result, pages, load(folder / "connections.json"), pinout)
        return {**report, "eda_version": tree["version"]}


def run(args):
    project = Project(args.project)
    project.verify()
    if args.timeout <= 0 or not project.wired() or {"proposal", "plan_proposal", "candidate"} & project.current.keys():
        raise ValueError("Require a positive timeout, registered wired schematic and no pending revisions")
    flow = project.read("plan")["board_flow"] or {}
    if "schematic_check" not in flow:
        raise ValueError("ERC requires an approved board plan")
    if flow["schematic_check"] in project.completed() or "pcb" in project.current:
        raise ValueError("Schematic checks already completed. Reissue the design before rechecking")
    entry = project.current["schematic"]
    path = project.file(entry["path"])
    report = inspect(probe.find_eda(args.eda), path, args.timeout, project.read("pinout"))
    project.verify()
    if Project(project.root).state != project.state:
        raise ValueError("Project changed during ERC. Check status")
    report.update(schematic_revision=entry["revision"], schematic_sha256=entry["sha256"])
    with tempfile.TemporaryDirectory(dir=project.store) as temp:
        folder = Path(temp)
        dump(folder / "erc.json", report)
        if "erc" in project.current:
            project.state["stale"].append({"stage": "erc", **project.current.pop("erc")})
        saved = project.entry(folder, "erc.json", checksum(folder / "erc.json"))
        project.current["erc"] = saved
        project.save(folder)
    return {**report, "path": saved["path"], "sha256": saved["sha256"], "next": project.state["next"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: pass, 1: findings, 2: blocked.")
    parser.add_argument("--project", required=True, type=Path, help="WishBoard project directory")
    parser.add_argument("--eda", help="Desktop executable override")
    parser.add_argument("--timeout", type=int, default=60, help="Seconds per EDA operation")
    try:
        result = run(parser.parse_args(argv))
    except (probe.ProbeError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "status": "blocked", "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
