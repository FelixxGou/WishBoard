#!/usr/bin/env python3
"""Route and label confirmed schematic connections in a new copy, then verify labels, NC and netlist."""

import argparse
from collections import defaultdict
import heapq
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unicodedata

from design_state import Project, checksum, load
import layout
import netlist_check
import place
import probe
import schematic


ATTRIBUTE_CODE = place.CANVAS_CODE + r"""
const attrs = eda.sch_PrimitiveAttribute;
async function readLabels(created = []) {
    const owners = new Map(), values = new Map();
    for (const part of await parts.getAll("part", false))
        owners.set(part.getState_PrimitiveId(), {kind:"part", owner:part.getState_Designator()});
    for (const w of await eda.sch_PrimitiveWire.getAll())
        owners.set(w.getState_PrimitiveId(), {kind:"net", owner:w.getState_Net(), lines:w.getState_Line()});
    // New wires can be absent from getAll() until save, but their attributes exist already.
    for (const [id, net] of created) owners.set(id, {kind:"net", owner:net});
    const all = await attrs.getAll();
    for (const a of all) {
        const parent = a.getState_ParentPrimitiveId();
        if (!values.has(parent)) values.set(parent, new Map());
        values.get(parent).set(a.getState_Key(), a.getState_Value());
    }
    const result = [];
    for (const a of all) {
        const parent = a.getState_ParentPrimitiveId(), owner = owners.get(parent);
        if (!owner || !(a.getState_KeyVisible() || a.getState_ValueVisible())) continue;
        const key = a.getState_Key(), value = a.getState_Value() ?? "";
        const display = a.getState_ValueVisible() ? value.replace(/=\{([^{}]+)\}/g,
            (raw, k) => values.get(parent).get(k) || raw) : "";
        const text = (a.getState_KeyVisible() ? key + ": " : "") + display;
        if (!text) continue;
        result.push({...owner, parent, key, value, text, id:a.getState_PrimitiveId(), x:a.getState_X(),
            y:a.getState_Y(), size:a.getState_FontSize(), align:a.getState_AlignMode(),
            rotation:a.getState_Rotation()});
    }
    return result;
}
"""

