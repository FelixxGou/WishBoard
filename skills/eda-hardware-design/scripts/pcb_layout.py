#!/usr/bin/env python3
"""Plan top-side PCB placement or apply it to a fresh copy of a verified WishBoard PCB."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import shutil
import sys

from design_state import Project, checksum, dump, load, validate_drc
from layout import rectangle
import pcb
import place
import probe
from requirements_check import check_fields, fingerprint, read_json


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
    if (joinedPath) {
        const boundary = await lines.getAll(undefined, outlineLayer);
        const polygon = eda.pcb_MathPolygon.createPolygon(joinedPath);
        if (boundary.length !== 1 || !polygon ||
            !await lines.modify(boundary[0], {polygon, primitiveLock:true}))
            throw new Error("Cannot join the footprint to the board outline");
    }
    if (!await pcb.save()) throw new Error("Cannot save PCB layout");
}
"""
MEASURE = """
const geometry = [];
for (const c of await components.getAll()) {
    const primitive = c.getState_PrimitiveId();
    const b = await eda.pcb_Primitive.getPrimitivesBBox([primitive]);
    if (!b) throw new Error("Missing PCB footprint bounds for " + c.getState_Designator());
    geometry.push({ref:c.getState_Designator(), primitive:c.getState_PrimitiveId(),
        x:c.getState_X(), y:c.getState_Y(),
        layer:c.getState_Layer(), rotation:c.getState_Rotation(), locked:c.getState_PrimitiveLock(),
        bounds:[b.minX,b.minY,b.maxX,b.maxY]});
}
"""
CANVAS = (place.CANVAS_CODE + pcb.OPEN_BOARD + MOVE + MEASURE
          + "const snapshot = await (async () => {\n" + pcb.READ_BOARD
          + "})();\nconst report = !write && typeof moves !== 'undefined' "
          + "? await drc.checkDetailed({includeGroups:true}) : null;\n"
          + "return {...snapshot, geometry, report};")


def edge_profile(points, board):
    """Measure a six-vertex U profile for review without deriving a machining instruction."""
    if len(points) != 6:
        return None
    for axis, size in enumerate((board["width_mm"], board["height_mm"])):
        depth = [p[axis] for p in points]
        along = [p[1 - axis] for p in points]
        if depth != [depth[0], depth[0], depth[2], depth[2], depth[0], depth[0]]:
            continue
        if along[1] != along[2] or along[3] != along[4] or depth[2] == depth[0]:
            continue
        ends = [along[i] for i in (0, 1, 3, 5)]
        if len(set(ends)) != 4 or ends not in (sorted(ends), sorted(ends, reverse=True)):
            continue
        low = depth[2] > depth[0]
        edge = ("left", "bottom")[axis] if low else ("right", "top")[axis]
        return dict(edge=edge, offset_mm=round(depth[0] if low else size - depth[0], 5),
                    width_mm=round(abs(along[3] - along[1]), 5),
                    depth_mm=round(abs(depth[2] - depth[0]), 5))
    return None


