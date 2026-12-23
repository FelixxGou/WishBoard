#!/usr/bin/env python3
"""Plan a grid-aligned schematic from the current BOM, pin assignments and library symbols."""

import argparse
from collections import defaultdict
from itertools import combinations
import json
import math
from pathlib import Path
import sys
import tempfile

from design_state import Project, load
from pinout_check import positions
import place
import probe
from requirements_check import check_fields, fingerprint
import schematic


# Conservative working area of the default landscape A4 drawing, in 10 mil.
AREA = (60, 220, 1100, 760)
SIDES = {"left": (-1, 0), "right": (1, 0), "top": (0, 1), "bottom": (0, -1)}
LOOKUP = place.LIBRARY_CODE + """
for (const item of items) await resolvePart(item);
return Object.fromEntries(Array.from(library, ([code, entry]) => [code, entry.shape]));
"""


def symbols(exe, items, timeout):
    with tempfile.TemporaryDirectory(prefix="wishboard-layout-") as folder:
        code = Path(folder) / "geometry.js"
        data = json.dumps(list(items.values()), allow_nan=False)
        code.write_text(f"const items = JSON.parse({json.dumps(data)});\n" + LOOKUP, encoding="utf-8")
        result = probe.invoke_headless(exe, code, {}, timeout)
    if not isinstance(result, dict) or set(result) != {i["lcsc"] for i in items.values()}:
        raise probe.ProbeError("Incomplete library geometry")
    return result


def rectangle(values, limit=None):
    if (not isinstance(values, (list, tuple)) or len(values) != 4
            or not all(place.number(v) for v in values)):
        raise ValueError("Expected four finite bounds [left, bottom, right, top]")
    l, b, r, t = values
    if l >= r or b >= t or (limit and not (limit[0] <= l and limit[1] <= b and r <= limit[2] and t <= limit[3])):
        raise ValueError(f"Invalid rectangle or outside working area: {values}")
    return tuple(values)


def orientations(shape):
    box = shape["box"]
    l, b, r, t = rectangle([box[k] for k in ("minX", "minY", "maxX", "maxY")])
    pins = {}
    for pad, x, y, side in shape["pins"]:
        if not pad or pad in pins or side not in SIDES or not place.number(x) or not place.number(y):
            raise ValueError(f"Invalid or ambiguous symbol pin: {pad!r}")
        pins[pad] = (x, y, *SIDES[side])
    if not pins:
        raise ValueError("Symbol has no pins")
    # Keep larger ICs upright. For two-terminal parts try all quarter turns, without mirroring.
    for angle in ((0, 90, 180, 270) if len(pins) == 2 else (0,)):
        offsets = {n: (*place.rotate(x, y, angle), *place.rotate(dx, dy, angle))
                   for n, (x, y, dx, dy) in pins.items()}
        points = [place.rotate(l, b, angle), place.rotate(r, t, angle), (0, 0)]
        points.extend((x, y) for x, y, _, _ in offsets.values())
        xs, ys = zip(*points)
        # Keep room for designator and value near the symbol.
        bounds = min(min(xs), -25), min(ys) - 12, max(max(xs), 25), max(ys) + 20
        yield angle, bounds, offsets


def constraints(rules, names, parts):
    check_fields(rules, set(), "rules", optional={"grid", "gap", "groups", "keepouts"})
    grid, gap = rules.get("grid", 10), rules.get("gap", 40)
    if type(grid) is not int or not 1 <= grid <= 50 or type(gap) is not int or not 10 <= gap <= 300:
        raise ValueError("Use integer grid 1..50 and gap 10..300 in 10 mil units")
    fixed, obstacles = {}, {name: [] for name in names}
    for kind in ("keepouts", "groups"):
        entries = rules.get(kind, [])
        if not isinstance(entries, list):
            raise ValueError(f"{kind} must be an array")
        for i, entry in enumerate(entries):
            fields = {"page", "bounds"} if kind == "keepouts" else {"page", "refs"}
            check_fields(entry, fields, kind, optional={"bounds"})
            page = entry["page"]
            if page not in obstacles:
                raise ValueError(f"Unknown page: {page}")
            bounds = rectangle(entry.get("bounds", AREA), AREA)
            if kind == "keepouts":
                obstacles[page].append(bounds)
                continue
            if not isinstance(entry["refs"], list) or not entry["refs"]:
                raise ValueError("A group requires a nonempty refs array")
            for ref in entry["refs"]:
                if ref not in parts or ref in fixed:
                    raise ValueError(f"Duplicate or unknown group member: {ref}")
                fixed[ref] = (page, bounds, i)
    return grid, gap, fixed, obstacles