WIRE_CODE = ATTRIBUTE_CODE + """
function onWire(lines, x, y) {
    const coords = lines.flat();
    for (let i = 0; i + 3 < coords.length; i += 4) {
        const [a,b,c,d] = coords.slice(i, i + 4);
        if (Math.min(a,c) <= x && x <= Math.max(a,c) && Math.min(b,d) <= y && y <= Math.max(b,d))
            return true;
    }
    return false;
}
async function checkLabels(labels, created) {
    const actual = await readLabels(created);
    if (actual.length !== labels.length) {
        const keys = rows => rows.map(a => a.kind + "/" + a.owner + "/" + a.key).join(", ");
        throw new Error("Visible attributes " + (apply ? "before placement" : "on readback") +
            " differ. Expected " + keys(labels) + ", found " + keys(actual));
    }
    for (const label of labels) {
        const {kind, owner, key, value, text, x, y, size, align} = label;
        const matches = actual.filter(a => a.kind === kind && a.owner === owner && a.key === key &&
            (kind !== "net" || (created ? a.parent === created[label.route][0] :
                a.x === x && a.y === y && onWire(a.lines, x, y))));
        const a = matches[0];
        if (matches.length !== 1 || a.value !== value || a.text !== text)
            throw new Error("Changed or ambiguous attribute " + owner + "." + key);
        if (created) {
            if (!await attrs.modify(a.id, {x, y, rotation:0, alignMode:align, fontSize:size}))
                throw new Error("Cannot position " + owner + "." + key);
        } else if (a.x !== x || a.y !== y || a.rotation !== 0 || a.align !== align || a.size !== size)
            throw new Error("Label position or style mismatch: " + JSON.stringify(a));
    }
}

const wires = eda.sch_PrimitiveWire;
const result = [], pending = [], markers = [];
function requireSource(response, label) {
    if (response?.ok !== true || !response.value)
        throw new Error(label + ": " + (response?.error?.code ?? "invalid Source response"));
    return response.value;
}
// Validate every page before writing, including pages with no routed nets.
for (const {page, name, items, nc} of groups) {
    await open(page);
    const rows = await parts.getAll("part", false);
    if (items.length !== rows.length) throw new Error("Different component count on " + page);
    for (const row of rows) {
        const ref = row.getState_Designator(), id = row.getState_PrimitiveId();
        const item = items.find(v => v.ref === ref);
        if (!item || item.id !== id || item.mpn !== row.getState_ManufacturerId() ||
            item.lcsc !== row.getState_SupplierId() || item.symbol_id !== row.getState_Symbol()?.uuid)
            throw new Error("Unexpected component " + ref);
        const pins = await parts.getAllPinsByPrimitiveId(id);
        if (pins.length !== item.pins.length || item.pins.some(p => !pins.some(q =>
            q.pinNumber === p.number && q.x === p.x && q.y === p.y && q.rotation === p.rotation)))
            throw new Error("Pin geometry changed on " + ref);
        for (const pin of pins) {
            const target = nc.some(v => v.ref === ref && v.pin === pin.pinNumber);
            const label = ref + "." + pin.pinNumber;
            if (typeof pin.noConnected !== "boolean" || !pin.primitiveId)
                throw new Error("Missing NC state or pin ID on " + label);
            if (pin.noConnected && !target)
                throw new Error("Unexpected NC on connected pin " + label);
            if (write && target && !pin.noConnected) {
                const sch = current.data.map(x => x.schematic ?? x)
                    .find(s => s.page?.some(p => p.uuid === page));
                if (!sch?.name) throw new Error("Missing schematic for " + name);
                pending.push({projectId, schematicName:sch.name, pageName:name,
                              primitiveId:id, pinId:pin.primitiveId, noConnect:true});
            }
        }
    }
    if (write && (await wires.getAll()).length) throw new Error("Page already contains wiring");
}
if (pending.length && (typeof eda.sch_SourcePin?.setNoConnect !== "function" ||
    typeof eda.sch_SourceDocument?.waitForPersistReady !== "function" ||
    typeof doc.waitForAllDocsConsistent !== "function"))
    throw new Error("Desktop client lacks NC or synchronization APIs");
for (const {page, routes, labels} of groups) {
    if (write && (routes.length || labels.length)) {
        await open(page);
        const created = [];
        for (const {net, lines} of routes) {
            await active(page);
            const w = await wires.create(lines, net);
            if (!w) throw new Error("Cannot create wire " + net);
            created.push([w.getState_PrimitiveId(), net]);
        }
        await active(page);
        await checkLabels(labels, created);
        if (!await doc.save()) throw new Error("Cannot save " + page);
    }
}
// Finish all canvas saves before applying Source updates. Never save a stale canvas over them.
if (pending.length) {
    for (const target of pending) {
        const state = requireSource(await eda.sch_SourcePin.setNoConnect(target), "NC " + target.pinId);
        if (state.primitiveId !== target.primitiveId || state.pinId !== target.pinId ||
            state.noConnect !== true) throw new Error("NC response mismatch on " + target.pinId);
    }
    const disk = requireSource(await eda.sch_SourceDocument.waitForPersistReady(
        {projectId, timeoutMs:remaining()}), "NC persistence");
    if (disk.notApplicable || disk.pendingDocs?.length)
        throw new Error("NC changes not persisted to the local project");
    if ((await doc.waitForAllDocsConsistent({timeoutMs:remaining()}))?.ok !== true)
        throw new Error("NC canvas synchronization incomplete");
}
for (const {page, items, labels} of groups) {
    await open(page);
    await checkLabels(labels);
    for (const {ref, id, pins} of items) {
        const actual = await parts.getAllPinsByPrimitiveId(id);
        if (actual?.length !== pins.length) throw new Error("Incomplete NC readback for " + ref);
        for (const p of actual) {
            if (typeof p.noConnected !== "boolean") throw new Error("Unknown NC state on " + ref);
            if (p.noConnected) markers.push({page, ref, pin:p.pinNumber, x:p.x, y:p.y, pin_id:p.primitiveId});
        }
    }
    for (const w of await wires.getAll()) {
        result.push({page, net:w.getState_Net(), line:w.getState_Line()});
    }
}
if (write) return {wires:result, markers, markedPages:pending.map(t => t.pageName)};
const file = await eda.sch_ManufactureData.getNetlistFile("verified", "JLCEDA");
if (!file) throw new Error("Could not export the schematic netlist");
return {wires:result, markers, netlist:await file.text()};
"""


