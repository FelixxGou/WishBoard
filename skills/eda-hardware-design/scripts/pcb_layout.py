#!/usr/bin/env python3
"""Plan top-side PCB placement or apply it to a fresh copy of a verified WishBoard PCB."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import shutil
import sys

from design_state import Project, checksum, dump, load
from layout import rectangle
import pcb
import place
import probe
from requirements_check import check_fields, fingerprint


MM_PER_MIL = 0.0254
# The desktop rounds positions to 0.0001 mil. Reserve extra space for movable parts.
TOLERANCE = 0.00001
PADDING = 0.001
MOVE = """
if (write) {
    const targets = new Map(moves.map(m => [m.ref, m]));
    const all = await components.getAll();
    if (targets.size !== all.length) throw new Error("PCB component count changed");
    for (const c of all) {
        const ref = c.getState_Designator(), m = targets.get(ref);
        if (!m || c.getState_Layer() !== 1 || c.getState_PrimitiveLock())
            throw new Error("Cannot move " + ref);
        if (!await components.modify(c.getState_PrimitiveId(), {x:m.x, y:m.y, rotation:m.rotation}))
            throw new Error("Move failed " + ref);
        targets.delete(ref);
    }
    await active(id);
    if (!await pcb.save()) throw new Error("Cannot save PCB layout");
}
"""
MEASURE = """
const geometry = [];
for (const c of await components.getAll()) {
    const primitive = c.getState_PrimitiveId();
    const b = await eda.pcb_Primitive.getPrimitivesBBox([primitive]);
    if (!b) throw new Error("Missing PCB footprint bounds for " + c.getState_Designator());
    geometry.push({ref:c.getState_Designator(), x:c.getState_X(), y:c.getState_Y(),
        layer:c.getState_Layer(), rotation:c.getState_Rotation(), locked:c.getState_PrimitiveLock(),
        bounds:[b.minX,b.minY,b.maxX,b.maxY]});
}
"""
CANVAS = (place.CANVAS_CODE + pcb.OPEN_BOARD + MOVE + MEASURE
          + "const snapshot = await (async () => {\n" + pcb.READ_BOARD
          + "})();\nreturn {...snapshot, geometry};")


def geometry(rows, refs):
    result = {}
    for row in rows:
        ref = row["ref"]
        if ref in result or ref not in refs or row["layer"] != 1 or row["locked"] is not False:
            raise ValueError(f"{ref}: require unique, unlocked top-side components")
        x, y, angle = row["x"], row["y"], row["rotation"]
        if not all(place.number(v) for v in (x, y, angle)) or angle % 90:
            raise ValueError(f"{ref}: invalid position or non-orthogonal rotation")
        result[ref] = {"x": x * MM_PER_MIL, "y": y * MM_PER_MIL, "rotation": int(angle) % 360,
                       "bounds": [v * MM_PER_MIL for v in rectangle(row["bounds"])]}
    if result.keys() != refs:
        raise ValueError(f"Missing footprint geometry: {sorted(refs - result.keys())}")
    return result


def constraints(data, board, refs):
    check_fields(data, {"gap_mm", "edge_mm"}, "layout",
                 {"keepouts_mm", "groups", "fixed_mm", "rotation_deg", "near"})
    edge, gap = data["edge_mm"], data["gap_mm"]
    if not all(place.number(v) for v in (edge, gap)) or edge < 0 or gap <= TOLERANCE:
        raise ValueError("Use non-negative edge_mm and positive gap_mm above coordinate tolerance")
    w, h = board["width_mm"], board["height_mm"]
    area = rectangle([edge, edge, w - edge, h - edge])
    regions = {}
    for name in ("groups", "keepouts_mm"):
        if not isinstance(data.get(name, []), list):
            raise ValueError(f"{name} must be an array")
    for group in data.get("groups", []):
        check_fields(group, {"refs", "bounds_mm"}, "group")
        if not isinstance(group["refs"], list) or not group["refs"]:
            raise ValueError("Each group requires a nonempty refs array")
        for ref in group["refs"]:
            if ref not in refs or ref in regions:
                raise ValueError(f"Unknown or duplicate group member {ref}")
            regions[ref] = rectangle(group["bounds_mm"], area)
    keepouts = [rectangle(box, (0, 0, w, h)) for box in data.get("keepouts_mm", [])]
    for name in ("fixed_mm", "rotation_deg", "near"):
        check_fields(data.get(name, {}), set(), name, refs)
    for ref, point in data.get("fixed_mm", {}).items():
        if not isinstance(point, list) or len(point) != 2 or not all(place.number(v) for v in point):
            raise ValueError(f"{ref}: fixed_mm requires [x, y]")
    for ref, rotation in data.get("rotation_deg", {}).items():
        if type(rotation) is not int or rotation not in (0, 90, 180, 270):
            raise ValueError(f"{ref}: use 0, 90, 180 or 270 degrees")
    for ref, anchor in data.get("near", {}).items():
        if anchor not in refs or ref == anchor or ref in data.get("fixed_mm", {}):
            raise ValueError(f"{ref}: invalid proximity target {anchor}")
    return {ref: regions.get(ref, area) for ref in refs}, keepouts


def offsets(part, angle):
    l, b, r, t = part["bounds"]
    delta = (angle - part["rotation"]) % 360
    points = [place.rotate(x - part["x"], y - part["y"], delta) for x, y in ((l, b), (r, t))]
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def clear(box, region, obstacles, gap):
    l, b, r, t = box
    if (l < region[0] - TOLERANCE or b < region[1] - TOLERANCE
            or r > region[2] + TOLERANCE or t > region[3] + TOLERANCE):
        return False
    return all(max(x1 - r, l - x2, y1 - t, b - y2) >= gap - TOLERANCE
               for x1, y1, x2, y2 in obstacles)


def candidates(region, box, obstacles, gap, anchors):
    """Try region center/edges, obstacle boundaries and aligned connected parts."""
    axes = []
    for i in (0, 1):
        lo, hi = region[i] - box[i], region[i + 2] - box[i + 2]
        values = {(lo + hi) / 2, lo + PADDING, hi - PADDING, lo, hi}
        values.update(p[i] for p in anchors)
        for other in obstacles:
            values.add(other[i] - gap - PADDING - box[i + 2])
            values.add(other[i + 2] + gap + PADDING - box[i])
        axes.append(sorted(x for x in values if lo - TOLERANCE <= x <= hi + TOLERANCE))
    for x in axes[0]:
        for y in axes[1]:
            yield x, y


def plan(parts, board, data, pins):
    regions, obstacles = constraints(data, board, parts.keys())
    fixed, near = data.get("fixed_mm", {}), data.get("near", {})
    networks = defaultdict(set)
    for (ref, _), net in pins.items():
        if net:
            networks[net].add(ref)
    pending = set(parts)
    placed = {}
    while pending:
        ready = [ref for ref in pending if near.get(ref) not in pending]
        if not ready:
            raise ValueError(f"Cyclic near constraints: {sorted(pending)}")

        def priority(ref):
            l, b, r, t = parts[ref]["bounds"]
            return ref not in fixed, -(r - l) * (t - b), ref

        ref = min(ready, key=priority)
        angle = data.get("rotation_deg", {}).get(ref, parts[ref]["rotation"])
        l, b, r, t = offsets(parts[ref], angle)
        region = regions[ref]
        center = ((region[0] + region[2] - l - r) / 2, (region[1] + region[3] - b - t) / 2)
        # Weight short, specific nets more than shared supply rails.
        weights = defaultdict(float)
        for net in sorted(networks):
            members = networks[net]
            if ref in members:
                for other in sorted(members & placed.keys()):
                    weights[other] += 1 / (len(members) - 1)
        if ref in near:
            weights[near[ref]] += 1 + sum(weights.values())
        anchors = [(placed[k]["x"], placed[k]["y"], w) for k, w in weights.items()]
        # Leave room around the first part in each dedicated region for its peripherals.
        if ref not in near and not any(regions[k] == region for k in placed):
            anchors.append((*center, 1 + sum(weights.values())))
        gap = data["gap_mm"]
        points = ([fixed[ref]] if ref in fixed else
                  candidates(region, (l, b, r, t), obstacles, gap, anchors))
        best = None
        for x, y in points:
            bounds = [x + l, y + b, x + r, y + t]
            if not clear(bounds, region, obstacles, gap):
                continue
            distance = sum(w * (abs(x - px) + abs(y - py)) for px, py, w in anchors)
            score = (distance, (x - center[0]) ** 2 + (y - center[1]) ** 2, x, y)
            if best is None or score < best[0]:
                best = score, dict(x=x, y=y, rotation=angle, bounds=bounds)
        if best is None:
            raise ValueError(f"{ref}: no clear position found. Review fixed anchors, groups and keepouts")
        placed[ref] = best[1]
        obstacles.append(best[1]["bounds"])
        pending.remove(ref)
    return placed


def verify(rows, planned, board, data):
    actual = geometry(rows, planned.keys())
    regions, obstacles = constraints(data, board, planned.keys())
    for ref, part in actual.items():
        target = planned[ref]
        if (part["rotation"] != target["rotation"]
                or any(abs(part[k] - target[k]) > TOLERANCE for k in ("x", "y"))
                or any(abs(a - b) > TOLERANCE for a, b in zip(part["bounds"], target["bounds"]))):
            raise ValueError(f"{ref}: PCB position, rotation or footprint bounds differ after layout")
        if not clear(part["bounds"], regions[ref], obstacles, data["gap_mm"]):
            raise ValueError(f"{ref}: PCB clearance violation on readback")
        obstacles.append(part["bounds"])
    return actual


def current(project, rules_path, data):
    project.verify()
    if Project(project.root).state != project.state or fingerprint(load(rules_path)) != fingerprint(data):
        raise ValueError("Project or placement rules changed. Review the current revision")


def run(args):
    if args.timeout <= 0:
        raise ValueError("Timeout must be positive")
    project = Project(args.project)
    source, board, outline, spec, expected, digest, _ = pcb.preflight(project)
    data = load(args.rules)
    constraints(data, board, spec[0])
    revision = project.state["revision"]
    init = project.root / f"pcb-r{revision:04d}" / source.name
    target = project.root / f"pcb-layout-r{revision:04d}"
    if not args.plan_only and target.exists():
        raise ValueError(f"Preserve existing {target.name}. Do not replay writes")
    exe = probe.find_eda(args.eda)
    groups = [{"page": k, "name": v} for k, v in project.read("erc")["pages"].items()]
    snapshot, checks = pcb.recheck_copy(project, init, digest, exe, args.timeout, groups, CANVAS)
    pcb.verify_board(snapshot, board, outline, spec, expected, reopened=True)
    original, = init.parent.rglob("*.epcb2")
    fmt = pcb.validate_format(exe, original, args.timeout, snapshot["id"], snapshot["version"])
    if not fmt["ok"]:
        return {"ok": False, "status": "pcb_format_review", "format": fmt}
    parts = geometry(snapshot["geometry"], spec[0])
    planned = plan(parts, board, data, spec[2])
    current(project, args.rules, data)
    if any(checksum(init.parent / name) != sha for name, sha in checks.items()):
        raise ValueError("PCB initialization changed during planning")
    result = {"ok": True, "status": "pcb_layout_planned", "revision": revision,
              "pcb_uuid": snapshot["id"], "eda_version": snapshot["version"],
              "rules_sha256": digest, "source_checksums": checks, "source_format": fmt,
              "layout_rules": data, "planned_mm": planned, "pcb_complete": False}
    if args.plan_only:
        return result
    target.mkdir()
    args.created = target.name
    shutil.copytree(init.parent, target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("wishboard-pcb.json"))
    for name, sha in checks.items():
        if checksum(target / name) != sha:
            raise ValueError(f"Initialization changed before layout: {name}")
    moves = [dict(ref=ref, x=v["x"] / MM_PER_MIL, y=v["y"] / MM_PER_MIL, rotation=v["rotation"])
             for ref, v in planned.items()]
    code = f"const moves = {json.dumps(moves, allow_nan=False)};\n" + CANVAS
    path = target / source.name
    written, reopened = place.canvas_sessions(exe, path, groups, args.timeout, code)
    for state in (written, reopened):
        if state["id"] != snapshot["id"] or state["version"] != snapshot["version"]:
            raise ValueError("Board identity or editor version changed")
        pcb.verify_board(state, board, outline, spec, expected, reopened=True)
        actual = verify(state["geometry"], planned, board, data)
    output, = target.rglob("*.epcb2")
    fmt = pcb.validate_format(exe, output, args.timeout, reopened["id"], reopened["version"])
    current(project, args.rules, data)
    if any(checksum(init.parent / name) != sha for name, sha in checks.items()):
        raise ValueError("PCB initialization changed during layout")
    export = target / "layout.enet"
    with export.open("x", encoding="utf-8") as stream:
        stream.write(reopened["netlist"])
    pages = list(target.rglob("*.esch2"))
    if {p.relative_to(target): checksum(p) for p in pages} != {
            p.relative_to(init.parent): checksum(p) for p in init.parent.rglob("*.esch2")}:
        raise ValueError("Schematic pages changed during PCB layout")
    evidence = [path, output, export, *pages]
    result.update(ok=fmt["ok"], status="pcb_layout_verified" if fmt["ok"] else "pcb_format_review",
                  path=path.relative_to(project.root).as_posix(), actual_mm=actual, format=fmt,
                  checksums={p.relative_to(target).as_posix(): checksum(p) for p in evidence})
    receipt = target / "wishboard-pcb-layout.json"
    result["receipt"] = receipt.relative_to(project.root).as_posix()
    dump(receipt, result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: verified, 1: format review, 2: blocked.")
    parser.add_argument("--project", type=Path, required=True, help="WishBoard project with initialized PCB")
    parser.add_argument("--rules", type=Path, required=True, help="PCB placement constraints JSON in mm")
    parser.add_argument("--plan-only", action="store_true", help="Plan from a temporary copy without moving parts")
    parser.add_argument("--eda", help="Desktop executable override")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds per EDA operation")
    args = parser.parse_args(argv)
    args.created = None
    try:
        result = run(args)
    except (probe.ProbeError, OSError, ValueError, TypeError, KeyError, AttributeError,
            OverflowError, RuntimeError, IndexError) as exc:
        print(json.dumps({"ok": False, "status": "blocked", "error": str(exc),
                          "directory": args.created}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