def connectivity(pinout, parts, variants):
    nets, neighbors = defaultdict(list), defaultdict(list)
    for a in pinout["assignments"]:
        ref, pad = a["ref"], a["pad"]
        if ref not in parts or pad not in variants[parts[ref]["lcsc"]][0][2]:
            raise ValueError(f"Unknown network endpoint {ref}.{pad}")
        nets[a["net"]].append((ref, pad, a["direction"]))
    # Large shared rails should not dominate local signal pairs.
    for endpoints in nets.values():
        weight = 1 / max(1, len(endpoints) - 1)
        for (a, pa, da), (b, pb, db) in combinations(sorted(endpoints), 2):
            if a == b:
                continue
            flow = int(da == "out") - int(db == "out")
            neighbors[a].append((b, pa, pb, flow, weight))
            neighbors[b].append((a, pb, pa, -flow, weight))
    return nets, neighbors


def separated(a, b, gap):
    return (a[2] + gap <= b[0] or b[2] + gap <= a[0]
            or a[3] + gap <= b[1] or b[3] + gap <= a[1])


def candidates(bounds, region, obstacles, grid, gap, target, align):
    """Try grid lines at legal edges, adjacent symbols and connected pins."""
    l, b, r, t = bounds
    left, bottom, right, top = region
    up = lambda x: math.ceil(x / grid) * grid
    down = lambda x: math.floor(x / grid) * grid
    snap = lambda x: round(x / grid) * grid
    xs = {up(left-l), down(right-r), snap(target[0]), *(snap(x) for x, _ in align)}
    ys = {up(bottom-b), down(top-t), snap(target[1]), *(snap(y) for _, y in align)}
    for x1, y1, x2, y2 in obstacles:
        xs.update((down(x1-gap-r), up(x2+gap-l)))
        ys.update((down(y1-gap-t), up(y2+gap-b)))
    for x in sorted(xs):
        if x+l < left or x+r > right:
            continue
        for y in sorted(ys):
            if y+b < bottom or y+t > top:
                continue
            rect = (x+l, y+b, x+r, y+t)
            if all(separated(rect, other, gap) for other in obstacles):
                yield x, y, rect


def cost(x, y, pins, links, target):
    score = (abs(x-target[0]) + abs(y-target[1])) * (0.1 if links else 1)
    for (px, py, nx, ny), pad, flow, weight in links:
        ax, ay, dx, dy = pins[pad]
        vx, vy = px-x-ax, py-y-ay
        wire = abs(vx) + abs(vy) + (30 if vx and vy else 0)
        away = int(vx*dx + vy*dy <= 0) + int(vx*nx + vy*ny >= 0)
        score += weight * (wire + 75 * away + (80 if flow*vx < 0 else 0))
    return score


class NoSpace(ValueError):
    """No legal grid point for a component with the current occupied rectangles."""


def arrange(parts, pinout, pages, shapes, rules):
    try:
        return pack(parts, pinout, pages, shapes, rules, compact=False)
    except NoSpace:
        # A centered first part can bisect a narrow group. Try packing from its upper left.
        return pack(parts, pinout, pages, shapes, rules, compact=True)


