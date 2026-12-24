#!/usr/bin/env python3
"""Route a registered PCB layout locally with grid A* and verify a separate desktop copy."""

import argparse
from collections import Counter, defaultdict
import heapq
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

from design_state import Project, checksum, dump, load, validate_drc
from layout import rectangle
import pcb
import pcb_layout as placement
import place
import probe
from requirements_check import check_fields

MIL = placement.MM_PER_MIL
DIRECTIONS = ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1))


def positive(v):
    return place.number(v) and v > 0


def settings(rules, board, nets):
    check_fields(rules, {"grid_mm", "clearance_mm", "edge_mm", "classes", "via_mm"},
                 "routing", {"keepouts_mm"})
    grid, gap, edge = (rules[k] for k in ("grid_mm", "clearance_mm", "edge_mm"))
    if not all(positive(v) for v in (grid, gap, edge)) or gap < board["track_gap_mm"]:
        raise ValueError("Positive grid, edge and clearance at least the PCB track gap required")
    w, h = board["width_mm"], board["height_mm"]
    if grid < 0.001 or (w / grid + 1) * (h / grid + 1) > 2000000:
        raise ValueError("Grid too fine for local routing")
    via = rules["via_mm"]
    if via is not None:
        check_fields(via, {"diameter", "hole"}, "via_mm")
        if not all(positive(v) for v in via.values()) or via["hole"] >= via["diameter"]:
            raise ValueError("Require positive via hole smaller than diameter")
    widths = {}
    if not isinstance(rules["classes"], list) or not isinstance(rules.get("keepouts_mm", []), list):
        raise ValueError("classes and keepouts_mm must be arrays")
    for group in rules["classes"]:
        check_fields(group, {"name", "nets", "width_mm"}, "routing class")
        width = group["width_mm"]
        if not positive(width) or not board["track_mm"]["min"] <= width <= board["track_mm"]["max"]:
            raise ValueError("Class width outside registered track range")
        if (not isinstance(group["name"], str) or not group["name"].strip()
                or not isinstance(group["nets"], list) or not group["nets"]):
            raise ValueError("Each routing class requires a name and nets")
        for net in group["nets"]:
            if net not in nets or net in widths:
                raise ValueError(f"Unknown or duplicate network: {net}")
            widths[net] = width / MIL
    if widths.keys() != set(nets):
        raise ValueError(f"Missing routing classes for {sorted(set(nets) - widths.keys())}")
    for box in rules.get("keepouts_mm", []):
        rectangle(box, (0, 0, w, h))
    return widths


def pad_boxes(rows, pins):
    boxes = []
    seen = set()
    for ref, pin, net, x, y, layer, shape, angle, hole in rows:
        key = ref, pin
        if key in seen or key not in pins or net != (pins[key] or ""):
            raise ValueError(f"Duplicate, unknown or misconnected pad {key}")
        seen.add(key)
        if (layer not in (1, 12) or (layer == 12) != bool(hole)
                or not all(place.number(v) for v in (x, y, angle))
                or abs(angle - round(angle / 90) * 90) > 1e-6
                or shape[0] not in ("OVAL", "RECT", "ELLIPSE")
                or not positive(shape[1]) or not positive(shape[2])):
            raise ValueError(f"Unsupported pad geometry at {key}")
        w, h = shape[1:3] if round(angle / 90) % 2 == 0 else shape[2:0:-1]
        boxes.append((net, layer, (x - w / 2, y - h / 2, x + w / 2, y + h / 2)))
    if seen != pins.keys():
        raise ValueError(f"Missing pads: {sorted(pins.keys() - seen)}")
    return sorted(boxes)