def footprint_features(board_file, rows, positions, expected, board):
    """Resolve embedded footprint geometry, excluding the PCB's own rectangular outline."""
    footprints = {}
    active = None
    for line in board_file.read_bytes().splitlines():
        header, raw = line.split(b"||", 1)
        record = read_json(header, "PCB record")
        kind = record["type"]
        if kind == "DOCHEAD":
            meta = read_json(raw.removesuffix(b"|"), "Document header")
            active = None
            if meta["docType"] == "FOOTPRINT":
                uuid = meta["uuid"]
                if uuid in footprints:
                    raise ValueError(f"Ambiguous footprint document: {uuid}")
                active = footprints[uuid] = {}
        elif active is not None:
            key = record["id"]
            active.pop(key, None)
            if raw.removesuffix(b"|"):
                item = read_json(raw.removesuffix(b"|"), "Footprint primitive")
                if kind == "PAD" or item.get("layerId") == 11 or item.get("polyType") == "BOARD_OUTLINE":
                    active[key] = kind, item

    outlines, pads = [], {}
    for row in rows:
        ref = row["ref"]
        uuid = expected[ref][2]
        if uuid not in footprints:
            raise ValueError(f"{ref}: missing embedded footprint {uuid}")
        part = positions[ref]
        for key, (kind, item) in footprints[uuid].items():
            primitive = row["primitive"] + key
            if kind == "PAD":
                pads[primitive] = f"{ref}.{item['num']}"
                continue
            # Only decode straight polylines. Other outlines also require review.
            feature = dict(ref=ref, primitive=primitive, kind=kind, footprint=uuid)
            path = item.get("path")
            if (kind == "POLY" and isinstance(path, list) and len(path) >= 5
                    and path[2] == "L" and len(path) % 2 == 1
                    and all(place.number(v) for v in path[:2] + path[3:])):
                coords = iter(path[:2] + path[3:])
                points = []
                for x, y in zip(coords, coords):
                    dx, dy = place.rotate(x, y, part["rotation"])
                    points.append([round(part["x"] + dx * MM_PER_MIL, 8),
                                   round(part["y"] + dy * MM_PER_MIL, 8)])
                feature.update(points_mm=points, closed=points[0] == points[-1])
                profile = edge_profile(points, board)
                if profile:
                    feature["edge_profile"] = profile
            outlines.append(feature)
    return sorted(outlines, key=lambda row: row["primitive"]), pads


def recessed_geometry(board, data, outlines):
    """Align the four inner U vertices with one approved notch, preserving both lead-ins."""
    mount = data["recessed"]
    ref = mount["ref"]
    if (len(outlines) != 1 or outlines[0]["ref"] != ref
            or not edge_profile(outlines[0].get("points_mm", []), board)):
        raise ValueError(f"{ref}: require one six-point U-shaped footprint outline")
    cut = board["edge_notches_mm"][mount["notch_index"]]
    perimeter = pcb.perimeter_mm(board)[:-1]
    corners = {(x, y) for x in cut[::2] for y in cut[1::2]}
    for i in range(1, len(perimeter) - 3):
        segment = perimeter[i:i + 4]
        if set(segment) == corners:
            break
    else:
        raise ValueError(f"{ref}: cannot locate notch on board")
    points = outlines[0]["points_mm"]
    for order in (points, points[::-1]):
        dx, dy = segment[0][0] - order[1][0], segment[0][1] - order[1][1]
        aligned = [(x + dx, y + dy) for x, y in order]
        if all(abs(x - u) < TOLERANCE and abs(y - v) < TOLERANCE
               for (x, y), (u, v) in zip(aligned[1:5], segment)):
            break
    else:
        raise ValueError(f"{ref}: footprint opening direction or dimensions differ from approved notch")
    # Each end must terminate strictly inside an adjacent straight board edge.
    for end, corner, neighbor in ((aligned[0], segment[0], perimeter[i - 1]),
                                  (aligned[-1], segment[-1], perimeter[(i + 4) % len(perimeter)])):
        axis = 0 if abs(corner[0] - neighbor[0]) > TOLERANCE else 1
        low, high = sorted((corner[axis], neighbor[axis]))
        if not low + TOLERANCE < end[axis] < high - TOLERANCE:
            raise ValueError(f"{ref}: footprint outline reaches a corner or neighboring notch")
    rest = [aligned[-1], *perimeter[i + 4:], *perimeter[:i], aligned[0]]
    values = [v / MM_PER_MIL for point in rest for v in point]
    return (dx, dy), [*values[:2], "L", *values[2:]]


def joined_outline(board, data, outlines):
    if "recessed" not in data:
        return None
    shift, path = recessed_geometry(board, data, outlines)
    if any(abs(v) > 0.0001 * MM_PER_MIL for v in shift):
        raise ValueError("Footprint outline does not meet the registered notch")
    return path