def bounds(a, b, margin=0):
    return (min(a[0], b[0])-margin, min(a[1], b[1])-margin,
            max(a[0], b[0])+margin, max(a[1], b[1])+margin)


def intersects(a, b):
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def inside(p):
    l, b, r, t = layout.AREA
    return l <= p[0] <= r and b <= p[1] <= t


def distance(a, b):
    return abs(a[0]-b[0]) + abs(a[1]-b[1])


def simplify(points):
    path = []
    for p in points:
        if path and p == path[-1]:
            continue
        if len(path) >= 2:
            a, b = path[-2:]
            if a[0] == b[0] == p[0] or a[1] == b[1] == p[1]:
                path.pop()
        path.append(p)
    return [v for xy in path for v in xy]


def connect(start, tree, axes, blocks):
    """Find a rectilinear path to the existing tree, charging for each turn."""
    if start in tree:
        return [start]
    xs, ys = axes
    root = (xs.index(start[0]), ys.index(start[1]), None)
    costs = {root: 0}
    previous = {root: None}
    queue = [(0, 0, root)]
    limits = tuple((min(values), max(values)) for values in zip(*tree))
    while queue:
        _, cost, state = heapq.heappop(queue)
        if cost != costs[state]:
            continue
        i, j, direction = state
        point = xs[i], ys[j]
        if point in tree:
            path = []
            while state is not None:
                i, j, _ = state
                path.append((xs[i], ys[j]))
                state = previous[state]
            return path[::-1]
        for u, v, axis in ((i-1,j,0), (i+1,j,0), (i,j-1,1), (i,j+1,1)):
            if not (0 <= u < len(xs) and 0 <= v < len(ys)):
                continue
            neighbor = xs[u], ys[v]
            new = cost + distance(point, neighbor) + (20 if direction not in (axis, None) else 0)
            key = u, v, axis
            if new >= costs.get(key, float("inf")):
                continue
            edge = bounds(point, neighbor)
            if any(intersects(edge, box) for box in blocks):
                continue
            estimate = sum(max(lo-x, 0, x-hi) for x, (lo, hi) in zip(neighbor, limits))
            costs[key], previous[key] = new, state
            heapq.heappush(queue, (new + estimate, new, key))
    raise ValueError("No clear route. Review component positions and routing space")


class RoutingConflict(ValueError):
    def __init__(self, net, reason):
        self.net = net
        super().__init__(f"{net}: {reason}")


def route_groups(terminals, label_nets):
    """Keep adjacent same-side pins on one local trunk, separate distant named endpoints."""
    chunks = {}
    for net, leads in terminals.items():
        if net not in label_nets:
            chunks[net, 0] = [(p, end) for p, end, _ in leads]
            continue
        sides = defaultdict(list)
        for p, end, ref in leads:
            dx, dy = end[0] - p[0], end[1] - p[1]
            sides[ref, dx, dy, p[0] if dx else p[1]].append((p, end))
        index = 0
        for side in sorted(sides):
            previous = None
            for p, end in sorted(sides[side]):
                if previous is None or distance(p, previous) > 10:
                    index += 1
                    chunks[net, index] = []
                chunks[net, index].append((p, end))
                previous = p
    return chunks


def route_page(obstacles, terminals):
    # Keep original fractional coordinates in both axes, including all pin exits.
    l, b, r, t = layout.AREA
    axes = [set(range(l, r+1, 10)), set(range(b, t+1, 10))]
    leads = []
    for net, pins in terminals.items():
        for pin, exit_point in pins:
            if not inside(pin) or not inside(exit_point):
                raise ValueError(f"{net}: pin or exit outside the routing area")
            segment = bounds(pin, exit_point)
            if any(other != net and intersects(segment, box) for other, box in leads):
                raise ValueError(f"{net}: pin exit conflicts with another net")
            leads.append((net, bounds(pin, exit_point, 2)))
            for axis, coordinate in zip(axes, exit_point):
                axis.add(coordinate)
    axes = [sorted(axis) for axis in axes]
    order = sorted(terminals, key=lambda n: (-len(terminals[n]), n))
    # Try the blocked net first, only during planning. Never repeat a desktop write.
    tried = set()
    while True:
        tried.add(tuple(order))
        try:
            return route_order(obstacles, terminals, axes, leads, order)
        except RoutingConflict as exc:
            order = [exc.net] + [n for n in order if n != exc.net]
            if len(tried) >= 4 or tuple(order) in tried:
                raise