class Grid:
    """Two outside copper layers. Distances are in mil, grid states are integer (x, y, layer)."""

    def __init__(self, board, rules, pads, widths):
        self.step = rules["grid_mm"] / MIL
        self.gap = rules["clearance_mm"] / MIL
        self.edge = rules["edge_mm"] / MIL
        self.w, self.h = board["width_mm"] / MIL, board["height_mm"] / MIL
        self.via = rules["via_mm"]
        self.radius = self.via["diameter"] / (2 * MIL) if self.via else 0
        self.widths = widths
        self.pads = pads
        self.keepouts = [[v / MIL for v in box] for box in rules.get("keepouts_mm", [])]
        self.notches = [[v / MIL for v in box] for box in board.get("edge_notches_mm", [])]
        self.copper = []
        self.holes = set()
        self.remaining = set(widths)
        self.tracks = []
        self.vias = []

    def inside(self, x, y, radius):
        return min(x * self.step, y * self.step, self.w - x * self.step,
                   self.h - y * self.step) >= self.edge + radius

    def block(self, cells, box, margin):
        l, b, r, t = box
        step = self.step
        for x in range(max(0, math.ceil((l - margin) / step)), min(int(self.w / step), int((r + margin) / step)) + 1):
            for y in range(max(0, math.ceil((b - margin) / step)), min(int(self.h / step), int((t + margin) / step)) + 1):
                cells.add((x, y))

    def obstacles(self, net):
        self.remaining.remove(net)
        self.blocked = {1: set(), 2: set()}
        self.no_via = set()
        self.half = self.widths[net] / 2
        for box in self.notches:
            for layer in (1, 2):
                self.block(self.blocked[layer], box, self.half + self.edge + self.step / 2)
            if self.via:
                self.block(self.no_via, box, self.radius + self.edge)
        for name, layer, box in self.pads + [("", 12, k) for k in self.keepouts]:
            # Reserve exits at the ends of narrow unconnected leads, then release them.
            if layer == 1 and name in self.remaining:
                l, b, r, t = box
                reach = 2 * self.radius + self.gap + self.step / 2
                if t - b > 2.5 * (r - l):
                    box = l, b - reach, r, t + reach
                elif r - l > 2.5 * (t - b):
                    box = l - reach, b, r + reach, t
            if name != net:
                for z in ((1, 2) if layer == 12 else (1,)):
                    self.block(self.blocked[z], box, self.half + self.gap)
            if self.via:
                self.block(self.no_via, box, self.radius + self.gap)
        for x, y, z, radius in self.copper:
            a, b = x * self.step, y * self.step
            box = a, b, a, b
            self.block(self.blocked[z], box, radius + self.half + self.gap + self.step / 2)
            if self.via:
                self.block(self.no_via, box, radius + self.radius + self.gap + self.step / 2)

    def block_via(self, x, y):
        a, b = x * self.step, y * self.step
        self.block(self.no_via, (a, b, a, b), self.radius * 2 + self.gap)

    def path(self, start, goal, tree):
        # A nearby tree node guides the search. Any earlier contact on the same layer also connects.
        queue = [(0, 0, start)]
        cost, parent = {start: 0}, {start: None}
        while queue:
            _, g, node = heapq.heappop(queue)
            if g != cost[node]:
                continue
            if node in tree:
                path = []
                while node is not None:
                    path.append(node)
                    node = parent[node]
                return path
            if len(cost) > 400000:
                raise ValueError("Search budget exceeded. Review grid or layout")
            x, y, z = node
            prev = parent[node]
            blocked = self.blocked[z]
            for dx, dy in DIRECTIONS:
                a, b = x + dx, y + dy
                if (a, b) in blocked or not self.inside(a, b, self.half):
                    continue
                if dx and dy and ((a, y) in blocked or (x, b) in blocked):
                    continue
                turn = prev and prev != (x - dx, y - dy, z)
                total = g + (14 if dx and dy else 10) + (6 if turn else 0)
                nxt = (a, b, z)
                if total >= cost.get(nxt, math.inf):
                    continue
                cost[nxt], parent[nxt] = total, node
                u, v = abs(a - goal[0]), abs(b - goal[1])
                estimate = 10 * max(u, v) + 4 * min(u, v) + (150 if z != goal[2] else 0)
                heapq.heappush(queue, (total + estimate, total, nxt))
            other = (x, y, 3 - z)
            if (self.via and (x, y) not in self.no_via and (x, y) not in self.blocked[3 - z]
                    and self.inside(x, y, self.radius) and g + 240 < cost.get(other, math.inf)):
                cost[other], parent[other] = g + 240, node
                heapq.heappush(queue, (g + 240 + 10 * max(abs(x - goal[0]), abs(y - goal[1])), g + 240, other))
        return None

    def add_branch(self, net, path):
        # Preserve junctions but collapse consecutive collinear grid steps.
        last = None
        for (x, y, z), (a, b, layer) in zip(path, path[1:]):
            if layer != z:
                if (x, y) in self.no_via:
                    raise ValueError(f"{net}: adjacent vias violate spacing")
                self.holes.add((x, y))
                self.block_via(x, y)
                self.vias.append([net, x * self.step, y * self.step,
                                  self.via["hole"] / MIL, 2 * self.radius])
                last = None
            else:
                direction = a - x, b - y
                if direction == last:
                    self.tracks[-1][-2:] = [a * self.step, b * self.step]
                else:
                    self.tracks.append([net, z, self.widths[net], x * self.step, y * self.step,
                                        a * self.step, b * self.step])
                last = direction

    def route(self, net):
        self.obstacles(net)
        old_holes = self.holes.copy()
        pending = []
        for name, _, (l, b, r, t) in self.pads:
            if name != net:
                continue
            x, y = round((l + r) / (2 * self.step)), round((b + t) / (2 * self.step))
            if (not self.inside(x, y, self.half) or (x, y) in self.blocked[1]
                    or min(r - l, t - b) <= self.step * math.sqrt(2)):
                raise ValueError(f"{net}: pad escape blocked or grid too coarse at {x}, {y}")
            pending.append((x, y, 1))
        if len(pending) < 2 or len(set(pending)) != len(pending):
            raise ValueError(f"{net}: require at least two distinct pad anchors")
        tree = {pending.pop(0)}
        while pending:
            _, start, goal = min(((x - u)**2 + (y - v)**2, (x, y, 1), (u, v, z))
                                 for x, y, _ in pending for u, v, z in tree)
            path = self.path(start, goal, tree)
            if not path:
                raise ValueError(f"{net}: no path from {start}. Review routing order, keepouts and grid")
            self.add_branch(net, path)
            tree.update(path)
            pending.remove(start)
        self.copper.extend((x, y, z, self.half) for x, y, z in tree)
        for x, y in self.holes - old_holes:
            for z in (1, 2):
                self.copper.append((x, y, z, self.radius))