def layout_review(features, report, joined=None):
    outlines, pads = features
    validate_drc(report)
    owners = {item["primitive"]: item["ref"] for item in outlines}
    issues = []
    for index, violation in enumerate(report["violations"]):
        if violation["errorType"] == "No Connection":
            continue
        ids = [violation.get("obj1"), violation.get("obj2")]
        issue = dict(index=index, type=violation["errorType"],
                     outlines=[owners[k] for k in ids if k in owners],
                     pads=[pads[k] for k in ids if k in pads])
        if violation["errorType"] == "Safe Spacing":
            for field, name in (("minDistance", "actual_mm"), ("clearance", "required_mm")):
                if place.number(violation.get(field)):
                    issue[name] = round(violation[field] * 10 * MM_PER_MIL, 6)
        issues.append(issue)
    return dict(ok=(not outlines or joined is not None) and not issues, footprint_outlines=outlines,
                joined_path_mil=joined, issues=issues,
                unconnected_count=report["totalCount"] - len(issues))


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


def fixed_anchors(data, board, refs):
    fixed = dict(data.get("fixed_mm", {}))
    relative = data.get("edge_anchors_mm", {})
    check_fields(relative, set(), "edge_anchors_mm", refs)
    w, h = board["width_mm"], board["height_mm"]
    for ref, anchor in relative.items():
        check_fields(anchor, {"edge", "along", "inset"}, f"{ref} edge anchor")
        side, along, inset = anchor["edge"], anchor["along"], anchor["inset"]
        if (ref in fixed or not all(place.number(v) and v >= 0 for v in (along, inset))
                or side not in ("bottom", "right", "top", "left")):
            raise ValueError(f"{ref}: invalid or duplicate edge anchor")
        x, y = {"bottom": (along, inset), "top": (along, h - inset),
                "left": (inset, along), "right": (w - inset, along)}[side]
        if not 0 <= x <= w or not 0 <= y <= h:
            raise ValueError(f"{ref}: edge anchor outside board")
        fixed[ref] = [x, y]
    return fixed


def constraints(data, board, refs):
    check_fields(data, {"gap_mm", "edge_mm"}, "layout",
                 {"keepouts_mm", "groups", "fixed_mm", "edge_anchors_mm", "rotation_deg", "near", "recessed"})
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
    # clear() adds gap around each obstacle. Enforce at least edge_mm at every cut.
    extra = max(0, edge - gap)
    for l, b, r, t in board.get("edge_notches_mm", []):
        keepouts.append((l - extra, b - extra, r + extra, t + extra))
    for name in ("fixed_mm", "rotation_deg", "near"):
        check_fields(data.get(name, {}), set(), name, refs)
    for ref, point in data.get("fixed_mm", {}).items():
        if not isinstance(point, list) or len(point) != 2 or not all(place.number(v) for v in point):
            raise ValueError(f"{ref}: fixed_mm requires [x, y]")
    for ref, rotation in data.get("rotation_deg", {}).items():
        if type(rotation) is not int or rotation not in (0, 90, 180, 270):
            raise ValueError(f"{ref}: use 0, 90, 180 or 270 degrees")
    fixed = fixed_anchors(data, board, refs)
    if "recessed" in data:
        mount = data["recessed"]
        check_fields(mount, {"ref", "notch_index", "max_overhang_mm"}, "recessed")
        ref, index, limit = mount["ref"], mount["notch_index"], mount["max_overhang_mm"]
        cuts = board.get("edge_notches_mm", [])
        if (ref not in refs or ref in fixed or ref in regions or ref in data.get("near", {})
                or type(index) is not int or not 0 <= index < len(cuts)
                or not place.number(limit) or limit < 0):
            raise ValueError(f"{ref}: invalid recessed mount or conflicting constraints")
        l, b, r, t = cuts[index]
        regions[ref] = (-limit if l == 0 else edge, -limit if b == 0 else edge,
                        w + limit if r == w else w - edge, h + limit if t == h else h - edge)
    for ref, anchor in data.get("near", {}).items():
        if anchor not in refs or ref == anchor or ref in fixed:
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