def route_order(obstacles, terminals, axes, leads, order):
    routes, occupied = [], list(obstacles)
    for net in order:
        entries = sorted(terminals[net])
        start, first = entries.pop(0)
        tree = {first}
        lines = []
        blocks = occupied + [box for other, box in leads if net != other]
        while entries:
            end, last = min(entries, key=lambda pair: min(distance(pair[1], p) for p in tree))
            entries.remove((end, last))
            try:
                path = connect(last, tree, axes, blocks)
            except ValueError as exc:
                raise RoutingConflict(net, exc) from exc
            lines.append(simplify([end, *path] + ([] if lines else [start])))
            tree.update(path)
        if not lines:
            # A named stub joins other pages through the schematic's net name.
            lines.append(simplify([start, first]))
        for line in lines:
            points = list(zip(line[::2], line[1::2]))
            occupied.extend(bounds(a, b, 2) for a, b in zip(points, points[1:]))
        record = {"net": net[0] if isinstance(net, tuple) else net, "lines": lines}
        if len(terminals[net]) == 1:
            record["stub"] = True
        routes.append(record)
    return routes


def label_box(text, x, y, size, align):
    """Conservative text extents in schematic units, using the editor's nine anchor modes."""
    if not text or not text.isprintable():
        raise ValueError(f"Unsupported label text: {text!r}")
    units = sum(1.1 if unicodedata.east_asian_width(c) in "WF" or c in "MW@" else 0.8 for c in text)
    width, height = max(1, units) * size + 4, size * 1.5 + 2
    col, row = divmod(align - 1, 3)
    left, top = x - col * width / 2, y + row * height / 2
    return left, top - height, left + width, top


def net_anchors(edges):
    # Attach the native name to the wire. Also try outward alignments for short stubs.
    for a, b in sorted(edges, key=lambda edge: -distance(*edge)):
        mid = tuple((x + y) / 2 for x, y in zip(a, b))
        horizontal = a[1] == b[1]
        for p in (mid, a, b):
            for align in ((6, 4, 3, 9, 1, 7) if horizontal else (2, 8, 3, 9, 1, 7)):
                yield p[0], p[1], align


def part_anchors(box, text, size, above, *, stack=True):
    l, b, r, t = box
    cx, cy = (l+r)/2, (b+t)/2
    w, h = label_box(text, 0, 0, size, 3)[2:]
    # Stack both lines beside a tall symbol so a vertical lead cannot separate them.
    if stack and t - b > r - l:
        for x, align in ((r + 6, 2), (l - 6, 8)):
            yield x, cy + (10 if above else -10), align
    for offset in (0, 1, 2):
        dy = 4 + h/2 + offset*(h+3)
        for y in ((t+dy, b-dy) if above else (b-dy, t+dy)):
            for x in (cx, cx-w/4, cx+w/4):
                yield x, y, 5
        for x in (r+4+w/2, l-4-w/2):
            yield x, cy + (offset-1)*(h+3), 5


def stub_extensions(a, b):
    """Extend a named lead straight or turn once at its exit for a staggered label."""
    dx = (b[0] > a[0]) - (b[0] < a[0])
    dy = (b[1] > a[1]) - (b[1] < a[1])
    for u, v in ((dx, dy), (-dy, dx), (dy, -dx)):
        for length in range(10, 101, 10):
            end = b[0] + length*u, b[1] + length*v
            if not inside(end):
                break
            yield end, bool(u != dx or v != dy)