def plan(board, rules, spec, rows):
    widths = settings(rules, board, spec[1])
    grid = Grid(board, rules, pad_boxes(rows, spec[2]), widths)
    for net in widths:
        grid.route(net)
    return {"tracks": grid.tracks, "vias": grid.vias}


WRITE = """
if (write) {
    if ((await eda.pcb_PrimitiveVia.getAll()).length ||
        (await eda.pcb_PrimitiveLine.getAll()).some(l => [1,2,15,16].includes(l.getState_Layer())))
        throw new Error("Existing copper found before routing");
    for (const [net,x,y,hole,diameter] of routing.vias) {
        if (!await eda.pcb_PrimitiveVia.create(net,x,y,hole,diameter))
            throw new Error("Via creation failed on " + net);
    }
    for (const [net,layer,width,x1,y1,x2,y2] of routing.tracks) {
        if (!await eda.pcb_PrimitiveLine.create(net,layer,x1,y1,x2,y2,width))
            throw new Error("Track creation failed on " + net);
    }
    await active(id);
    if (!await pcb.save()) throw new Error("PCB save failed");
}
"""
INSPECT = """
const pads = [];
for (const c of await components.getAll()) {
    for (const p of await c.getAllPins()) {
        pads.push([c.getState_Designator(), p.getState_PadNumber(), p.getState_Net(),
                   p.getState_X(), p.getState_Y(), p.getState_Layer(), p.getState_Pad(),
                   p.getState_Rotation(), p.getState_Hole()]);
    }
}
const tracks = (await eda.pcb_PrimitiveLine.getAll())
    .filter(l => [1,2,15,16].includes(l.getState_Layer()))
    .map(l => [l.getState_Net(), l.getState_Layer(), l.getState_LineWidth(),
               l.getState_StartX(), l.getState_StartY(), l.getState_EndX(), l.getState_EndY()]);
const vias = (await eda.pcb_PrimitiveVia.getAll()).map(v => [
    v.getState_Net(), v.getState_X(), v.getState_Y(), v.getState_HoleDiameter(), v.getState_Diameter()
]);
const report = await drc.checkDetailed({includeGroups:true});
const rats = await pcb.getRatlines();
const snapshot = await (async () => {
""" + pcb.READ_BOARD + """
})();
return {...snapshot, geometry, pads, tracks, vias, report, rats};
"""
CANVAS = place.CANVAS_CODE + pcb.OPEN_BOARD + WRITE + placement.MEASURE + INSPECT


