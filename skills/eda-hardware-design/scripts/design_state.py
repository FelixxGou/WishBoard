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
from requirements_check import changed_fields, check_brief, fingerprint, read_json
from task_check import check_plan


STEPS = ("brief", "plan", "bom", "pinout", "schematic", "pcb")
STATE = "design-state.json"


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
    global_change = any(previous[key] != proposed[key] for key in ("goal", "notes"))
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


def positions(result):
    return {
        ref: {k: item[k] for k in (*bom.IDENTITY, "footprint", "footprint_uuid", "device_uuid")}
        | {"role": trace["role"], "attributes": trace["attributes"]}
        for item in result["items"] for trace in item["trace"] for ref in trace["refs"]
    }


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
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        source = Path(__file__).resolve().parents[1]
        repo = source.parents[1]
        if not self.root.is_dir():
            raise ValueError("--project must be a directory")
        if self.root.is_relative_to(source) or (
                (repo / "HANDOFF.md").is_file() and self.root.is_relative_to(repo)):
            raise ValueError("Use a project directory outside the Skill repository")
        self.path = self.root / STATE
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
        for entry in self.current.values():
            for name, digest in entry["files"].items():
                path = self.file(name)
                if not path.is_file() or checksum(path) != digest:
                    raise ValueError(f"Missing or modified artifact: {name}. Restore the archived version first")

    def read(self, key):
        if key not in self.current:
            raise ValueError(f"No current {key}")
        return load(self.file(self.current[key]["path"]))

    def invalidate(self, step):
        for key in (*STEPS[STEPS.index(step):], "candidate"):
            if key in self.current:
                self.state["stale"].append({"stage": key, **self.current.pop(key)})

    def entry(self, folder, primary, digest):
        base = self.directory.relative_to(self.root)
        return {"revision": self.revision, "path": (base / primary).as_posix(), "sha256": digest,
                "files": {(base / f.name).as_posix(): checksum(f) for f in folder.iterdir()}}

    def save(self, folder):
        state = self.state
        state["revision"] = self.revision
        state["next"] = next((key for key in STEPS if key not in self.current), "review")
        if "proposal" in self.current:
            state["next"] = "confirm"
        elif "candidate" in self.current:
            state["next"] = "review_candidate"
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

    def propose(self, folder, brief):
        review = check_brief(brief)
        if not review["ok"]:
            return review
        if any("hardware" not in item for item in brief["requirements"]):
            raise ValueError("Review legacy requirements and add hardware rules or [] to each item")
        analysis = {}
        if "brief" in self.current:
            previous = self.read("brief")
            if previous == brief:
                raise ValueError("Brief is unchanged. Use cancel to discard a proposal")
            analysis = impact(previous, brief, self.read("plan") if "plan" in self.current else {},
                              self.read("bom") if "bom" in self.current else {})
        dump(folder / "brief.json", brief)
        self.current["proposal"] = self.entry(folder, "brief.json", review["brief_sha256"])
        self.state["impact"] = analysis
        return {**review, "impact": analysis}

    def confirm(self, digest, release):
        if "proposal" not in self.current or self.current["proposal"]["sha256"] != digest:
            raise ValueError("Confirm the exact reviewed proposal digest")
        locks = self.state.get("specified", {})
        if set(release) - locks.keys():
            raise ValueError("Only existing specified references can be released")
        for ref in set(release):
            del locks[ref]
        self.invalidate("brief")
        self.current["brief"] = self.current.pop("proposal")
        self.state["pending"] = []
        self.state.pop("impact", None)
        return {"ok": True}

    def approve(self, folder, plan, digest):
        review = check_plan(self.read("brief"), plan)
        if not review["ok"]:
            return review
        if review["plan_sha256"] != digest:
            raise ValueError("Approval digest differs from the supplied plan")
        if self.current.get("plan", {}).get("sha256") == digest:
            raise ValueError("This plan is already current")
        self.invalidate("plan")
        dump(folder / "plan.json", plan)
        self.current["plan"] = self.entry(folder, "plan.json", digest)
        self.state["pending"] = []
        return review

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
            locks = {}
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
            if previous:
                old = load(self.file(previous["path"]))
                if fingerprint(old) != previous["sha256"]:
                    raise ValueError("Previous BOM has been modified")
                result["comparison"] = compare(old, result)
            bom.write_csv(folder / "bom.csv", result)
        dump(folder / "bom.json", result)
        if "candidate" in self.current:
            self.state["stale"].append({"stage": "candidate", **self.current.pop("candidate")})
        if not args.candidate:
            self.state["specified"] = result["specified"]
            if result.get("comparison", {}).get("changes") or "bom" not in self.current:
                self.invalidate("bom")
            else:
                # Price-only changes preserve the current pinout and schematic.
                self.state["stale"].append({"stage": "bom", **self.current.pop("bom")})
        self.state["pending"] = args.pending
        self.current[stage] = self.entry(folder, "bom.json", fingerprint(result))
        return result

    def record(self, step, path):
        previous = STEPS[STEPS.index(step) - 1]
        if previous not in self.current or "candidate" in self.current:
            raise ValueError(f"Resolve candidates and complete {previous} before registering {step}")
        path = self.file(path)
        if path == self.path or path.is_relative_to(self.store) or not path.is_file():
            raise ValueError("Register an existing project artifact outside the state directory")
        if path.suffix.lower().startswith(".kicad"):
            raise ValueError("KiCad artifacts cannot count as EasyEDA Pro deliverables")
        relative = path.relative_to(self.root).as_posix()
        digest = checksum(path)
        self.invalidate(step)
        self.current[step] = {"revision": self.revision, "path": relative,
                              "sha256": digest, "files": {relative: digest}}
        return {"ok": True}

    def execute(self, args):
        self.verify()
        action = args.action
        if action == "status":
            return {"ok": True, **self.state}
        if "proposal" in self.current and action not in ("propose", "confirm", "cancel"):
            raise ValueError("Pending requirements change. Confirm or cancel it before continuing")
        self.store.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.store) as temp:
            folder = Path(temp)
            if action == "propose":
                result = self.propose(folder, load(args.brief))
            elif action == "confirm":
                result = self.confirm(args.digest, args.release)
            elif action == "cancel":
                if "proposal" in self.current:
                    self.current.pop("proposal")
                    self.state.pop("impact", None)
                elif "candidate" in self.current:
                    self.current.pop("candidate")
                    self.state["pending"] = []
                else:
                    raise ValueError("No pending proposal or candidate")
                result = {"ok": True}
            elif action == "approve":
                result = self.approve(folder, load(args.plan), args.digest)
            elif action == "record":
                result = self.record(args.stage, args.path)
            else:
                result = self.generate(folder, args)
            if result["ok"] or result.get("stage") == "candidate":
                self.save(folder)
                result.update(revision=self.revision, next=self.state["next"])
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: success, 1: validation issues, 2: input/state error.")
    parser.add_argument("--project", required=True, type=Path, help="Existing project folder outside the Skill repository")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status", help="Verify current files and show revisions, stale artifacts and next step")
    commands.add_parser("cancel", help="Discard the pending proposal or candidate without deleting its archive")
    propose = commands.add_parser("propose", help="Validate a brief and preview affected work")
    propose.add_argument("brief", type=Path)
    confirm = commands.add_parser("confirm", help="Record explicit user confirmation of the proposed brief")
    confirm.add_argument("digest", help="Reviewed brief_sha256")
    confirm.add_argument("--release", action="append", default=[], metavar="REF",
                         help="Release a specified part only if explicitly changed in this revision")
    approve = commands.add_parser("approve", help="Record explicit plan approval")
    approve.add_argument("plan", type=Path)
    approve.add_argument("digest", help="Approved plan_sha256")
    generate = commands.add_parser("bom", help="Build and archive a BOM from the current approved plan")
    generate.add_argument("selection", type=Path)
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
        result = Project(args.project).execute(args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, csv.Error, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
