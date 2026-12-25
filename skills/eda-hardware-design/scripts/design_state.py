#!/usr/bin/env python3
"""Track hardware approvals, versioned BOMs and downstream artifacts in a project."""

import argparse
import csv
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

import bom
import netlist_check
import project_review
from pinout_check import check_pinout, positions
from requirements_check import changed_fields, check_brief, check_fields, fingerprint, read_json
from task_check import check_plan


STEPS = ("brief", "plan", "bom", "pinout", "schematic", "pcb")
STATE = "design-state.json"


def validate_drc(report):
    if (report["state"] not in ("passed", "failed") or report["failedItems"] != 0
            or not isinstance(report["violations"], list) or report["totalCount"] != len(report["violations"])
            or (report["state"] == "passed") != (report["totalCount"] == 0)):
        raise ValueError("Incomplete or inconsistent PCB DRC")


def verify_layout_review(data, board=None):
    review, drc = data["mechanical"], data["layout_drc"]
    validate_drc(drc)
    if (review["ok"] is not True or review["issues"] or review["unconnected_count"] != drc["totalCount"]
            or any(v["errorType"] != "No Connection" for v in drc["violations"])):
        raise ValueError("Resolve PCB layout mechanical findings before registration")
    rules = data.get("layout_rules", {})
    if "recessed" not in rules:
        if (review["footprint_outlines"] or data["footprint_outlines"]
                or data.get("joined_path_mil") is not None or review.get("joined_path_mil") is not None):
            raise ValueError("Unresolved footprint outline")
        return

    # Load placement helpers only when validating a recessed layout receipt.
    import pcb_layout
    import pcb
    pcb_layout.constraints(rules, board, data["actual_mm"].keys())
    planned = pcb_layout.joined_outline(board, rules, data["footprint_outlines"])
    actual = pcb_layout.joined_outline(board, rules, review["footprint_outlines"])
    if (not pcb.same_outline(data["joined_path_mil"], planned)
            or not pcb.same_outline(review["joined_path_mil"], actual)
            or not pcb.same_outline(review["joined_path_mil"], planned)):
        raise ValueError("Inconsistent recessed outline evidence")


def load(path):
    return read_json(path.read_bytes(), path)


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def checksum(path):
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
        return digest.hexdigest()


def impact(previous, proposed, plan, result):
    old = {item["id"]: item for item in previous["requirements"]}
    new = {item["id"]: item for item in proposed["requirements"]}
    ids = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    global_change = any(previous.get(k) != proposed.get(k) for k in ("goal", "notes", "specified", "controls"))
    tasks = plan.get("tasks", [])
    affected = {t["id"] for t in tasks if global_change or ids.intersection(t["requirement_ids"])}
    while True:
        downstream = {t["id"] for t in tasks if affected.intersection(t["depends_on"])}
        if downstream <= affected:
            break
        affected.update(downstream)
    refs = {ref for item in result.get("items", []) for trace in item["trace"]
            if global_change or ids.intersection(trace["requirement_ids"]) for ref in trace["refs"]}
    return {"changes": changed_fields(previous, proposed), "requirements": sorted(ids),
            "tasks": sorted(affected), "refs": sorted(refs)}


def costs(result):
    total = result["total_cny"]
    return {key: result[key] for key in (
        "boards", "priced_lines", "line_count", "priced_subtotal_cny", "unpriced", "total_cny"
    )} | {"per_board_cny": str(Decimal(total) / result["boards"]) if total is not None else None}


def compare(previous, result):
    old, new = positions(previous), positions(result)
    changes = {ref: {"before": old.get(ref), "after": new.get(ref)}
               for ref in sorted(old.keys() | new.keys()) if old.get(ref) != new.get(ref)}
    a, b = costs(previous), costs(result)
    comparable = (previous["brief_sha256"] == result["brief_sha256"]
                  and previous["plan_sha256"] == result["plan_sha256"]
                  and previous["task_id"] == result["task_id"]
                  and a["boards"] == b["boards"]
                  and a["total_cny"] is not None and b["total_cny"] is not None)
    delta = Decimal(b["total_cny"]) - Decimal(a["total_cny"]) if comparable else None
    return {
        "previous_revision": previous["revision"], "before": a, "after": b,
        "changes": changes, "review_pinout_footprint_and_peripherals": sorted(changes),
        "delta_cny": str(delta) if comparable else None,
        "per_board_delta_cny": str(delta / b["boards"]) if comparable else None,
    }