def plan_labels(group, boxes, obstacles):
    edges = [[(tuple(line[i:i+2]), tuple(line[i+2:i+4]))
              for line in route["lines"] for i in range(0, len(line)-2, 2)] for route in group["routes"]]
    lines = [(index, bounds(a, b), bounds(a, b, 2))
             for index, pairs in enumerate(edges) for a, b in pairs]
    placed, used = [], list(boxes.values()) + obstacles

    def assign(row, anchors, size, region, extra=None):
        for x, y, align in anchors:
            if row["kind"] == "part":
                x, y = round(x), round(y)
            box = label_box(row["text"], x, y, size, align)
            if not (region[0] <= box[0] and region[1] <= box[1]
                    and box[2] <= region[2] and box[3] <= region[3]):
                continue
            if any(intersects(box, block) for block in used):
                continue
            # The anchor may touch its wire, but a bend or branch must not cross the text.
            interior = bounds(box[:2], box[2:], -0.01)
            if extra and intersects(interior, extra):
                continue
            if any(intersects(interior, line) if row.get("route") == index
                   else intersects(box, margin) for index, line, margin in lines):
                continue
            placed.append(dict(row, x=x, y=y, size=size, align=align, bounds=box))
            used.append(bounds(box[:2], box[2:], 2))
            return True
        return False

    for index, route in sorted(enumerate(group["routes"]), key=lambda pair: (-len(pair[1]["net"]), pair[1]["net"])):
        net = route["net"]
        row = dict(kind="net", owner=net, key="Name", value=net, text=net, route=index)
        if assign(row, net_anchors(edges[index]), 8, layout.AREA):
            continue
        if route.get("stub"):
            a, b = edges[index][0]
            found = False
            for end, turn in stub_extensions(a, b):
                extension = bounds(b, end)
                if (any(intersects(extension, box) for box in used)
                        or any(i != index and intersects(extension, box) for i, _, box in lines)):
                    continue
                if assign(row, net_anchors([(b, end)]), 8, layout.AREA, extension):
                    route["lines"] = [[*a, *b, *end] if turn else [*a, *end]]
                    lines.append((index, extension, bounds(b, end, 2)))
                    found = True
                    break
            if found:
                continue
        raise ValueError(f"No clear label position for {net} near {edges[index][0][0]}. Review layout spacing")
    multi_pin = {item["ref"] for item in group.get("items", []) if len(item["pins"]) > 2}
    seen = set()
    for row in sorted(group.get("attributes", []), key=lambda a: (
            a["key"] != "Designator", -len(a["text"]), a["owner"], a["key"])):
        ref = row["owner"]
        if row["kind"] != "part" or ref not in boxes or (ref, row["key"]) in seen:
            raise ValueError(f"Unexpected or duplicate visible attribute on {ref}")
        seen.add((ref, row["key"]))
        above = row["key"] == "Designator"
        size = 10 if above else 8
        anchors = part_anchors(boxes[ref], row["text"], size, above, stack=ref not in multi_pin)
        if not assign(row, anchors, size, group.get("regions", {}).get(ref, layout.AREA)):
            raise ValueError(f"No clear label position for {ref}.{row['key']}. Review layout spacing")
    return placed


def read_attributes(exe, source, groups, timeout):
    """Inspect a disposable copy. Opening a registered placement can change its files."""
    with tempfile.TemporaryDirectory(prefix="wishboard-labels-") as temp:
        path = shutil.copytree(source.parent, Path(temp).resolve() / "preview") / source.name
        pages = [{"page": g["page"], "name": g["name"]} for g in groups]
        code = "const groups = __CLI__.args.groups;\n" + ATTRIBUTE_CODE + """
const visible = {};
for (const {page} of groups) {
    await open(page);
    visible[page] = (await readLabels()).map(({kind,owner,key,value,text}) =>
        ({kind,owner,key,value,text}));
}
return visible;
"""
        params = dict(groups=pages, projectId=probe.project_uuid(path), timeout=timeout * 1000)
        visible = probe.invoke_headless(exe, code, params, timeout, path.as_posix())
        for group in groups:
            group["attributes"] = visible[group["page"]]


