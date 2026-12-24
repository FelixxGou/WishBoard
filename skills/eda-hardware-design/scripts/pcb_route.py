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


def routing_layers(board, rules):
    signals = [p["layer_id"] for p in pcb.stack_plan(board) if p["role"] == "signal"]
    ids = rules.get("routing_layer_ids", signals if rules["via_mm"] else [1])
    if (not isinstance(ids, list) or 1 not in ids
            or any(type(z) is not int or z not in signals for z in ids)
            or len(set(ids)) != len(ids) or (not rules["via_mm"] and ids != [1])):
        raise ValueError("routing_layer_ids must include top and only distinct signal layers. "
                         "Other layers require via_mm")
    return ids


def pair_settings(rules, board, widths):
    pairs = rules.get("differential_pairs", [])
    if not isinstance(pairs, list) or ("differential_pairs" in rules and not pairs):
        raise ValueError("differential_pairs must be a nonempty array")
    assigned = {}
    planes = {p["net"] for p in pcb.stack_plan(board) if p["net"]}
    for pair in pairs:
        check_fields(pair, {"nets", "gap_mm", "max_skew_mm", "layer_id"}, "differential pair",
                     {"min_coupled_mm"})
        if "min_coupled_mm" in pair and not positive(pair["min_coupled_mm"]):
            raise ValueError("min_coupled_mm must be positive")
        names = pair["nets"]
        if (not isinstance(names, list) or len(names) != 2
                or any(not isinstance(n, str) or n not in widths or n in planes or n in assigned for n in names)
                or names[0] == names[1] or widths[names[0]] != widths[names[1]]):
            raise ValueError("Pair needs two distinct unused signal nets of equal width")
        if type(pair["layer_id"]) is not int or pair["layer_id"] not in routing_layers(board, rules):
            raise ValueError("Differential pair requires an enabled signal layer")
        if (not positive(pair["gap_mm"]) or pair["gap_mm"] < rules["clearance_mm"]
                or not place.number(pair["max_skew_mm"]) or pair["max_skew_mm"] < 0):
            raise ValueError("Invalid differential pair clearance or skew")
        pitch = (widths[names[0]] * MIL + pair["gap_mm"]) / rules["grid_mm"]
        if abs(pitch - round(pitch)) > 1e-8 or pitch < 1:
            raise ValueError("Pair width plus gap must be an integer number of grid steps")
        assigned.update((name, pair) for name in names)
    if "impedance" in board:
        estimates = pcb.physical_plan(board, widths)["physical_plan"]["microstrip_estimates"]
        for target in estimates:
            pair = assigned.get(target["nets"][0])
            if (not pair or pair["nets"] != target["nets"] or "plane_inset_mm" not in rules
                    or "min_coupled_mm" not in pair
                    or pair["layer_id"] != target["layer_id"] or pair["gap_mm"] != target["gap_mm"]
                    or not math.isclose(widths[pair["nets"][0]] * MIL, target["width_mm"], abs_tol=1e-9)):
                raise ValueError("Controlled impedance requires matching differential geometry and reference pour")


def settings(rules, board, nets):
    if "impedance" in board and not rules.get("differential_pairs"):
        raise ValueError("Controlled impedance requires explicit differential routing")
    check_fields(rules, {"grid_mm", "clearance_mm", "edge_mm", "classes", "via_mm"},
                 "routing", {"keepouts_mm", "plane_inset_mm", "routing_layer_ids", "differential_pairs"})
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
    layers = routing_layers(board, rules)
    if (w / grid + 1) * (h / grid + 1) * len(layers) > 4000000:
        raise ValueError("Grid too fine for selected signal layers")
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
    if "plane_inset_mm" in rules:
        inset = rules["plane_inset_mm"]
        if not any(p["net"] for p in pcb.stack_plan(board, nets)) or not via:
            raise ValueError("Plane pours require registered plane nets and via_mm")
        if board.get("edge_notches_mm") or rules.get("keepouts_mm"):
            raise ValueError("Plane pours require a rectangular board without keepouts")
        if not positive(inset) or inset < edge or 2 * inset + via["diameter"] >= min(w, h):
            raise ValueError("Invalid plane_inset_mm for edge clearance or via size")
    pair_settings(rules, board, widths)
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


def plane_plan(board, rules):
    if "plane_inset_mm" not in rules:
        return []
    d = rules["plane_inset_mm"] / MIL
    w, h = board["width_mm"] / MIL, board["height_mm"] / MIL
    return [dict(net=p["net"], layer=p["layer_id"],
                 outline=["R", d, h - d, w - 2 * d, h - 2 * d, 0, 0])
            for p in pcb.stack_plan(board) if p["net"]]