def edges(tracks, step):
    """Count grid edges independently of line orientation and editor splits at junctions."""
    result = Counter()
    for net, layer, width, x, y, u, v in tracks:
        coords = [x, y, u, v]
        ax, ay, bx, by = points = [round(c / step) for c in coords]
        if any(abs(c - i * step) > 0.00011 for c, i in zip(coords, points)):
            raise ValueError(f"{net}: off-grid copper on layer {layer}")
        dx, dy = bx - ax, by - ay
        n = max(abs(dx), abs(dy))
        if not n or abs(dx) not in (0, n) or abs(dy) not in (0, n):
            raise ValueError(f"{net}: empty or unsupported line")
        for _ in range(n):
            nxt = ax + dx // n, ay + dy // n
            result[(net, layer, round(width, 4), *sorted(((ax, ay), nxt)))] += 1
            ax, ay = nxt
    return result


def verify_copper(result, planned, step):
    if edges(result["tracks"], step) != edges(planned["tracks"], step):
        raise ValueError("Copper differs from the planned layer, net, width or path")
    # Via getters on 4.1.128 return tenths of a mil.
    def vias(rows):
        return Counter((net, *(round(v, 1) for v in values)) for net, *values in rows)
    if vias(result["vias"]) != vias(planned["vias"]):
        raise ValueError("Via count, positions, networks or diameters changed")


def checks(result):
    report, rats = result["report"], result["rats"]
    validate_drc(report)
    if (rats["hasMore"] is not False or not isinstance(rats["items"], list)
            or rats["total"] != len(rats["items"])):
        raise ValueError("Incomplete ratline report")
    return report["state"] == "passed" and not rats["items"]


def verified_copy(source, folder, layout):
    if (source.parent.resolve() != source.parent or
            any(p.is_symlink() or p.resolve() != p for p in source.parent.rglob("*"))):
        raise ValueError("Use a layout without filesystem links")
    shutil.copytree(source.parent, folder, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("wishboard-pcb-layout.json"))
    for name, sha in layout["checksums"].items():
        path = folder / name
        if not path.resolve().is_relative_to(folder) or checksum(path) != sha:
            raise ValueError(f"Layout changed before routing: {name}")
    return folder / source.name