def plan(groups, shapes, requirements, pinout, label_nets=()):
    refs, nets, expected = netlist_check.parse_requirements(requirements)
    unknown = set(label_nets) - nets
    if unknown:
        raise ValueError(f"Unknown label networks: {sorted(unknown)}")
    components = {item["ref"]: item for group in groups for item in group["items"]}
    pins = {(ref, pin["number"]) for ref, row in components.items() for pin in row["pins"]}
    if len(pins) != sum(len(row["pins"]) for row in components.values()):
        raise ValueError("Duplicate pin numbers cannot identify a unique wire or NC endpoint")
    if refs != components.keys() or not nets or pins != expected.keys():
        raise ValueError(f"Cover every placed reference and pin with nets or explicit NC. "
                         f"Different references: {sorted(refs ^ components.keys())}, "
                         f"different pins: {sorted(pins ^ expected.keys())}")
    for device in pinout["devices"]:
        for pad in device["pads"]:
            key = device["ref"], pad["pad"]
            if pad["reserved"] and expected.get(key) is not None:
                raise ValueError(f"Connection on reserved pin: {key}")
    for row in pinout["assignments"]:
        key = row["ref"], row["pad"]
        if expected.get(key) != row["net"]:
            raise ValueError(f"Connection differs from registered pinout: {key}")
    for name, endpoints in requirements["nets"].items():
        if len(endpoints) < 2 or name != name.strip() or not name.isprintable():
            raise ValueError(f"Check network name and provide at least two endpoints: {name!r}")

    for group in groups:
        boxes, terminals = {}, defaultdict(list)
        group["nc"] = []
        keepouts = list(group.get("keepouts", []))
        for item in group["items"]:
            shape = json.loads(shapes[item["lcsc"]])
            box = shape["box"]

            def point(x, y):
                dx, dy = place.rotate(x, y, item["rotation"])
                return item["x"] + (-dx if item["mirror"] else dx), item["y"] + dy

            ref = item["ref"]
            boxes[ref] = bounds(point(box["minX"], box["minY"]), point(box["maxX"], box["maxY"]), 2)
            offsets = {number: point(x, y) for number, x, y, _ in shape["pins"]}
            for pin in item["pins"]:
                key = ref, pin["number"]
                p = pin["x"], pin["y"]
                if key[1] not in offsets or distance(p, offsets[key[1]]) > 1e-6:
                    raise ValueError(f"Symbol pin differs from placement: {key}")
                net = expected[key]
                if net is None:
                    marker = bounds(p, p, 3)
                    if not inside(marker[:2]) or not inside(marker[2:]):
                        raise ValueError(f"NC outside the routing area: {key}")
                    if any(intersects(marker, other) for other in keepouts):
                        raise ValueError(f"Overlapping NC or keepout at {key}")
                    keepouts.append(marker)
                    group["nc"].append({"ref": ref, "pin": key[1], "x": p[0], "y": p[1]})
                    continue
                if pin["rotation"] not in (0, 90, 180, 270):
                    raise ValueError(f"Unsupported pin rotation: {key}")
                dx, dy = place.rotate(10, 0, int(pin["rotation"]))
                terminals[net].append((p, (p[0]+dx, p[1]+dy), ref))
        for net, leads in terminals.items():
            for p, end, owner in leads:
                if any(intersects(bounds(p, end), box) for box in keepouts):
                    raise ValueError(f"{net}: exit crosses NC or keepout on {owner}")
                if any(intersects(bounds(p, end), box) for ref, box in boxes.items() if ref != owner):
                    raise ValueError(f"{net}: exit blocked on {owner}")
                if any(intersects(bounds(end, end), box) for box in boxes.values()):
                    raise ValueError(f"{net}: exit inside symbol at {end}")
        chunks = route_groups(terminals, label_nets)
        group["routes"] = route_page(list(boxes.values()) + keepouts, chunks)
        group["labels"] = plan_labels(group, boxes, keepouts)
        for route in group["routes"]:
            route.pop("stub", None)
    return groups


def verify_markers(groups, written, reopened):
    expected = {(g["page"], m["ref"], m["pin"]): (m["x"], m["y"]) for g in groups for m in g["nc"]}
    previous = None
    for result in (written, reopened):
        ids, seen = {}, set()
        for marker in result["markers"]:
            key = marker["page"], marker["ref"], marker["pin"]
            identity = marker["page"], marker.get("pin_id")
            if (key in ids or not marker.get("pin_id") or identity in seen
                    or expected.get(key) != (marker["x"], marker["y"])):
                raise probe.ProbeError(f"Unexpected NC marker or coordinates: {key}")
            ids[key] = marker["pin_id"]
            seen.add(identity)
        if ids.keys() != expected.keys():
            raise probe.ProbeError(f"Missing NC markers: {sorted(expected.keys() - ids.keys())}")
        if previous is not None and previous != ids:
            raise probe.ProbeError("NC pin IDs changed after reopening")
        previous = ids