def obstacles_for(ref, data, obstacles):
    mount = data.get("recessed")
    if not mount or ref != mount["ref"]:
        return obstacles
    index = len(data.get("keepouts_mm", [])) + mount["notch_index"]
    return obstacles[:index] + obstacles[index + 1:]


def plan(parts, board, data, pins, recessed_anchor=None):
    regions, obstacles = constraints(data, board, parts.keys())
    fixed, near = fixed_anchors(data, board, parts.keys()), data.get("near", {})
    if "recessed" in data:
        if recessed_anchor is None:
            raise ValueError("Require footprint geometry for recessed placement")
        fixed[data["recessed"]["ref"]] = recessed_anchor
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
        blockers = obstacles_for(ref, data, obstacles)
        points = ([fixed[ref]] if ref in fixed else
                  candidates(region, (l, b, r, t), blockers, gap, anchors))
        best = None
        for x, y in points:
            bounds = [x + l, y + b, x + r, y + t]
            if not clear(bounds, region, blockers, gap):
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
        if not clear(part["bounds"], regions[ref], obstacles_for(ref, data, obstacles), data["gap_mm"]):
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
    anchor = None
    if "recessed" in data:
        origins = {ref: dict(x=0, y=0, rotation=data.get("rotation_deg", {}).get(ref, part["rotation"]))
                   for ref, part in parts.items()}
        local, _ = footprint_features(original, snapshot["geometry"], origins, expected, board)
        anchor, _ = recessed_geometry(board, data, local)
    planned = plan(parts, board, data, spec[2], anchor)
    outlines, _ = footprint_features(original, snapshot["geometry"], planned, expected, board)
    joined = joined_outline(board, data, outlines)
    current(project, args.rules, data)
    if any(checksum(init.parent / name) != sha for name, sha in checks.items()):
        raise ValueError("PCB initialization changed during planning")
    result = {"ok": True, "status": "pcb_layout_planned", "revision": revision,
              "pcb_uuid": snapshot["id"], "eda_version": snapshot["version"],
              "rules_sha256": digest, "source_checksums": checks, "source_format": fmt,
              "layout_rules": data, "planned_mm": planned, "pcb_complete": False,
              "footprint_outlines": outlines, "joined_path_mil": joined}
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
    code = (f"const moves = {json.dumps(moves, allow_nan=False)};\n"
            f"const joinedPath = {json.dumps(joined, allow_nan=False)};\n" + CANVAS)
    path = target / source.name
    written, reopened = place.canvas_sessions(exe, path, groups, args.timeout, code)
    for state in (written, reopened):
        if state["id"] != snapshot["id"] or state["version"] != snapshot["version"]:
            raise ValueError("Board identity or editor version changed")
        pcb.verify_board(state, board, joined or outline, spec, expected, reopened=True)
        actual = verify(state["geometry"], planned, board, data)
    output, = target.rglob("*.epcb2")
    features = footprint_features(output, reopened["geometry"], actual, expected, board)
    verified = joined_outline(board, data, features[0])
    if verified and not pcb.same_outline(reopened["outline"][0], verified):
        raise ValueError("Board and footprint outlines do not close after reopening")
    review = layout_review(features, reopened["report"], reopened["outline"][0] if verified else None)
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
    status = "pcb_layout_verified" if review["ok"] else "pcb_layout_review"
    result.update(ok=fmt["ok"] and review["ok"], status=status if fmt["ok"] else "pcb_format_review",
                  mechanical=review, layout_drc=reopened["report"],
                  path=path.relative_to(project.root).as_posix(), actual_mm=actual, format=fmt,
                  checksums={p.relative_to(target).as_posix(): checksum(p) for p in evidence})
    receipt = target / "wishboard-pcb-layout.json"
    result["receipt"] = receipt.relative_to(project.root).as_posix()
    dump(receipt, result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: planned or verified, 1: layout or format review, 2: blocked.")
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