def run(args):
    if args.timeout <= 0:
        raise ValueError("Timeout must be positive")
    project = Project(args.project)
    _, board, outline, spec, expected, digest, _ = pcb.preflight(project, routing=True)
    flow = project.read("plan")["board_flow"]
    entry = project.current["task/" + flow["placement"]]
    layout = project.read("task/" + flow["placement"])
    if (layout.get("status") != "pcb_layout_verified" or layout["ok"] is not True
            or layout["rules_sha256"] != digest or layout["receipt"] != entry["path"]
            or layout["path"] not in entry["files"] or layout["format"]["ok"] is not True):
        raise ValueError("Require the current verified and reviewed PCB layout")
    source = project.file(layout["path"])
    rules = load(args.rules)
    settings(rules, board, spec[1])
    revision = project.state["revision"]
    target = project.root / f"pcb-routed-r{revision:04d}"
    if target.exists() and not args.plan_only:
        raise ValueError(f"Preserve existing {target.name}. Do not replay writes")
    exe = probe.find_eda(args.eda)
    groups = [{"page": k, "name": v} for k, v in project.read("erc")["pages"].items()]

    boundary = placement.joined_outline(board, layout["layout_rules"], layout.get("footprint_outlines", []))

    def verify(result):
        if result["id"] != layout["pcb_uuid"]:
            raise ValueError("Wrong PCB")
        pcb.verify_board(result, board, boundary or outline, spec, expected, reopened=True)
        placement.verify(result["geometry"], layout["actual_mm"], board, layout["layout_rules"])
        return checks(result)

    def read_features(folder, state):
        board_file, = folder.rglob("*.epcb2")
        features = placement.footprint_features(board_file, state["geometry"], layout["actual_mm"], expected, board)
        joined = placement.joined_outline(board, layout["layout_rules"], features[0])
        if joined and not pcb.same_outline(state["outline"][0], joined):
            raise ValueError("Recessed footprint and board outline no longer match")
        return features

    with tempfile.TemporaryDirectory(prefix="wishboard-route-") as temp:
        path = verified_copy(source, Path(temp).resolve() / "inspect", layout)
        params = {"groups": groups, "write": False, "projectId": probe.project_uuid(path),
                  "timeout": args.timeout * 1000}
        snapshot = probe.invoke_headless(exe, "const groups = __CLI__.args.groups;\n" + CANVAS,
                                         params, args.timeout, path.as_posix())
    verify(snapshot)
    if snapshot["tracks"] or snapshot["vias"]:
        raise ValueError("Use an unrouted PCB layout without existing copper tracks or vias")
    features = read_features(source.parent, snapshot)
    review = placement.layout_review(features, snapshot["report"], boundary)
    if not review["ok"]:
        return dict(ok=False, status="pcb_layout_review", mechanical=review, pcb_complete=False,
                    baseline_drc=snapshot["report"], initial_ratlines=snapshot["rats"]["total"])
    routing = plan(board, rules, spec, snapshot["pads"])
    placement.current(project, args.rules, rules)
    result = {"ok": True, "status": "pcb_routing_planned", "revision": revision,
              "layout_sha256": entry["sha256"], "rules": rules, "planned_mil": routing,
              "baseline_drc": snapshot["report"], "initial_ratlines": snapshot["rats"]["total"],
              "pcb_complete": False}
    if args.plan_only:
        return result
    target.mkdir()
    args.created = target.name
    path = verified_copy(source, target, layout)
    code = f"const routing = {json.dumps(routing, allow_nan=False)};\n" + CANVAS
    written, reopened = place.canvas_sessions(exe, path, groups, args.timeout, code)
    for state in (written, reopened):
        verify(state)
        if sorted(state["pads"]) != sorted(snapshot["pads"]):
            raise ValueError("Pad geometry or connectivity changed")
        verify_copper(state, routing, rules["grid_mm"] / MIL)
    output, = target.rglob("*.epcb2")
    if boundary:
        read_features(target, reopened)
    fmt = pcb.validate_format(exe, output, args.timeout, reopened["id"], reopened["version"])
    placement.current(project, args.rules, rules)
    export = target / "routed.enet"
    with export.open("x", encoding="utf-8") as stream:
        stream.write(reopened["netlist"])
    ok = checks(reopened) and fmt["ok"]
    files = [path, output, export, *target.rglob("*.esch2")]
    receipt = target / "wishboard-pcb-routing.json"
    result.update(ok=ok, status="pcb_routing_verified" if ok else "pcb_routing_review",
                  eda_version=reopened["version"], pcb_uuid=reopened["id"], format=fmt,
                  track_count=len(reopened["tracks"]), via_count=len(reopened["vias"]),
                  drc=reopened["report"], ratlines=reopened["rats"], path=path.relative_to(project.root).as_posix(),
                  receipt=receipt.relative_to(project.root).as_posix(),
                  checksums={f.relative_to(target).as_posix(): checksum(f) for f in files})
    dump(receipt, result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: OK, 1: review findings, 2: blocked.")
    parser.add_argument("--project", type=Path, required=True, help="WishBoard project with registered PCB layout")
    parser.add_argument("--rules", type=Path, required=True, help="Routing constraints JSON in mm")
    parser.add_argument("--plan-only", action="store_true", help="Plan paths without writing copper")
    parser.add_argument("--eda", help="Desktop executable override")
    parser.add_argument("--timeout", type=int, default=150, help="Seconds per EDA operation")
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