def pack(parts, pinout, pages, shapes, rules, compact):
    if not pages or len(parts) < len(pages):
        raise ValueError("Each initialized page needs at least one component")
    grid, gap, fixed, obstacles = constraints(rules, pages, parts)
    variants = {code: list(orientations(json.loads(s))) for code, s in shapes.items()}
    nets, neighbors = connectivity(pinout, parts, variants)
    placed, absolute = {}, {}
    remaining = set(parts)
    counts = dict.fromkeys(pages, 0)

    def priority(ref):
        links = neighbors[ref]
        pins = variants[parts[ref]["lcsc"]][0][2]
        return (ref not in fixed, -sum(w for peer, *_, w in links if peer in placed),
                -len(pins), -len(links), ref)

    def cluster(ref):
        return fixed[ref][2] if ref in fixed else parts[ref]["role"]

    while remaining:
        ref = min(remaining, key=priority)
        best = None
        if ref in fixed:
            page, region, _ = fixed[ref]
            allowed = [page]
        else:
            region = AREA
            empty = [p for p in pages if not counts[p]]
            allowed = empty if len(empty) >= len(remaining) else list(pages)
        for page in allowed:
            links = [(absolute[other][peer], pad, flow, w)
                     for other, pad, peer, flow, w in neighbors[ref]
                     if other in placed and placed[other]["page"] == page]
            related = [row for other, row in placed.items()
                       if row["page"] == page and cluster(other) == cluster(ref)]
            target = ((region[0] + region[2]) / 2, (region[1] + region[3]) / 2)
            if compact:
                target = region[0], region[3]
            elif related:
                target = (related[0]["x"], related[0]["y"])
            page_cost = 20 * counts[page] - (100 if related else 0) - 800 * sum(link[-1] for link in links)
            if parts[ref]["role"] == page:
                page_cost -= 500
            for angle, bounds, pins in variants[parts[ref]["lcsc"]]:
                align = [(p[0] - pins[n][0], p[1] - pins[n][1]) for p, n, _, _ in links]
                for x, y, rect in candidates(bounds, region, obstacles[page], grid, gap, target, align):
                    score = page_cost + cost(x, y, pins, links, target)
                    key = (score, angle, -y, x, page)
                    if best is None or key < best[0]:
                        best = key, rect, pins
        if best is None:
            raise NoSpace(f"{ref}: no legal position found. Review page groups, usable area and spacing")
        (_, angle, neg_y, x, page), rect, pins = best
        y = -neg_y
        placed[ref] = dict(ref=ref, page=page, x=x, y=y, rotation=angle, mirror=False)
        absolute[ref] = {n: (x+px, y+py, dx, dy) for n, (px, py, dx, dy) in pins.items()}
        obstacles[page].append(rect)
        counts[page] += 1
        remaining.remove(ref)

    empty = [p for p in pages if not counts[p]]
    if empty:
        raise ValueError(f"Empty pages: {empty}. Review page groups")
    cross = [n for n, endpoints in nets.items() if len({placed[r]["page"] for r, *_ in endpoints}) > 1]
    report = {"page_counts": counts, "cross_page_nets": sorted(cross),
              "without_assignments": sorted(set(parts) - {a["ref"] for a in pinout["assignments"]})}
    return [placed[r] for r in sorted(placed)], report


def generate(exe, bom, pinout, pages, rules, timeout):
    items = place.library_items(bom, pinout)
    names = {p["name"]: p["uuid"] for p in pages if p["type"] == "schematic_page"}
    shapes = symbols(exe, items, timeout)
    rows, report = arrange(positions(bom), pinout, names, shapes, rules)
    layout = {"placement_sha256": bom["placement_sha256"], "components": rows,
              "auto": {"pages": names, "pinout_sha256": fingerprint(pinout),
                       "components_sha256": fingerprint(rows), "symbols": shapes,
                       "rules": rules, "rules_sha256": fingerprint(rules)}}
    place.prepare(bom, pinout, layout, pages)
    return layout, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Exit 0: planned, 1: EDA failure, 2: input or layout error.")
    parser.add_argument("--project", type=Path, required=True, help="Managed WishBoard project directory")
    parser.add_argument("--output", type=Path, required=True, help="New layout JSON relative to project root")
    parser.add_argument("--rules", type=Path, help="Optional page groups, keepouts, grid and gap JSON")
    parser.add_argument("--eda", help="Desktop executable name or path (default: search PATH)")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds per EDA operation (default: 90)")
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.timeout <= 3600:
            raise ValueError("--timeout must be between 1 and 3600 seconds")
        root, revision = schematic.preflight(args.project.expanduser())
        project = Project(root)
        _, receipt = place.blank_project(root, revision)
        output = project.file(args.output)
        if output.parent != root or output.suffix.lower() != ".json" or output.exists():
            raise ValueError("Use a new .json file directly under the project root")
        rules = load(args.rules) if args.rules else {}
        exe = probe.find_eda(args.eda)
        if probe.run_cli(exe, ["mode", "query"], args.timeout).get("mode") != "HALF_OFFLINE":
            raise probe.ProbeError("System library layout requires half-offline mode. No mode was changed")
        layout, report = generate(exe, project.read("bom"), project.read("pinout"),
                                  receipt["pages"], rules, args.timeout)
        if schematic.preflight(root) != (root, revision):
            raise ValueError("Pinout changed during layout")
        with output.open("x", encoding="utf-8") as f:
            json.dump(layout, f, ensure_ascii=False, indent=2)
    except (probe.ProbeError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "status": "blocked", "error": str(exc)}), file=sys.stderr)
        return 1 if isinstance(exc, probe.ProbeError) else 2
    print(json.dumps({"ok": True, "status": "layout_planned", "output": str(output),
                      "components": layout["components"], **report}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