def segments(groups, actual=None):
    """Compare covered intervals even if the editor splits a trunk at a junction."""
    spans = defaultdict(list)

    def add(page, net, a, b):
        if a == b or (a[0] != b[0] and a[1] != b[1]):
            raise probe.ProbeError(f"Invalid wire segment on {net}")
        axis = int(a[0] == b[0])
        spans[page, net, axis, a[1-axis]].append(sorted((a[axis], b[axis])))

    if actual is None:
        for group in groups:
            for route in group["routes"]:
                for line in route["lines"]:
                    for i in range(0, len(line)-2, 2):
                        add(group["page"], route["net"], line[i:i+2], line[i+2:i+4])
    else:
        for wire in actual:
            line = wire["line"]
            if not line:
                raise probe.ProbeError("Missing wire geometry")
            for flat in (line if isinstance(line[0], list) else [line]):
                if not flat or len(flat) % 4 or not all(map(place.number, flat)):
                    raise probe.ProbeError("Invalid wire geometry")
                for i in range(0, len(flat), 4):
                    add(wire["page"], wire["net"], flat[i:i+2], flat[i+2:i+4])
    merged = defaultdict(list)
    for key, intervals in spans.items():
        result = merged[key]
        for low, high in sorted(intervals):
            if result and low <= result[-1][1]:
                result[-1][1] = max(result[-1][1], high)
            else:
                result.append([low, high])
    return merged