class Grid:
    """Selected signal layers. Distances in mil, grid states are integer (x, y, layer)."""

    def __init__(self, board, rules, pads, widths):
        self.step = rules["grid_mm"] / MIL
        self.gap = rules["clearance_mm"] / MIL
        self.edge = rules["edge_mm"] / MIL
        self.w, self.h = board["width_mm"] / MIL, board["height_mm"] / MIL
        self.via = rules["via_mm"]
        self.layers = routing_layers(board, rules)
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
        self.planes = plane_plan(board, rules)
        if self.planes:
            self.inset = rules["plane_inset_mm"] / MIL

    def inside(self, x, y, radius):
        return min(x * self.step, y * self.step, self.w - x * self.step,
                   self.h - y * self.step) >= self.edge + radius

    def block(self, cells, box, margin):
        l, b, r, t = box
        step = self.step
        for x in range(max(0, math.ceil((l - margin) / step)), min(int(self.w / step), int((r + margin) / step)) + 1):
            for y in range(max(0, math.ceil((b - margin) / step)), min(int(self.h / step), int((t + margin) / step)) + 1):
                cells.add((x, y))

    def obstacles(self, net, partner=None):
        self.remaining.remove(net)
        if partner:
            self.remaining.remove(partner)
        self.blocked = {z: set() for z in self.layers}
        self.no_via = set()
        self.half = self.widths[net] / 2
        for box in self.notches:
            for layer in self.layers:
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
            if name != net and name != partner:
                for z in (self.layers if layer == 12 else (1,)):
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
            if (self.via and (x, y) not in self.no_via and self.inside(x, y, self.radius)
                    and all((x, y) not in self.blocked[k] for k in self.layers)):
                for layer in self.layers:
                    other = (x, y, layer)
                    if layer == z or g + 240 >= cost.get(other, math.inf):
                        continue
                    cost[other], parent[other] = g + 240, node
                    estimate = 10 * max(abs(x - goal[0]), abs(y - goal[1]))
                    heapq.heappush(queue, (g + 240 + estimate, g + 240, other))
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

    def route_pair(self, pair):
        """Route aligned banks through a shared straight corridor with 45-degree fanouts."""
        names, layer = pair["nets"], pair["layer_id"]
        self.obstacles(*names)
        anchors, opposite = {}, {}
        for name in names:
            anchors[name], opposite[name] = [], set()
            for net, z, box in self.pads:
                if net != name:
                    continue
                l, b, r, t = box
                if z != 1 or min(r - l, t - b) <= self.step * math.sqrt(2):
                    raise ValueError(f"{name}: differential pair requires top pads and a finer grid")
                anchors[name].append((round((l+r)/(2*self.step)), round((b+t)/(2*self.step))))
                self.block(opposite[name], box, self.half + self.gap)
            if len(anchors[name]) != 2:
                raise ValueError(f"{name}: differential pair requires exactly two pads per net")

        pitch = round((2 * self.half + pair["gap_mm"] / MIL) / self.step)
        via = layer != 1
        lead = math.ceil((self.radius + self.half + self.gap) / self.step) if via else 0
        for axis in (0, 1):
            # Work in longitudinal and transverse coordinates, then map back to board X/Y.
            def xy(u, v):
                return (u, v) if axis == 0 else (v, u)

            a, b = [sorted(xy(*p) for p in anchors[n]) for n in names]
            start, end = a[0][0], a[1][0]
            if start >= end or [start, end] != [p[0] for p in b]:
                continue
            low, high = (a, b) if a[0][1] < b[0][1] else (b, a)
            order = names if low is a else names[::-1]
            first = max(p[1] for p in low)
            last = min(p[1] for p in high) - pitch
            if first > last:
                continue
            banks = (low, high)
            offsets = [0, 0]
            if via:
                for side, sign in enumerate((1, -1)):
                    u = (start, end)[side]
                    if (high[side][1] - low[side][1]) * self.step < 2*self.radius + self.gap:
                        raise ValueError("Insufficient pad pitch for paired through vias")
                    for d in range(1, (end-start)//2):
                        points = [xy(u + sign*d, bank[side][1]) for bank in banks]
                        if all(p not in self.no_via and self.inside(*p, self.radius) for p in points):
                            offsets[side] = d
                            break
                    if not offsets[side]:
                        raise ValueError("No paired via sites outside pads")
            left, right = start + offsets[0] + lead, end - offsets[1] - lead
            if right <= left:
                continue
            # Moving the corridor changes both fanout lengths. Minimize skew first.
            def score(v):
                spans = [sum(abs(y - (v + i*pitch)) for _, y in bank) for i, bank in enumerate(banks)]
                return abs(spans[0] - spans[1]), abs(2*v - first - last), v

            for base in heapq.nsmallest(256, range(first, last + 1), key=score):
                if score(base)[0] * (math.sqrt(2)-1) * self.step * MIL > pair["max_skew_mm"] + 1e-9:
                    break
                paths = []
                lo, hi = left, right
                for i, bank in enumerate(banks):
                    y, dest = bank[0][1], bank[1][1]
                    center = base + i*pitch
                    lo, hi = max(lo, left + abs(center-y)), min(hi, right - abs(center-dest))
                    if lo >= hi or (hi-lo)*self.step*MIL + 1e-9 < pair.get("min_coupled_mm", 0):
                        break
                    path = []
                    for u in range(start, end + 1):
                        if u < left + abs(center-y):
                            v = y + (1 if i == 0 else -1) * max(0, u-left)
                        elif u > right - abs(center-dest):
                            v = dest + (1 if i == 0 else -1) * max(0, right-u)
                        else:
                            v = center
                        x, y0 = xy(u, v)
                        z = layer if start+offsets[0] <= u <= end-offsets[1] else 1
                        if via and u == start+offsets[0]:
                            path.append((x, y0, 1))
                        path.append((x, y0, z))
                        if via and u == end-offsets[1]:
                            path.append((x, y0, 1))
                    if not self.clear_pair_path(path, opposite[order[1-i]]):
                        break
                    paths.append(path)
                if len(paths) != 2:
                    continue
                old = self.holes.copy()
                for net, path in zip(order, paths):
                    self.add_branch(net, path)
                    self.copper.extend((*p, self.half) for p in path)
                for x, y in self.holes - old:
                    self.copper.extend((x, y, z, self.radius) for z in self.layers)
                return
        raise ValueError(f"{names}: no aligned pair corridor meeting spacing, skew and obstacle constraints")

    def clear_pair_path(self, path, other_pads):
        previous = None
        for x, y, z in path:
            blocked = self.blocked[z]
            if (not self.inside(x, y, self.half) or (x, y) in blocked
                    or (z == 1 and (x, y) in other_pads)):
                return False
            if previous:
                a, b, _ = previous
                if x != a and y != b and any(p in blocked or (z == 1 and p in other_pads)
                                              for p in ((a, y), (x, b))):
                    return False
            previous = x, y, z
        return True

    def connect_plane(self, net, tree, existing):
        def margin(point):
            x, y = (v * self.step for v in point)
            return min(x, y, self.w - x, self.h - y)

        required = self.inset + self.radius + self.gap
        if any(margin(p) >= required for p in existing):
            return
        candidates = {(x, y) for x, y, _ in tree if (x, y) not in self.no_via
                      and margin((x, y)) >= required}
        if not candidates:
            raise ValueError(f"{net}: no safe through via for inner plane")
        x, y = max(candidates, key=lambda p: (margin(p), p))
        self.add_branch(net, [(x, y, 1), (x, y, 2)])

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
        if any(p["net"] == net for p in self.planes):
            self.connect_plane(net, tree, self.holes - old_holes)
        self.copper.extend((x, y, z, self.half) for x, y, z in tree)
        for x, y in self.holes - old_holes:
            for z in self.layers:
                self.copper.append((x, y, z, self.radius))


def plan(board, rules, spec, rows):
    widths = settings(rules, board, spec[1])
    grid = Grid(board, rules, pad_boxes(rows, spec[2]), widths)
    for pair in rules.get("differential_pairs", []):
        grid.route_pair(pair)
    for net in widths:
        if net in grid.remaining:
            grid.route(net)
    result = {"tracks": grid.tracks, "vias": grid.vias}
    if grid.planes:
        result["planes"] = grid.planes
    return result


WRITE = """
const pours = eda.pcb_PrimitivePour;
const copperLayer = l => {
    const layer = l.getState_Layer();
    return layer === 1 || layer === 2 || (layer >= 15 && layer <= 44);
};
if (write) {
    if ((await pours.getAll()).length || (await eda.pcb_PrimitiveVia.getAll()).length ||
        (await eda.pcb_PrimitiveLine.getAll()).some(copperLayer))
        throw new Error("Existing copper found before routing");
    for (const [net,x,y,hole,diameter] of routing.vias) {
        if (!await eda.pcb_PrimitiveVia.create(net,x,y,hole,diameter))
            throw new Error("Via creation failed on " + net);
    }
    for (const [net,layer,width,x1,y1,x2,y2] of routing.tracks) {
        if (!await eda.pcb_PrimitiveLine.create(net,layer,x1,y1,x2,y2,width))
            throw new Error("Track creation failed on " + net);
    }
    if (routing.planes) {
        for (const {net,layer,outline} of routing.planes) {
            const polygon = eda.pcb_MathPolygon.createPolygon(outline);
            if (!polygon || !await pours.create(net,layer,polygon,'solid',false))
                throw new Error("Plane creation failed on " + net);
        }
        if ((await pours.rebuildAllCopperRegions()).length !== routing.planes.length)
            throw new Error("Incomplete plane rebuild");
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
    .filter(copperLayer)
    .map(l => [l.getState_Net(), l.getState_Layer(), l.getState_LineWidth(),
               l.getState_StartX(), l.getState_StartY(), l.getState_EndX(), l.getState_EndY()]);
const vias = (await eda.pcb_PrimitiveVia.getAll()).map(v => [
    v.getState_Net(), v.getState_X(), v.getState_Y(), v.getState_HoleDiameter(), v.getState_Diameter()
]);
const planes = [];
for (const p of await pours.getAll()) {
    const region = await p.getCopperRegion();
    planes.push({net:p.getState_Net(), layer:p.getState_Layer(),
        outline:p.getState_ComplexPolygon().getSource(), method:p.getState_PourFillMethod(),
        islands:p.getState_PreserveSilos(), fills:region && region.getState_Layer() === p.getState_Layer()
            && region.getState_PourPrimitiveId() === p.getState_PrimitiveId()
            ? region.getState_PourFills().length : 0});
}
const report = await drc.checkDetailed({includeGroups:true});
const rats = await pcb.getRatlines();
const snapshot = await (async () => {
""" + pcb.READ_BOARD + """
})();
return {...snapshot, geometry, pads, tracks, vias, planes, report, rats};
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


def pair_report(copper, rules):
    """Measure grid centerlines independently of segment direction and editor splits."""
    step = rules["grid_mm"]
    widths = {n: group["width_mm"] for group in rules["classes"] for n in group["nets"]}
    reports = []
    for pair in rules.get("differential_pairs", []):
        names, layer = pair["nets"], pair["layer_id"]
        width = widths[names[0]]
        pitch = round((width + pair["gap_mm"]) / step)
        paths = defaultdict(list)
        rows = [t for t in copper["tracks"] if t[0] in names]
        for (net, z, w, p, q), count in edges(rows, step / MIL).items():
            if count != 1 or w != round(width / MIL, 4) or z not in (1, layer):
                raise ValueError(f"{net}: unexpected pair layer, width or duplicate copper")
            paths[net].append((p, q, z))
        axes = {int(p[0] == q[0]) for path in paths.values() for p, q, _ in path
                if p[0] == q[0] or p[1] == q[1]}
        if len(axes) != 1:
            raise ValueError("Missing or unsupported differential trunk")
        axis, = axes
        lanes, lengths, stations = [], [], []
        for net in names:
            lane = [(*sorted((p, q), key=lambda v: v[axis]), z) for p, q, z in paths[net]]
            lane.sort(key=lambda row: row[0][axis])
            if not lane or any(a[1] != b[0] for a, b in zip(lane, lane[1:])):
                raise ValueError(f"{net}: disconnected or branched differential path")
            switches = [a[1] for a, b in zip(lane, lane[1:]) if a[2] != b[2]]
            vias = [(round(x * MIL / step), round(y * MIL / step))
                    for n, x, y, *_ in copper["vias"] if n == net]
            if (lane[0][2] != 1 or lane[-1][2] != 1 or len(switches) != (0 if layer == 1 else 2)
                    or sorted(switches) != sorted(vias)):
                raise ValueError(f"{net}: differential via mismatch")
            stations.append([v[axis] for v in switches])
            lengths.append(math.fsum(math.dist(p, q) for p, q, _ in lane) * step)
            lanes.append(lane)
        skew = abs(lengths[0] - lengths[1])
        if skew > pair["max_skew_mm"] + 1e-9 or len(lanes[0]) != len(lanes[1]) or stations[0] != stations[1]:
            raise ValueError("Unmatched differential lengths or via stations")
        coupled = []
        cross = 1 - axis
        for i, ((p, q, z), (a, b, k)) in enumerate(zip(*lanes)):
            if (z != k or p[axis] != a[axis] or (p[cross]-a[cross]) * (q[cross]-b[cross]) <= 0
                    or min(abs(p[cross]-a[cross]), abs(q[cross]-b[cross])) < pitch):
                raise ValueError("Pair polarity, layer or clearance mismatch")
            if z == layer and p[cross] == q[cross] and a[cross] == b[cross] and abs(p[cross]-a[cross]) == pitch:
                coupled.append(i)
        if (not coupled or coupled[-1] - coupled[0] + 1 != len(coupled)
                or len(coupled) * step + 1e-9 < pair.get("min_coupled_mm", 0)):
            raise ValueError("No continuous coupled trunk at the requested gap")
        coupled_mm = len(coupled) * step
        reports.append(dict(nets=names, layer_id=layer, width_mm=width,
                            gap_mm=round(pitch * step - width, 9), coupled_mm=round(coupled_mm, 9),
                            uncoupled_mm=[round(v - coupled_mm, 9) for v in lengths],
                            lengths_mm=[round(v, 9) for v in lengths], skew_mm=round(skew, 9),
                            vias_per_net=len(stations[0])))
    return reports


def verify_planes(actual, expected):
    actual = sorted(actual, key=lambda p: p["layer"])
    if len(actual) != len(expected):
        raise ValueError("Unexpected plane count")
    for p, q in zip(actual, expected):
        if (p["net"] != q["net"] or p["layer"] != q["layer"] or p["method"] != "solid"
                or p["islands"] is not False or type(p["fills"]) is not int or p["fills"] < 1
                or not pcb.same_outline(p["outline"], q["outline"])):
            raise ValueError(f"Incorrect or empty inner plane: {p}")


def verify_layer_receipt(report, board):
    rules, planned = report["rules"], report["planned_mil"]
    nets = {t[0] for t in planned["tracks"]}
    settings(rules, board, nets)
    if report.get("pair_measurements", []) != pair_report(planned, rules):
        raise ValueError("Differential pair receipt differs from planned geometry")
    layers = routing_layers(board, rules)
    if (report["stack_plan"] != pcb.stack_plan(board) or report["routing_layer_ids"] != layers
            or any(type(t[1]) is not int or t[1] not in layers for t in planned["tracks"])
            or report["via_count"] != len(planned["vias"])):
        raise ValueError("Routing evidence differs from registered stack, signal layers or via count")
    expected = plane_plan(board, rules)
    if planned.get("planes", []) != expected:
        raise ValueError("Plane evidence differs from registered board or routing rules")
    verify_planes(report.get("planes", []), expected)
    for p in expected:
        _, left, top, w, h, _, _ = p["outline"]
        if not any(net == p["net"] and min(x - left, left + w - x, top - y, y - top + h) >= diameter / 2
                   for net, x, y, _, diameter in planned["vias"]):
            raise ValueError(f"Missing plane via for {p['net']}")


def verify_copper(result, planned, step):
    verify_planes(result.get("planes", []), planned.get("planes", []))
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
    if snapshot["tracks"] or snapshot["vias"] or snapshot["planes"]:
        raise ValueError("Use an unrouted PCB layout without tracks, vias or pours")
    if boundary and "plane_inset_mm" in rules:
        raise ValueError("Plane pours do not support joined footprint outlines")
    features = read_features(source.parent, snapshot)
    review = placement.layout_review(features, snapshot["report"], boundary)
    if not review["ok"]:
        return dict(ok=False, status="pcb_layout_review", mechanical=review, pcb_complete=False,
                    baseline_drc=snapshot["report"], initial_ratlines=snapshot["rats"]["total"])
    routing = plan(board, rules, spec, snapshot["pads"])
    measurements = pair_report(routing, rules)
    placement.current(project, args.rules, rules)
    result = {"ok": True, "status": "pcb_routing_planned", "revision": revision,
              "stack_plan": pcb.stack_plan(board, spec[1]), "routing_layer_ids": routing_layers(board, rules),
              "layout_sha256": entry["sha256"], "rules": rules, "planned_mil": routing,
              "pair_measurements": measurements,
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
        if pair_report(state, rules) != measurements:
            raise ValueError("Differential pair readback differs from preview")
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
                  planes=reopened["planes"],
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