class Project:
    def __init__(self, root, *, new=False):
        self.root = root.resolve(strict=not new)
        source = Path(__file__).resolve().parents[1]
        repo = source.parents[1]
        if self.root.is_relative_to(source) or (
                (repo / "HANDOFF.md").is_file() and self.root.is_relative_to(repo)):
            raise ValueError("Use a project directory outside the Skill repository")
        self.path = self.root / STATE
        if any((parent / STATE).is_file() for parent in self.root.parents):
            raise ValueError("Use the existing project root instead of a nested project")
        if new:
            if root.is_symlink() or self.root.exists():
                raise ValueError("New project requires an unused directory name. No existing project was opened")
            self.root.mkdir()
        if not self.root.is_dir():
            raise ValueError("--project must be a directory")
        self.store = self.root / ".wishboard"
        if self.store.resolve() != self.store or self.path.is_symlink():
            raise ValueError("State and revisions must stay in the project directory")
        if self.store.exists() and not self.store.is_dir():
            raise ValueError(".wishboard must be a directory")
        self.state = load(self.path) if self.path.exists() else {
            "schema": 1, "platform": "EasyEDA Pro", "revision": 0,
            "current": {}, "stale": [], "pending": [], "next": "propose",
        }
        if not isinstance(self.state, dict) or self.state.get("schema") != 1:
            raise ValueError("Unsupported project state")
        if self.path.exists():
            revision = self.state.get("revision")
            if type(revision) is not int or revision < 1 or load(
                    self.file(f".wishboard/r{revision:04d}/{STATE}")) != self.state:
                raise ValueError("Project state differs from the archived revision")
        self.current = self.state["current"]
        self.staging = None
        # Recover user locks from a pre-upgrade candidate before allowing another revision.
        if "candidate" in self.current and "specified" not in self.state:
            for ref, fields in self.read("candidate").get("specified", {}).items():
                self.state.setdefault("specified", {}).setdefault(ref, fields)
        self.revision = self.state["revision"] + 1
        self.directory = self.store / f"r{self.revision:04d}"
        if self.directory.exists() or (not self.path.exists() and any(self.store.glob("r[0-9]*"))):
            raise ValueError("Missing or outdated design-state.json. Restore the matching project backup")

    def file(self, relative):
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Artifact outside project")
        return path

    def verify(self):
        if "progress_sha256" in self.state:
            path = self.file(self.state["progress"])
            if not path.is_file() or checksum(path) != self.state["progress_sha256"]:
                raise ValueError("Missing or modified progress report. Restore the archived version")
        for entry in self.current.values():
            for name, digest in entry["files"].items():
                path = self.file(name)
                if not path.is_file() or checksum(path) != digest:
                    raise ValueError(f"Missing or modified artifact: {name}. Restore the archived version first")

        if self.wired():
            entry = self.current["schematic"]
            if self.initialized_pages(entry["path"]) != entry["files"]:
                raise ValueError("Wiring evidence differs from the registered schematic")

    def read(self, key):
        if key not in self.current:
            raise ValueError(f"No current {key}")
        entry = self.current[key]
        path = self.file(entry["path"])
        if self.staging and entry["revision"] == self.revision and path.parent == self.directory:
            path = self.staging / path.name
        return load(path)

    def dependent_tasks(self, affected):
        tasks = self.read("plan")["tasks"]
        while True:
            more = {t["id"] for t in tasks if affected.intersection(t["depends_on"])}
            if more <= affected:
                return {"task/" + t for t in affected if t}
            affected.update(more)

    def invalidate(self, step):
        tasks = {k for k in self.current if k.startswith("task/")}
        if tasks and step not in ("brief", "plan"):
            plan = self.read("plan")
            flow = plan["board_flow"] or {}
            affected = {flow[k] for k in STEPS[STEPS.index(step):] if k in flow}
            if step == "bom" and "bom" in self.current:
                affected.add(self.read("bom")["task_id"])
            if step == "pcb":
                affected.add(flow.get("fabrication"))
            tasks &= self.dependent_tasks(affected)
        stages = STEPS[STEPS.index(step):]
        if "schematic" in stages:
            stages += ("erc",)
        for key in (*stages, "candidate", "delivery", *sorted(tasks)):
            if key in self.current:
                self.state["stale"].append({"stage": key, **self.current.pop(key)})

    def entry(self, folder, primary, digest):
        base = self.directory.relative_to(self.root)
        return {"revision": self.revision, "path": (base / primary).as_posix(), "sha256": digest,
                "files": {(base / f.name).as_posix(): checksum(f) for f in folder.iterdir()}}

    def wired(self):
        return any(Path(name).name == "wishboard-wiring.json"
                   for name in self.current.get("schematic", {}).get("files", {}))

    def erc_pending(self):
        if not self.wired():
            return None
        flow = self.read("plan")["board_flow"] or {}
        if flow.get("schematic_check") in self.completed():
            return None
        if "erc" not in self.current:
            return "erc"
        report = self.read("erc")
        if report["status"] == "failed":
            return "review_erc"
        if report["status"] == "review_nc" and self.read("bom")["grade"] != "design":
            return "review_nc"
        return None

    def check_erc_evidence(self, path):
        if "erc" not in self.current:
            raise ValueError("Run erc.py on the registered wiring first")
        report, schematic = self.read("erc"), self.current["schematic"]
        if (report["schematic_revision"] != schematic["revision"]
                or report["schematic_sha256"] != schematic["sha256"]
                or report["status"] not in ("passed", "review_nc")):
            raise ValueError("Resolve ERC findings on the current schematic before completing checks")
        if report["status"] == "review_nc":
            evidence = load(path)
            pins = evidence.get("reviewed_nc")
            if (evidence.get("erc_sha256") != self.current["erc"]["sha256"]
                    or not isinstance(evidence.get("review"), str) or not evidence["review"].strip()
                    or not isinstance(pins, list) or len(pins) != len(report["matched_nc"])
                    or any(pin not in pins for pin in report["matched_nc"])):
                raise ValueError("Provide the ERC digest, all reviewed_nc pins and human review notes")

    def save(self, folder):
        state = self.state
        state["revision"] = self.revision
        state["next"] = next((key for key in STEPS if key not in self.current), "review")
        if "proposal" in self.current:
            state["next"] = "clarify" if state["impact"].get("questions") else "confirm"
        elif "plan_proposal" in self.current:
            state["next"] = "approve"
        elif "candidate" in self.current:
            state["next"] = "review_candidate"
        elif state["next"] == "brief":
            state["next"] = "propose"
        self.staging = folder
        if "plan" in self.current and state["next"] in STEPS[2:]:
            flow = self.read("plan")["board_flow"] or {}
            milestone = flow.get(state["next"], flow.get("pcb_check") if state["next"] == "pcb" else None)
            if milestone:
                task = next(t for t in self.read("plan")["tasks"] if t["id"] == milestone)
                if task["blockers"] or set(task["depends_on"]) - self.completed():
                    state["next"] = "review_prerequisites"
            if flow and milestone == flow["pcb_check"]:
                if self.read("bom")["grade"] == "design":
                    state["next"] = "schematic_bom"
                elif flow["pcb_check"] not in self.completed():
                    state["next"] = "review_prerequisites"
        if state["next"] == "bom" and self.source_policy()[0]:
            state["next"] = "review_sources"
        if state["next"] == "review":
            plan = self.read("plan")
            if plan["board_flow"] and self.read("bom")["grade"] != "production":
                state["next"] = "production_bom"
            elif "delivery" in self.current:
                state["next"] = "signoff"
            elif {row["id"] for row in plan["tasks"]} - self.completed():
                state["next"] = "review_remaining_tasks"
                flow = plan["board_flow"] or {}
                if flow and self.current["pcb"]["path"].startswith("pcb-routed-r") and (
                        {row["id"] for row in plan["tasks"]} - self.completed() == {flow["fabrication"]}):
                    state["next"] = "fabricate"
            elif plan["board_flow"] and "decision" in self.current.get(
                    "task/" + plan["board_flow"]["fabrication"], {}):
                state["next"] = "delivered"
        if not {"proposal", "plan_proposal", "candidate"} & self.current.keys():
            state["next"] = self.erc_pending() or state["next"]
        state["progress"] = (self.directory / "progress.md").relative_to(self.root).as_posix()
        (folder / "progress.md").write_text(project_review.progress(self), encoding="utf-8")
        state["progress_sha256"] = checksum(folder / "progress.md")
        self.staging = None
        # Publish complete revisions only. Concurrent writers cannot reuse a revision directory.
        dump(folder / STATE, state)
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as temp:
            staging = Path(temp.name)
        try:
            dump(staging, state)
            folder.rename(self.directory)
            try:
                os.replace(staging, self.path)
            except OSError:
                self.directory.rename(folder)
                raise
        finally:
            staging.unlink(missing_ok=True)

    def completed(self):
        if "plan" not in self.current:
            return set()
        flow = self.read("plan")["board_flow"] or {}
        done = {k.split("/", 1)[1] for k in self.current if k.startswith("task/")}
        for stage in ("bom", "pinout", "schematic", "pcb"):
            if stage in self.current:
                if stage == "bom":
                    done.add(self.read(stage)["task_id"])
                elif stage in flow:
                    done.add(flow[stage])
        return done

    def ready(self, task):
        plan = self.read("plan")
        tasks = {row["id"]: row for row in plan["tasks"]}
        if task not in tasks:
            raise ValueError(f"Unknown task {task}")
        missing = sorted(set(tasks[task]["depends_on"]) - self.completed())
        if missing or tasks[task]["blockers"]:
            raise ValueError(f"{task} blocked by {missing + tasks[task]['blockers']}")

    def decision_result(self, stage):
        entry = self.current[stage]
        return {"ok": True, "stage": stage, "recorded": True, "decision": entry["decision"],
                stage + "_sha256": entry["sha256"], "revision": self.state["revision"],
                "next": self.state["next"], "progress": self.state["progress"],
                "blockers": project_review.blockers(self)}

    def archive_review(self, folder, kind, data, review, analysis=None):
        dump(folder / (kind + ".json"), data)
        md = folder / (kind + ".md")
        md.write_text(project_review.render(data, analysis), encoding="utf-8")
        entry = self.entry(folder, kind + ".json", fingerprint(data))
        entry["review"] = (self.directory / md.name).relative_to(self.root).as_posix()
        review["review"] = entry["review"]
        return entry

    def propose(self, folder, brief, release):
        review = check_brief(brief, managed=True)
        if review["issues"]:
            return review
        if "specified" not in brief:
            raise ValueError("Review designated parts and supply specified or {} in the brief")
        if any("hardware" not in item for item in brief["requirements"]):
            raise ValueError("Review legacy requirements and add hardware rules or [] to each item")
        locks = self.state.get("specified", {})
        if set(release) - locks.keys():
            raise ValueError("Only existing specified references can be released")
        if release and "brief" in self.current and self.read("brief") == brief:
            raise ValueError("Describe the specified part change in the revised brief")
        retained = {ref: part for ref, part in locks.items() if ref not in release}
        for ref, fields in brief.get("specified", {}).items():
            old = retained.get(ref, {})
            if any(old[k] != fields[k] for k in old.keys() & fields.keys()):
                raise ValueError(f"{ref}: explicitly propose --release before changing a specified part")
            retained[ref] = {**old, **fields}
        analysis = {}
        if "brief" in self.current:
            previous = self.read("brief")
            if previous == brief and not release and "decision" in self.current["brief"]:
                raise ValueError("Brief is unchanged. Use cancel to discard a proposal")
            analysis = impact(previous, brief, self.read("plan") if "plan" in self.current else {},
                              self.read("bom") if "bom" in self.current else {})
        if "proposal" in self.current:
            prior = self.read("proposal")
            analysis["draft_changes"] = changed_fields(prior, brief)
            analysis["previous_questions"] = prior["open_questions"]
        if "sources" in self.current:
            analysis["source_issues"] = self.read("sources")["issues"]
        analysis.update(questions=brief["open_questions"], release=sorted(set(release)), resulting_locks=retained)
        entry = self.archive_review(folder, "brief", brief, review, analysis)
        self.current["proposal"] = entry
        self.state["impact"] = analysis
        return {**review, "impact": analysis, "draft": not review["ok"]}

    def plan(self, folder, plan):
        review = check_plan(self.read("brief"), plan)
        if not review["ok"]:
            return review
        for check in plan.get("prototype_checks", []):
            if (check["source_sha256"] != self.current.get("sources", {}).get("sha256")
                    or check["issue"] not in self.read("sources")["issues"]):
                raise ValueError("Prototype check must reference the current source digest and exact issue")
            if check["task_id"] in (plan["board_flow"] or {}).values():
                raise ValueError("Use a separate prototype verification task")
        if self.current.get("plan", {}).get("sha256") == review["plan_sha256"]:
            raise ValueError("This plan is already current")
        self.current["plan_proposal"] = self.archive_review(folder, "plan", plan, review)
        return review

    def accept(self, args):
        brief = args.action == "confirm"
        key, stage, title = (("proposal", "brief", "确认需求书") if brief else
                             ("plan_proposal", "plan", "批准任务列表"))
        entry = self.current.get(key, {})
        if entry.get("sha256") != args.digest or "review" not in entry:
            raise ValueError(f"Review a current {stage} proposal first and use its exact digest")
        data = self.read(key)
        if brief and not check_brief(data, managed=True)["ok"]:
            raise ValueError("Resolve open questions before confirming")
        content = self.file(entry["review"]).read_text(encoding="utf-8")
        receipt = project_review.decision(title, content, args.dialog, data=data,
                                          project=f"{self.root.name} · r{entry['revision']:04d}",
                                          impact=self.state.get("impact") if brief else None)
        self.verify()
        entry["decision"] = {**receipt, "review_sha256": entry["files"][entry["review"]],
                             "revision": self.revision}
        self.invalidate(stage)
        self.current[stage] = self.current.pop(key)
        if brief:
            self.state["specified"] = self.state.pop("impact")["resulting_locks"]
        self.state["pending"] = [item for item in self.state["pending"]
                                 if item not in self.state.get("source_issues", [])]
        return {"ok": True, stage + "_sha256": args.digest}

    def source_policy(self):
        if "sources" not in self.current:
            return [], []
        issues = list(dict.fromkeys(self.read("sources")["issues"]))
        plan = self.read("plan") if "plan" in self.current else {}
        checks = [row for row in plan.get("prototype_checks", [])
                  if row["source_sha256"] == self.current["sources"]["sha256"] and row["issue"] in issues]
        deferred = {row["issue"] for row in checks}
        return [gap for gap in issues if gap not in deferred], checks

    def grade(self, folder, args, result):
        grade = args.grade or ("core" if args.candidate else "design")
        if args.candidate and grade != "core":
            raise ValueError("Candidate versions use the core grade")
        if grade == "core" and not args.candidate:
            raise ValueError("Core parts are candidates only")
        refs = positions(result)
        result["placement_sha256"] = fingerprint(refs)
        result["grade"] = grade
        result["coverage"] = {
            "placements": len(refs), "priced_lines": result["priced_lines"],
            "lines": result["line_count"], "missing_eda_footprint": sorted(
                ref for ref, part in refs.items() if not part["footprint_uuid"]),
            "checked_against_netlist": False, "pcb_registered": "pcb" in self.current,
            "pending_count": len(args.pending),
        }
        if args.coverage:
            checks = load(args.coverage)
            check_fields(checks, {"power", "peripherals", "protection", "connectors", "assembly"}, "coverage")
            for group, row in checks.items():
                check_fields(row, {"refs", "evidence", "missing"}, group)
                bom.text_field(row["evidence"], group)
                unknown = bom.strings(row["refs"], group) - refs.keys()
                if unknown:
                    raise ValueError(f"{group}: unknown designators {sorted(unknown)}")
                missing = bom.strings(row["missing"], group)
                if missing and not args.candidate:
                    raise ValueError(f"{group}: missing parts {sorted(missing)}")
                for gap in sorted(missing):
                    reason = f"{group}: {gap}"
                    if reason not in args.pending:
                        args.pending.append(reason)
            dump(folder / "coverage.json", checks)
            result["coverage"].update(groups=checks, pending_count=len(args.pending))
        elif not args.candidate and (self.read("plan")["board_flow"] or grade in ("schematic", "production")):
            raise ValueError("Supply --coverage to review peripherals, protection, power, connectors and assembly")
        if grade in ("schematic", "production"):
            if "schematic" not in self.current or not args.netlist or not args.connections:
                raise ValueError("Register schematic and supply --connections and --netlist")
            if "bom" not in self.current or positions(self.read("bom")) != refs:
                raise ValueError("Changed placements require a design BOM and new downstream checks")
            if grade == "production" and "pcb" not in self.current:
                raise ValueError("Production BOM requires a reviewed PCB")
            requirements, netlist = load(args.connections), load(args.netlist)
            schematic_files = self.current["schematic"]["files"]
            for name, supplied in (("verified.enet", args.netlist), ("connections.json", args.connections)):
                for key, digest in schematic_files.items():
                    if Path(key).name == name and checksum(supplied) != digest:
                        raise ValueError(f"Use the registered wiring evidence: {name}")
            expected = netlist_check.parse_requirements(requirements)
            actual = netlist_check.parse_netlist(netlist)
            report = netlist_check.compare(*expected, *actual)
            if not expected[2] or not report["ok"] or actual[0] != set(refs):
                raise ValueError(f"Check endpoint coverage and BOM/netlist differences: "
                                 f"{sorted(actual[0] ^ set(refs))}, {report['differences']}")
            for pin in self.read("pinout")["assignments"]:
                if actual[1].get((pin["ref"], pin["pad"])) != pin["net"]:
                    raise ValueError(f"Netlist differs from assigned pin {pin['ref']}.{pin['pad']}")
            dump(folder / "connections.json", requirements)
            dump(folder / "netlist.enet", netlist)
            result["coverage"]["checked_against_netlist"] = True
            result["coverage"]["schematic_revision"] = self.current["schematic"]["revision"]
            if grade == "production":
                result["coverage"]["pcb_revision"] = self.current["pcb"]["revision"]
        elif args.netlist or args.connections:
            raise ValueError("Use --grade schematic or production for a netlist review")

    def generate(self, folder, args):
        brief, plan = self.read("brief"), self.read("plan")
        selection = load(args.selection)
        catalog = load(args.catalog) if args.catalog else None
        provided = bom.read_provided(args.provided) if args.provided else None
        if catalog is not None and (not isinstance(catalog, dict) or "catalog_sha256" not in catalog):
            raise ValueError("Use an unedited catalog from the current part_search.py --lcsc")
        if any(not text.strip() for text in args.pending):
            raise ValueError("--pending needs a concrete reason")
        if args.pending and not args.candidate:
            raise ValueError("Unresolved items require --candidate")
        if self.state["pending"] and not args.candidate and not args.resolved:
            raise ValueError("Resolve outstanding candidate items with --resolved or cancel the candidate")
        if args.resolved and (args.candidate or not self.state["pending"] or not args.resolved.strip()):
            raise ValueError("--resolved requires a resolution for an existing pending candidate")
        if args.candidate:
            args.pending = list(dict.fromkeys(self.state["pending"] + args.pending))
        result = bom.build(brief, plan, selection, catalog, provided)
        if result["ok"]:
            problems = []
            self.ready(selection["task_id"])
            if set(selection["completed"]) - self.completed():
                raise ValueError("Completed task IDs require registered evidence")
            if "sources" in self.current:
                gaps, checks = self.source_policy()
                if gaps and not args.candidate:
                    raise ValueError(f"Source issues block design BOM: {gaps}")
                if checks and args.grade == "production":
                    raise ValueError("Prototype exceptions cannot authorize a production BOM")
                if checks:
                    result["prototype_checks"] = checks
                    result["warnings"].append("仅限样机。资料差异未解决，禁止发布生产 BOM。")
                args.pending = list(dict.fromkeys(args.pending + gaps))
            locks = {ref: dict(fields) for ref, fields in brief.get("specified", {}).items()}
            for source in (selection["specified"], provided or {}):
                for ref, fields in source.items():
                    locks.setdefault(ref, {}).update(fields)
            result["specified"] = locks
            for ref, fields in self.state.get("specified", {}).items():
                if not fields.items() <= locks.get(ref, {}).items():
                    problems.append(f"{ref}: specified fields changed or omitted. Review the requirements first")
            if any(not p.get("role") for p in selection["parts"]):
                problems.append("Each selection item needs a role for hardware review")
            if plan["board_flow"]:
                linked = {ref for p in selection["parts"] for ref in p["requirement_ids"]}
                for req in brief["requirements"]:
                    if req["priority"] == "必须" and req["hardware"] and req["id"] not in linked:
                        problems.append(f"Missing board hardware constraint {req['id']}")
            if problems:
                result = {"ok": False, "issues": problems}
        if not result["ok"] and not args.candidate:
            return result
        stage = "candidate" if args.candidate else "bom"
        result.update(stage=stage, revision=self.revision, pending=args.pending)
        if args.resolved:
            result["resolution"] = args.resolved
        dump(folder / "selection.json", selection)
        if catalog is not None:
            dump(folder / "catalog.json", catalog)
        if provided is not None:
            dump(folder / "specified.json", provided)
        previous = self.current.get("bom")
        if previous is None:
            previous = next((e for e in reversed(self.state["stale"]) if e["stage"] == "bom"), None)
        if result["ok"]:
            self.grade(folder, args, result)
            self.state["specified"] = result["specified"]
            if previous:
                old = load(self.file(previous["path"]))
                if fingerprint(old) != previous["sha256"]:
                    raise ValueError("Previous BOM has been modified")
                result["comparison"] = compare(old, result)
                if not args.candidate and "bom" in self.current:
                    flow = plan["board_flow"] or {}
                    if old.get("grade") == "production" and result["grade"] != "production":
                        self.invalidate("pcb")
                    if old.get("grade") in ("schematic", "production") and result["grade"] == "design":
                        self.invalidate("schematic")
                    if flow and old.get("grade") == "production" and result["grade"] == "production":
                        affected = self.dependent_tasks({flow["fabrication"]})
                        for key in sorted((affected | {"delivery"}) & self.current.keys()):
                            self.state["stale"].append({"stage": key, **self.current.pop(key)})
            bom.write_csv(folder / "bom.csv", result)
        dump(folder / "bom.json", result)
        if "candidate" in self.current:
            self.state["stale"].append({"stage": "candidate", **self.current.pop("candidate")})
        if not args.candidate:
            if result.get("comparison", {}).get("changes") or "bom" not in self.current:
                self.invalidate("bom")
            else:
                # Price-only changes preserve the current pinout and schematic.
                self.state["stale"].append({"stage": "bom", **self.current.pop("bom")})
        self.state["pending"] = args.pending
        self.current[stage] = self.entry(folder, "bom.json", fingerprint(result))
        return result

    def index_sources(self, folder, path, resolution):
        data = load(path)
        if not isinstance(data, list) or not data:
            raise ValueError("Provide a nonempty source index")
        facts, issues, files = {}, [], {}
        for row in data:
            check_fields(row, {"file", "version", "part", "page", "field", "value"}, "source", {"kind"})
            if row.get("kind", "spec") not in ("spec", "reference", "measurement"):
                raise ValueError("kind must be spec, reference or measurement")
            for key in ("file", "version", "part", "page", "field"):
                bom.text_field(row[key], key)
            if not row["file"].startswith(("https://", "http://")):
                name = self.artifact(row["file"])
                if name != row["file"]:
                    raise ValueError("Use project-relative POSIX paths in the index")
                files[name] = checksum(self.file(name))
            label = row["part"] + " / " + row["field"]
            if row["value"] is None:
                issues.append(f"{label} 未定位 · {row['file']} {row['page']}")
            else:
                value = bom.text_field(row["value"], "value")
                facts.setdefault(label, set()).add(value)
        issues += [f"{label} 资料冲突 {sorted(values)}" for label, values in facts.items() if len(values) > 1]
        index = {"records": data, "issues": issues, "files": files}
        if "sources" in self.current:
            old = self.read("sources")
            if old["records"] == data and old["files"] == files:
                raise ValueError("Source index is unchanged")
            if set(old["issues"]) - set(issues):
                if not resolution or not resolution.strip():
                    raise ValueError("Explain resolved or withdrawn source issues with --resolved")
                index["resolution"] = resolution
            self.state["stale"].append({"stage": "sources", **self.current.pop("sources")})
        if "bom" in self.current or "candidate" in self.current:
            self.invalidate("bom")
            self.state["pending"] = [v for v in self.state["pending"]
                                     if v not in self.state.get("source_issues", [])]
        self.state["source_issues"] = issues
        dump(folder / "sources.json", index)
        entry = self.entry(folder, "sources.json", fingerprint(index))
        entry["files"].update(files)
        self.current["sources"] = entry
        return {"ok": True, "source_sha256": entry["sha256"], **index}

    def artifact(self, name):
        path = self.file(name)
        if path == self.path or path.is_relative_to(self.store) or not path.is_file() or not path.stat().st_size:
            raise ValueError("Register a nonempty project file outside the revision store")
        if path.suffix.lower().startswith(".kicad"):
            raise ValueError("KiCad artifacts cannot count as EasyEDA Pro deliverables")
        return path.relative_to(self.root).as_posix()

    def initialized_pages(self, relative):
        """Bind the initialized schematic to its pinout and track the actual page files."""
        directory = Path(relative).parts[0]
        prefix, _, number = directory.casefold().partition("-r")
        if prefix not in ("eda", "placed", "wired") or not number.isdigit() or len(number) < 4:
            return {}
        revision = self.current["pinout"]["revision"]
        if directory != f"{prefix}-r{revision:04d}":
            raise ValueError("Initialized project belongs to a different pinout revision")
        if prefix == "wired":
            filename, status, field = "wishboard-wiring.json", "wiring_verified", "wired_files"
        elif prefix == "placed":
            filename, status, field = "wishboard-placement.json", "components_placed", "placed_files"
        else:
            filename, status, field = "wishboard-init.json", "pages_initialized", "blank_files"
        receipt = self.file(f"{directory}/{filename}")
        if not receipt.is_file():
            raise ValueError(f"Missing initialization or placement receipt. Inspect {directory} first")
        data = load(receipt)
        if (data.get("status") != status or data.get("pinout_revision") != revision
                or data.get("path") != relative or not data.get(field)):
            raise ValueError("Register the matching .eprj3 file for this pinout, not a single page")
        if prefix == "placed" and data.get("placement_sha256") != self.read("bom")["placement_sha256"]:
            raise ValueError("Placement copy belongs to a different design BOM")
        folder = self.root / directory
        pages = {file.relative_to(folder).as_posix() for file in folder.rglob("*.esch2")}
        if pages != set(data[field]):
            raise ValueError("Schematic pages changed. Review missing, renamed or extra pages")
        files = {receipt.relative_to(self.root).as_posix(): checksum(receipt)}
        for name, original in data[field].items():
            key = self.artifact(folder / name)
            files[key] = checksum(self.file(key))
            if prefix == "wired":
                if files[key] != original:
                    raise ValueError(f"Page changed after netlist verification: {name}")
            elif files[key] == original:
                stage = "blank" if prefix == "eda" else "placement-only"
                raise ValueError(f"Unchanged {stage} schematic page: {name}")
        if prefix == "wired":
            if data.get("comparison", {}).get("ok") is not True:
                raise ValueError("Missing netlist verification")
            for name in (Path(relative).name, "connections.json", "verified.enet"):
                key = self.artifact(folder / name)
                files[key] = checksum(self.file(key))
                if files[key] != data["checksums"].get(name):
                    raise ValueError(f"Changed after wiring verification: {name}")
        return files

    def layout_files(self, relative, task, flow):
        folder = self.file(relative).parent
        expected = f"pcb-layout-r{self.state['revision']:04d}/wishboard-pcb-layout.json"
        if not task or task != flow.get("placement") or relative != expected:
            raise ValueError("Use the current verified PCB layout receipt only for the placement task")
        data = self.read_layout_receipt(folder, relative, flow)
        files = {}
        source = self.root / f"pcb-r{self.state['revision']:04d}"
        if data["source_checksums"] != load(source / "wishboard-pcb.json")["checksums"]:
            raise ValueError("PCB layout does not match the initialization receipt")
        for base, digests in ((source, data["source_checksums"]), (folder, data["checksums"])):
            for name, sha in digests.items():
                file = base / name
                key = self.artifact(file)
                if file.resolve() != file or not file.is_relative_to(base) or checksum(file) != sha:
                    raise ValueError(f"PCB layout file changed: {name}")
                files[key] = sha
        return files

    def read_layout_receipt(self, folder, relative, flow):
        data = load(self.file(relative))
        if ("mechanical" in data or "layout_drc" in data or "footprint_outlines" in data
                or "recessed" in data.get("layout_rules", {})):
            verify_layout_review(data, self.read("task/" + flow["rules"]))
        project, = folder.rglob("*.eprj3")
        board, = folder.rglob("*.epcb2")
        required = {project, board, folder / "layout.enet", *folder.rglob("*.esch2")}
        refs = set(positions(self.read("bom")))
        if (data["status"] != "pcb_layout_verified" or data["ok"] is not True
                or data["format"]["ok"] is not True or data["source_format"]["ok"] is not True
                or data["revision"] != self.state["revision"] or data["receipt"] != relative
                or data["rules_sha256"] != self.current["task/" + flow["rules"]]["sha256"]
                or data["path"] != project.relative_to(self.root).as_posix()
                or set(data["actual_mm"]) != refs or set(data["planned_mm"]) != refs
                or set(data["checksums"]) != {p.relative_to(folder).as_posix() for p in required}):
            raise ValueError("Missing or stale PCB layout evidence")
        return data

    def routing_files(self, relative, task, flow):
        folder = self.file(relative).parent
        expected = f"pcb-routed-r{self.state['revision']:04d}/wishboard-pcb-routing.json"
        if not task or task != flow.get("routing") or relative != expected:
            raise ValueError("Use the current routing receipt only for the routing task")
        report = load(self.file(relative))
        project, = folder.rglob("*.eprj3")
        board, = folder.rglob("*.epcb2")
        required = {project, board, folder / "routed.enet", *folder.rglob("*.esch2")}
        if (report["status"] != "pcb_routing_verified" or report["ok"] is not True
                or report["revision"] != self.state["revision"] or report["receipt"] != relative
                or report["layout_sha256"] != self.current["task/" + flow["placement"]]["sha256"]
                or report["path"] != project.relative_to(self.root).as_posix()
                or report["format"]["ok"] is not True or report["track_count"] <= 0
                or report["ratlines"]["total"] or report["ratlines"]["hasMore"] or report["ratlines"]["items"]
                or report["drc"]["state"] != "passed" or report["drc"]["failedItems"]
                or report["drc"]["totalCount"] or report["drc"]["violations"]):
            raise ValueError("Review PCB routing, DRC and connections before registration")
        board_rules = self.read("task/" + flow["rules"])
        if ("inner_layers" in board_rules or "impedance" in board_rules or board_rules["copper_layers"] > 4
                or "engine" in report.get("rules", {}) or "native_evidence" in report
                or "native" in report.get("planned_mil", {})
                or "routing_layer_ids" in report.get("rules", {})
                or "differential_pairs" in report.get("rules", {}) or report.get("pair_measurements")
                or "reference_check" in report.get("rules", {}) or "reference_reopened" in report
                or "plane_inset_mm" in report.get("rules", {}) or report.get("planes")
                or report.get("planned_mil", {}).get("planes")):
            import pcb_route
            pcb_route.verify_layer_receipt(report, board_rules)
        digests = {p.relative_to(folder).as_posix(): checksum(p) for p in required}
        if digests != report["checksums"]:
            raise ValueError("PCB routing files changed after verification")
        return {self.artifact(folder / name): sha for name, sha in digests.items()}

    def record(self, folder, step, name, task=None):
        if "candidate" in self.current:
            raise ValueError("Resolve the candidate before registering downstream work")
        flow = self.read("plan")["board_flow"] or {}
        if task:
            if task == flow.get("fabrication") and ("pcb" not in self.current or
                                                    self.read("bom")["grade"] != "production"):
                raise ValueError("Register the reviewed PCB and production BOM before fabrication")
            if task == flow.get("fabrication") and self.current["pcb"]["path"].startswith("pcb-routed-r"):
                raise ValueError("Use fabrication.py export and interactive signoff for routed projects")
            if task == flow.get("schematic_check") and self.read("bom")["grade"] not in ("schematic", "production"):
                raise ValueError("Verify the schematic BOM against the netlist before recording schematic checks")
            if task in self.completed() or task in {flow.get(k) for k in ("bom", "pinout", "schematic")}:
                raise ValueError("Use the dedicated command for a milestone or already completed task")
            self.ready(task)
            step = "task/" + task
        else:
            previous = STEPS[STEPS.index(step) - 1]
            if previous not in self.current:
                raise ValueError(f"Complete {previous} before registering {step}")
            if step in flow:
                self.ready(flow[step])
            if step == "pcb" and flow and flow["pcb_check"] not in self.completed():
                raise ValueError("Record PCB checks first")
        relative = self.artifact(name)
        directory = Path(relative).parts[0].casefold()
        if directory.startswith("pcb-r") and directory[5:].isdigit():
            raise ValueError("PCB initialization copies cannot serve as completed task or board evidence")
        if task and any(relative in e["files"] for e in self.current.values()):
            raise ValueError("Use separate evidence for each completed task")
        path = self.file(relative)
        if task and task == flow.get("rules") and path.suffix.lower() == ".json":
            board = load(path)
            if isinstance(board, dict) and ("physical_stack" in board or "impedance" in board):
                import pcb
                pcb.validate_rules(board)
                if self.wired():
                    connections = self.file(self.current["schematic"]["path"]).parent / "connections.json"
                    pcb.physical_plan(board, pcb.netlist_check.parse_requirements(load(connections))[1])
        if task and task == flow.get("schematic_check") and self.wired():
            self.check_erc_evidence(path)
        if not task and self.read("bom").get("grade") in ("schematic", "production"):
            if step != "pcb" or self.read("bom")["grade"] == "production":
                raise ValueError("Reissue the design BOM before changing checks used by a higher grade")
        if step == "pinout":
            data = load(path)
            report = check_pinout(self.read("bom"), data)
            if not report["ok"]:
                return report
            self.invalidate(step)
            self.current[step] = self.archive_review(folder, step, data, report)
            return report
        pages = self.initialized_pages(relative) if step == "schematic" else {}
        if directory.startswith("pcb-layout-r") and directory.removeprefix("pcb-layout-r").isdigit():
            pages = self.layout_files(relative, task, flow)
        if directory.startswith("pcb-routed-r") and directory.removeprefix("pcb-routed-r").isdigit():
            if step == "pcb" and not task and flow:
                key = "task/" + flow["routing"]
                routed = self.read(key)
                if (relative != routed["path"] or relative not in self.current[key]["files"]
                        or routed["status"] != "pcb_routing_verified"):
                    raise ValueError("Register the project from the reviewed routing receipt")
            else:
                pages = self.routing_files(relative, task, flow)
        if not task:
            if step == "pcb" and flow:
                routing = self.current.get("task/" + flow["routing"], {})
                if routing.get("path", "").startswith("pcb-routed-r") and relative != self.read(
                        "task/" + flow["routing"])["path"]:
                    raise ValueError("Use the current routed PCB project")
            if path.suffix.lower() not in {".eprj", ".eprj2", ".eprj3",
                                           ".esch2" if step == "schematic" else ".epcb2"}:
                raise ValueError("Use a saved EasyEDA Pro project or matching document file")
            self.invalidate(step)
        digest = checksum(path)
        self.current[step] = {"revision": self.revision, "path": relative,
                              "sha256": digest, "files": {relative: digest, **pages}}
        return {"ok": True}

    def execute(self, args):
        self.verify()
        action = args.action
        legacy = any(k in self.current and "decision" not in self.current[k] for k in ("brief", "plan"))
        if action in ("init", "status", "report"):
            if legacy and "proposal" not in self.current:
                self.state["next"] = "review_legacy"
            elif not {"proposal", "plan_proposal", "candidate"} & self.current.keys():
                self.state["next"] = self.erc_pending() or self.state["next"]
            report = project_review.progress(self)
            return {"ok": True, **self.state, "report": report, "legacy_review_required": legacy,
                    "blockers": project_review.blockers(self),
                    "completed": [] if legacy else sorted(self.completed())}
        if legacy and action not in ("propose", "confirm", "cancel"):
            raise ValueError("Legacy approvals require a fresh proposal and human review")
        for key, allowed in (("proposal", ("propose", "confirm", "cancel")),
                             ("plan_proposal", ("plan", "approve", "cancel"))):
            if key in self.current and action not in allowed:
                raise ValueError(f"Pending {key}. Review or cancel it before continuing")
        if action in ("confirm", "approve") and not {"proposal", "plan_proposal"} & self.current.keys():
            stage = "brief" if action == "confirm" else "plan"
            entry = self.current.get(stage, {})
            if entry.get("sha256") == args.digest and "decision" in entry:
                return {**self.decision_result(stage), "already_recorded": True}
        self.store.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.store) as temp:
            folder = Path(temp)
            if action == "propose":
                result = self.propose(folder, load(args.brief), args.release)
            elif action in ("confirm", "approve"):
                result = self.accept(args)
            elif action == "cancel":
                key = next((k for k in ("proposal", "plan_proposal", "candidate") if k in self.current), None)
                if not key:
                    raise ValueError("No pending proposal or candidate")
                self.current.pop(key)
                if key == "proposal":
                    self.state.pop("impact", None)
                if key == "candidate":
                    self.state["pending"] = []
                result = {"ok": True}
            elif action == "plan":
                result = self.plan(folder, load(args.plan))
            elif action == "sources":
                result = self.index_sources(folder, args.index, args.resolved)
            elif action == "record":
                result = self.record(folder, args.stage, args.path)
            elif action == "complete":
                result = self.record(folder, None, args.path, args.task)
            else:
                result = self.generate(folder, args)
            if result["ok"] or result.get("draft") or result.get("stage") == "candidate":
                self.save(folder)
                if action in ("confirm", "approve"):
                    # Return a receipt only after verifying the published revision on disk.
                    saved = Project(self.root)
                    saved.verify()
                    if saved.state != self.state:
                        raise ValueError("Project changed during review. Run status before proceeding")
                    return saved.decision_result("brief" if action == "confirm" else "plan")
                result.update(revision=self.revision, next=self.state["next"])
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: success, 1: validation issues, 2: input/state error.")
    parser.add_argument("--project", required=True, type=Path, help="Project folder outside the Skill repository")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="Create a fresh directory without opening or copying previous projects")
    commands.add_parser("status", help="Verify current files and show revisions, stale artifacts and next step")
    commands.add_parser("cancel", help="Discard the pending proposal or candidate without deleting its archive")
    propose = commands.add_parser("propose", help="Validate a brief and preview affected work")
    propose.add_argument("brief", type=Path)
    propose.add_argument("--release", action="append", default=[], metavar="REF",
                         help="Show a specified part release in the brief for explicit review")
    plan = commands.add_parser("plan", help="Validate and render the plan for review")
    plan.add_argument("plan", type=Path)
    for command, stage in (("confirm", "brief"), ("approve", "plan")):
        accept = commands.add_parser(command, help=f"Human review of the archived {stage}")
        accept.add_argument("digest", help=f"Reviewed {stage}_sha256")
        accept.add_argument("--dialog", action="store_true", help="Display a local review window instead of terminal")
    commands.add_parser("report", help="Print Markdown progress from verified project state")
    sources = commands.add_parser("sources", help="Index versioned documents and flag missing/conflicting data")
    sources.add_argument("index", type=Path)
    sources.add_argument("--resolved", help="Evidence resolving previously missing or conflicting source fields")
    complete = commands.add_parser("complete", help="Register evidence of a non-automated task")
    complete.add_argument("task")
    complete.add_argument("path", type=Path)
    generate = commands.add_parser("bom", help="Build and archive a BOM from the current approved plan")
    generate.add_argument("selection", type=Path)
    generate.add_argument("--grade", choices=("core", "design", "schematic", "production"))
    generate.add_argument("--coverage", type=Path, help="Project coverage checklist for a board BOM")
    generate.add_argument("--connections", type=Path, help="Reviewed connection requirements JSON")
    generate.add_argument("--netlist", type=Path, help="EasyEDA Pro .enet export")
    generate.add_argument("--catalog", type=Path, help="Original exact-query JSON")
    generate.add_argument("--provided", type=Path, help="User-specified CSV")
    generate.add_argument("--candidate", action="store_true", help="Separate proposal, never replaces active BOM")
    generate.add_argument("--pending", action="append", default=[], help="Outstanding item (repeatable)")
    generate.add_argument("--resolved", help="How the pending candidate items were resolved")
    record = commands.add_parser("record", help="Register a reviewed downstream file, without creating it")
    record.add_argument("stage", choices=STEPS[3:])
    record.add_argument("path", type=Path, help="Path relative to project root")
    args = parser.parse_args()
    try:
        result = Project(args.project, new=args.action == "init").execute(args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, csv.Error, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    if args.action == "report":
        sys.stdout.buffer.write(result["report"].encode("utf-8"))
    else:
        print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