def prepare(root, revision, requirements, exe, timeout, label_nets=()):
    project = Project(root)
    folder = root / f"placed-r{revision:04d}"
    if folder.resolve() != folder or any(f.resolve() != f for f in folder.rglob("*")):
        raise ValueError("Use a local placement folder without links")
    receipt = load(folder / "wishboard-placement.json")
    source = root / receipt["path"]
    bom, pinout = project.read("bom"), project.read("pinout")
    if (source.parent != folder or list(folder.glob("*.eprj3")) != [source] or not source.is_file()
            or receipt["status"] != "components_placed" or receipt["pinout_revision"] != revision
            or receipt["project_uuid"] != probe.project_uuid(source)
            or receipt["placement_sha256"] != bom["placement_sha256"]):
        raise ValueError("Placement copy does not match the current project and design BOM")
    pages = {f.relative_to(folder).as_posix(): checksum(f) for f in folder.rglob("*.esch2")}
    if not pages or pages != receipt["placed_files"]:
        raise ValueError("Placed pages changed. Preserve existing edits and review placement")
    items = place.library_items(bom, pinout)
    init = load(root / f"eda-r{revision:04d}" / "wishboard-init.json")
    groups = [{"page": p["uuid"], "name": p["name"], "items": []}
              for p in init["pages"] if p["type"] == "schematic_page"]
    by_page = {group["page"]: group for group in groups}
    if receipt["components"].keys() != items.keys():
        raise ValueError("Placement references differ from current BOM")
    for ref, item in receipt["components"].items():
        if item["ref"] != ref or any(item[k] != items[ref][k] for k in ("lcsc", "mpn", "footprint")):
            raise ValueError(f"{ref}: placement identity mismatch")
        by_page[item["page"]]["items"].append(item)
    if probe.run_cli(exe, ["mode", "query"], timeout).get("mode") != "HALF_OFFLINE":
        raise probe.ProbeError("System library wiring requires half-offline mode")
    shapes = layout.symbols(exe, items, timeout)
    for row in receipt["sources"]:
        if json.loads(shapes[items[row["ref"]]["lcsc"]])["uuid"] != row["symbol_uuid"]:
            raise ValueError(f"Symbol changed on {row['ref']}")
    _, _, fixed, keepouts = layout.constraints(receipt.get("layout_rules", {}),
                                               [g["name"] for g in groups], items)
    for group in groups:
        group["regions"] = {ref: box for ref, (name, box, _) in fixed.items() if name == group["name"]}
        group["keepouts"] = keepouts[group["name"]]
    read_attributes(exe, source, groups, timeout)
    return source, pages, plan(groups, shapes, requirements, pinout, label_nets)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Exit 0: success, 1: EDA or netlist failure, 2: input or plan error.")
    parser.add_argument("--project", type=Path, required=True, help="Managed WishBoard project directory")
    parser.add_argument("--connections", type=Path, required=True, help="Confirmed components, nets and NC JSON")
    parser.add_argument("--plan-only", action="store_true", help="Preview paths, visible labels and NC markers without changing the project")
    parser.add_argument("--label-net", action="append", default=[], metavar="NET",
                        help="Use separate named branches for this confirmed net (repeatable)")
    parser.add_argument("--eda", help="Desktop executable name or path")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds per EDA operation")
    args = parser.parse_args(argv)
    folder = None
    try:
        if not 1 <= args.timeout <= 3600:
            raise ValueError("--timeout must be between 1 and 3600 seconds")
        root, revision = schematic.preflight(args.project.expanduser())
        target = root / f"wired-r{revision:04d}"
        if target.exists() and not args.plan_only:
            raise ValueError(f"Inspect existing wiring copy first: {target}")
        requirements = load(args.connections)
        expected = netlist_check.parse_requirements(requirements)
        exe = probe.find_eda(args.eda)
        label_nets = sorted(set(args.label_net))
        source, pages, groups = prepare(root, revision, requirements, exe, args.timeout, label_nets)
        routes = {g["name"]: g["routes"] for g in groups}
        labels = {g["name"]: g["labels"] for g in groups}
        if args.plan_only:
            print(json.dumps({"ok": True, "status": "wiring_planned", "routes": routes, "labels": labels,
                              "label_nets": label_nets,
                              "nc_markers": [{**m, "page": g["page"]} for g in groups for m in g["nc"]]}))
            return 0
        if schematic.preflight(root) != (root, revision):
            raise ValueError("Pinout changed during planning")
        target.mkdir()
        folder = target
        shutil.copytree(source.parent, folder, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("wishboard-placement.json"))
        path = folder / source.name
        written, reopened = place.canvas_sessions(exe, path, groups, args.timeout, WIRE_CODE)
        verify_markers(groups, written, reopened)
        planned = segments(groups)
        for result in (written, reopened):
            if not result.get("wires") or segments(groups, result["wires"]) != planned:
                raise probe.ProbeError("Wire geometry or names differ from the planned routes")
        files = place.validate_pages(exe, path, args.timeout)
        changed = {Path(k).stem.casefold() for k, digest in files.items() if pages.get(k) != digest}
        routed = {g["name"].casefold() for g in groups if g["routes"]}
        routed.update(name.casefold() for name in written["markedPages"])
        if files.keys() != pages.keys() or not routed.issubset(changed):
            raise probe.ProbeError("One or more routed pages did not persist")
        export = folder / "verified.enet"
        with export.open("x", encoding="utf-8", newline="") as stream:
            stream.write(reopened["netlist"])
        actual = netlist_check.parse_netlist(netlist_check.read_json(export))
        comparison = netlist_check.compare(*expected, *actual)
        if not comparison["ok"] or actual[1].keys() != expected[2].keys():
            error = {"ok": False, "status": "blocked", "directory": str(folder),
                     "error": "Netlist mismatch", "differences": comparison["differences"],
                     "unexpected_pins": sorted(actual[1].keys() - expected[2].keys())}
            print(json.dumps(error), file=sys.stderr)
            return 1
        if schematic.preflight(root) != (root, revision):
            raise ValueError("Pinout changed during wiring")
        connections = folder / "connections.json"
        with connections.open("x", encoding="utf-8") as stream:
            json.dump(requirements, stream, ensure_ascii=False, indent=2)
        result = {"ok": True, "status": "wiring_verified", "schematic_complete": False,
                  "path": path.relative_to(root).as_posix(), "pinout_revision": revision,
                  "routes": routes, "labels": labels, "label_nets": label_nets, "nc_markers": reopened["markers"],
                  "wired_files": files, "comparison": comparison,
                  "checksums": {p.name: checksum(p) for p in (path, export, connections)}}
        with (folder / "wishboard-wiring.json").open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
    except (probe.ProbeError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        error = {"ok": False, "status": "blocked", "error": str(exc)}
        if folder:
            error.update(directory=str(folder), next_action="Inspect retained copy. Do not replay writes.")
        print(json.dumps(error), file=sys.stderr)
        return 1 if folder or isinstance(exc, probe.ProbeError) else 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
