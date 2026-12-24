#!/usr/bin/env python3
"""Initialize a fresh PCB copy from registered WishBoard schematic and rules evidence."""

import argparse
import json
import math
from pathlib import Path
import re
import shutil
import sys
import tempfile

from design_state import Project, checksum, dump, load
from layout import rectangle
import netlist_check
import place
import probe
from requirements_check import check_fields, read_json


def perimeter_mm(rules):
    """Walk the four sides counterclockwise, replacing each opening with three segments."""
    w, h = rules["width_mm"], rules["height_mm"]
    cuts = rules.get("edge_notches_mm", [])
    if not isinstance(cuts, list):
        raise ValueError("edge_notches_mm must be an array of rectangles")
    sides = [[], [], [], []]
    seen = []
    # Keep distinct vertices separated after desktop rounding to 0.0001 mil.
    tolerance = 0.00001
    for cut in cuts:
        l, b, r, t = rectangle(cut, (0, 0, w, h))
        edges = (b == 0, r == w, t == h, l == 0)
        if sum(edges) != 1:
            raise ValueError(f"Notch must touch exactly one board edge: {cut}")
        if any(0 < gap < tolerance for gap in (l, b, w - r, h - t, r - l, t - b)):
            raise ValueError(f"Notch below coordinate precision: {cut}")
        if any(max(x1 - r, l - x2, y1 - t, b - y2) < tolerance for x1, y1, x2, y2 in seen):
            raise ValueError(f"Overlapping or touching edge notches: {cut}")
        seen.append(cut)
        side = edges.index(True)
        corners = [(l, b), (l, t), (r, t), (r, b)]
        start = (-side) % 4
        order = (l, b, -r, -t)[side]
        sides[side].append((order, corners[start:] + corners[:start]))

    path = [(0, 0)]
    for openings, end in zip(sides, [(w, 0), (w, h), (0, h), (0, 0)]):
        for _, points in sorted(openings):
            path.extend(points)
        path.append(end)
    return path


def board_outline(rules):
    points = perimeter_mm(rules)
    if len(points) == 5:
        w, h = rules["width_mm"] / 0.0254, rules["height_mm"] / 0.0254
        return ["R", 0, h, w, h, 0, 0]
    return [0, 0, "L", *(v / 0.0254 for point in points[1:] for v in point)]


def validate_rules(rules):
    check_fields(rules, {"width_mm", "height_mm", "copper_layers", "track_mm", "track_gap_mm"},
                 "rules", {"edge_notches_mm"})
    track = rules["track_mm"]
    check_fields(track, {"min", "preferred", "max"}, "track_mm")
    if type(rules["copper_layers"]) is not int or rules["copper_layers"] not in (2, 4):
        raise ValueError("copper_layers must be 2 or 4")
    dimensions = {k: rules[k] for k in ("width_mm", "height_mm", "track_gap_mm")}
    for name, value in {**track, **dimensions}.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a finite positive number")
        if value < 0.00001 or not math.isfinite(value / 0.0254):
            raise ValueError(f"{name} outside supported PCB coordinate precision")
    if not track["min"] <= track["preferred"] <= track["max"]:
        raise ValueError("Require min <= preferred <= max for track_mm")
    if min(rules["width_mm"], rules["height_mm"]) <= max(track["preferred"], rules["track_gap_mm"]):
        raise ValueError("Board dimensions must exceed track width and gap")
    return board_outline(rules)


def preflight(project, *, routing=False):
    project.verify()
    if not project.wired() or {"proposal", "plan_proposal", "candidate", "pcb"} & project.current.keys():
        raise ValueError("Require registered wiring, no pending revisions and no registered PCB")
    if any("decision" not in project.current[k] for k in ("brief", "plan")):
        raise ValueError("Renew legacy approvals first")
    flow = project.read("plan")["board_flow"]
    stage = "routing" if routing else "placement"
    if not flow or flow[stage] in project.completed():
        raise ValueError(f"Require an approved board plan before {stage}")
    project.ready(flow[stage])
    if not {flow["rules"], flow["schematic_check"]} <= project.completed():
        raise ValueError("Complete schematic checks and register PCB rules first")
    entry = project.current["schematic"]
    bom = project.read("bom")
    if bom["grade"] != "schematic" or bom["coverage"]["schematic_revision"] != entry["revision"]:
        raise ValueError("Require a verified schematic BOM for the current revision")
    project.check_erc_evidence(project.file(project.current["task/" + flow["schematic_check"]]["path"]))
    key = "task/" + flow["rules"]
    rules = project.read(key)
    outline = validate_rules(rules)
    path = project.file(entry["path"])
    folder = path.parent
    if (path.suffix.lower() != ".eprj3" or list(folder.rglob("*.eprj3")) != [path]
            or any(p.is_symlink() or p.resolve() != p for p in folder.rglob("*"))):
        raise ValueError("Expected a single local wired .eprj3 project without links")
    pcbs = list(folder.rglob("*.epcb2"))
    if len(pcbs) != 1:
        raise ValueError("Expected a single blank PCB from schematic initialization")
    records = pcbs[0].read_text("utf-8-sig").splitlines()
    if len(records) != 2 or [json.loads(r.split("||", 1)[0])["type"] for r in records] != ["DOCHEAD", "META"]:
        raise ValueError("Only a blank PCB is supported. Preserve the existing board")
    spec = netlist_check.parse_requirements(load(folder / "connections.json"))
    export = load(folder / "verified.enet")
    if netlist_check.parse_netlist(export) != (spec[0], spec[2]):
        raise ValueError("Wiring export does not match the full connection specification")
    parts = {ref: item for item in bom["items"] for ref in item["refs"]}
    expected = {}
    for item in export["components"].values():
        props = item["props"]
        ref = props["Designator"]
        part = parts[ref]
        if (props.get("Convert to PCB") != "yes" or not props.get("Footprint")
                or not part.get("footprint") or not part.get("lcsc")
                or part["lcsc"] != props.get("Supplier Part")):
            raise ValueError(f"{ref}: missing or incompatible PCB footprint or supplier ID")
        expected[ref] = (part["lcsc"], part["footprint"], props["Footprint"])
    if set(parts) != set(expected):
        raise ValueError("BOM and schematic designators differ")
    return path, rules, outline, spec, expected, project.current[key]["sha256"], checksum(pcbs[0])


OPEN_BOARD = """
const boards = current.data.filter(x => x.itemType !== "Panel");
if (boards.length !== 1 || !boards[0].schematic || !boards[0].pcb)
    throw new Error("Expected one board with a paired schematic and PCB");
const id = boards[0].pcb.uuid;
await open(id);
const components = eda.pcb_PrimitiveComponent, pcb = eda.pcb_Document;
const lines = eda.pcb_PrimitivePolyline, layers = eda.pcb_Layer, drc = eda.pcb_Drc;
const outlineLayer = 11;
function defaultRule(rules) {
    const selected = Object.values(rules).filter(r => r.isSetDefault);
    if (selected.length !== 1 || selected[0].unit !== "mm")
        throw new Error("Expected a single default rule in mm");
    return selected[0];
}
async function settings() {
    const {config} = await drc.getCurrentRuleConfiguration();
    const track = defaultRule(config.Physics.Track).form;
    const spacing = defaultRule(config.Spacing["Safe Spacing"]);
    if (track.status !== 1 || spacing.row[0] !== "Track" || spacing.column[0] !== "Track"
        || spacing.tables["1"].status !== 1 || Object.keys(track.data).length !== 1
        || Object.keys(spacing.tables).length !== 1)
        throw new Error("Unsupported layer-specific or custom rule configuration");
    return {config, width:track.data["1"], gap:spacing.tables["1"].content[0]};
}
"""

IMPORT = """
if (write) {
    if ((await components.getAll()).length || (await lines.getAll()).length)
        throw new Error("PCB already contains primitives");
    if (!await pcb.importChanges(undefined, true)) throw new Error("PCB import failed");
    await active(id);
    if ((await layers.getAllLayers()).filter(l => l.type === "SIGNAL").length !== rules.copper_layers
        && !await layers.setTheNumberOfCopperLayers(rules.copper_layers))
        throw new Error("PCB layer setup failed");
    const polygon = eda.pcb_MathPolygon.createPolygon(boardPath);
    if (!polygon) throw new Error("Invalid board outline");
    if (!await lines.create("", outlineLayer, polygon, 4, true))
        throw new Error("Could not create board outline");
    const {config, width, gap} = await settings();
    width.minValue = rules.track_mm.min;
    width.defaultValue = rules.track_mm.preferred;
    width.maxValue = rules.track_mm.max;
    gap[0] = rules.track_gap_mm;
    if (!await drc.overwriteCurrentRuleConfiguration(config))
        throw new Error("Cannot apply PCB design rules");
    await active(id);
    if (!await pcb.save()) throw new Error("PCB save failed");
}
"""

READ_BOARD = """
await active(id);
const {width, gap} = await settings();
const items = (await components.getAll()).map(c => ({
    ref:c.getState_Designator(), footprint:c.getState_Footprint(),
    pads:c.getState_Pads(), lcsc:c.getState_SupplierId()
}));
const outline = (await lines.getAll(undefined, outlineLayer)).map(l => l.getState_Polygon().getSource());
const stack = (await layers.getStackup()).layers.filter(l => l.kind === "copper");
return {id, version:eda.sys_Environment.getEditorCurrentVersion(), items, outline, stack,
        width, gap:gap[0], netlist:await eda.pcb_Net.getNetlist("JLCEDA")};
"""

SYNC = OPEN_BOARD + IMPORT + READ_BOARD


def same_outline(actual, expected):
    if not isinstance(actual, list) or len(actual) != len(expected):
        return False

    def close(a, b):
        return place.number(a) and abs(a - b) <= 0.0001

    if expected[0] == "R":
        return actual[0] == "R" and all(close(a, b) for a, b in zip(actual[1:], expected[1:]))
    if expected[:2] != expected[-2:]:
        # The other part of a joined outline belongs to the recessed footprint.
        if actual[2] != "L" or actual[:2] == actual[-2:]:
            return False
        coords = actual[:2] + actual[3:]
        planned = expected[:2] + expected[3:]
        reverse = [v for i in range(len(coords) - 2, -1, -2) for v in coords[i:i + 2]]
        return any(all(close(a, b) for a, b in zip(order, planned)) for order in (coords, reverse))
    if actual[2] != "L" or actual[:2] != actual[-2:]:
        return False
    # The editor can reverse the winding or change the starting corner on save.
    def vertices(path):
        coordinates = path[:2] + path[3:-2]
        return list(zip(coordinates[::2], coordinates[1::2]))

    read, planned = vertices(actual), vertices(expected)
    for index, (x, y) in enumerate(read):
        if not (close(x, 0) and close(y, 0)):
            continue
        aligned = read[index:] + read[:index]
        for sequence in (aligned, [aligned[0]] + aligned[:0:-1]):
            if all(close(a, u) and close(b, v) for (a, b), (u, v) in zip(sequence, planned)):
                return True
    return False


def verify_board(result, rules, outline, spec, expected, *, reopened):
    # The editor can return the old stack immediately after changing layer count.
    if reopened:
        ids = [row["layerId"] for row in result["stack"]]
        if ids != ([1, 2] if rules["copper_layers"] == 2 else [1, 15, 16, 2]):
            raise ValueError(f"Unexpected copper stack after reopening: {ids}")
    polygons = result["outline"]
    if len(polygons) != 1 or not same_outline(polygons[0], outline):
        raise ValueError(f"PCB outline differs from the specified boundary: {polygons}")
    width = result["width"]
    actual = [width["minValue"], width["defaultValue"], width["maxValue"], result["gap"]]
    limits = rules["track_mm"]
    desired = [limits["min"], limits["preferred"], limits["max"], rules["track_gap_mm"]]
    if any(not math.isclose(a, b, abs_tol=0.00000254) for a, b in zip(actual, desired)):
        raise ValueError(f"PCB track rules differ from the specification: {actual}")
    export = read_json(result["netlist"].encode("utf-8"), "PCB netlist")
    refs, nets = netlist_check.parse_netlist(export)
    if (refs, nets) != (spec[0], spec[2]):
        differences = netlist_check.compare(*spec, refs, nets)["differences"]
        raise ValueError(f"PCB netlist mismatch: {differences}, extra pins {sorted(nets.keys() - spec[2].keys())}")
    pads, seen = {}, set()
    for item in result["items"]:
        ref, fp = item["ref"], item.get("footprint") or {}
        identity = item.get("lcsc"), fp.get("name"), fp.get("uuid")
        if ref in seen or identity != expected.get(ref):
            raise ValueError(f"{ref}: duplicate, unexpected part or footprint mismatch: {identity}")
        seen.add(ref)
        for pad in item["pads"]:
            key = ref, pad["padNumber"]
            if key in pads or key not in nets or pad["net"] != (nets[key] or ""):
                raise ValueError(f"Duplicate, unexpected or misconnected PCB pad {key}")
            pads[key] = pad["net"]
    if seen != refs or pads.keys() != nets.keys():
        raise ValueError(f"Missing components {sorted(refs - seen)} or pads {sorted(nets.keys() - pads.keys())}")


def native_metadata_only(path, report, uuid):
    """Recognize the exact editor-generated 4.1.128 metadata omissions."""
    expected = {
        ("PREFERENCE", "PREFERENCE", "preferenceConfig"),
        ("PRIMITIVE", '["PRIMITIVE","DRC",0]', "display"),
        ("PRIMITIVE", '["PRIMITIVE","PROHIBITEDREGION",0]', "display"),
        ("PRIMITIVE", '["PRIMITIVE","PARTITION",0]', "display"),
    }
    summary = report["summary"]
    errors = [p for p in report["problems"] if p["severity"] == "error"]
    if (summary["error"] != 4 or summary["warning"] != 0 or len(errors) != 4
            or len(report["problems"]) != 4 + summary["info"]
            or {(p.get("type"), p.get("id"), p.get("field")) for p in errors} != expected):
        return False
    boards = [doc for doc in report["docs"] if doc["docType"] == "PCB"]
    if len(boards) != 1 or boards[0]["uuid"] != uuid or boards[0]["deleted"]:
        return False
    doc = boards[0]
    lines = path.read_bytes().splitlines()

    def record(number):
        if not doc["startLine"] <= number < doc["startLine"] + doc["records"]:
            raise ValueError("Diagnostic outside PCB document")
        header, body = lines[number - 1].split(b"||", 1)
        return read_json(header, "PCB record"), read_json(body.removesuffix(b"|"), "PCB payload")

    head, meta = record(doc["startLine"])
    if (head["type"] != "DOCHEAD" or meta["docType"] != "PCB" or meta["uuid"] != uuid
            or meta["editVersion"] != "4.1.128"):
        return False
    for p in errors:
        if (p["code"] != "SCHEMA_REQUIRED" or p["docType"] != "PCB"
                or p["docUuid"] != uuid or p["docIndex"] != doc["index"]):
            return False
        header, body = record(p["fileLine"])
        if header["type"] != p["type"] or header["id"] != p["id"] or p["field"] in body:
            return False
        if p["type"] == "PRIMITIVE":
            if set(body) != {"color"} or not re.fullmatch(r"#[0-9a-fA-F]{6}", body["color"]):
                return False
        elif not {"lastTrackWidth", "lastViaDiameter", "routingMode", "snap"} <= body.keys():
            return False
    return True


def validate_format(exe, path, timeout, uuid, version):
    command = ["format", "validate", "--file", str(path)]
    digest = checksum(path)
    strict = probe.run_cli(exe, command, timeout)
    if type(strict.get("ok")) is not bool or not isinstance(strict.get("problems"), list):
        raise ValueError("Incomplete PCB format validation result")
    result = {k: strict[k] for k in ("ok", "summary", "problems")}
    result["mode"] = "strict"
    result["ok"] = (strict["ok"] and strict["summary"]["error"] == 0
                    and not any(p["severity"] == "error" for p in strict["problems"]))
    if not strict["ok"] and version == "4.1.128" and native_metadata_only(path, strict, uuid):
        # --lenient is global. Require the same four diagnostics, changed only in severity.
        second = probe.run_cli(exe, [*command, "--lenient", "true"], timeout)
        warnings = [dict(p, severity="warning") if p["severity"] == "error" else p
                    for p in strict["problems"]]
        if (second["ok"] is True and second["summary"] == dict(strict["summary"], error=0, warning=4)
                and second["problems"] == warnings and second["docs"] == strict["docs"]):
            result = {"ok": True, "mode": "editor_4.1.128", "strict": result,
                      "summary": second["summary"], "problems": warnings}
    if checksum(path) != digest:
        raise ValueError("PCB changed during format validation")
    return result


def copy_blank(project, folder, source, blank_digest):
    shutil.copytree(source.parent, folder, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("wishboard-wiring.json"))
    blank, = folder.rglob("*.epcb2")
    if checksum(blank) != blank_digest:
        raise ValueError("Blank PCB changed during setup")
    for name, sha in project.current["schematic"]["files"].items():
        relative = project.file(name).relative_to(source.parent)
        if relative.name != "wishboard-wiring.json" and checksum(folder / relative) != sha:
            raise ValueError(f"Copied schematic artifact changed: {relative}")


def recheck_copy(project, path, digest, exe, timeout, groups, code):
    folder = path.parent
    if (folder.resolve() != folder or any(p.is_symlink() or p.resolve() != p for p in folder.rglob("*"))
            or list(folder.rglob("*.eprj3")) != [path]):
        raise ValueError("Recheck requires a single local initialized PCB project without links")
    saved = load(folder / "wishboard-pcb.json")
    board, = folder.rglob("*.epcb2")
    files = [path, board, folder / "pcb.enet"]
    schematic = project.current["schematic"]
    source = project.file(schematic["path"]).parent
    pages = {project.file(name).relative_to(source): sha for name, sha in schematic["files"].items()
             if name.lower().endswith(".esch2")}
    if not pages or pages != {p.relative_to(folder): checksum(p) for p in folder.rglob("*.esch2")}:
        raise ValueError("PCB copy differs from registered schematic pages")
    if (saved["sync_verified"] is not True or saved["revision"] != project.state["revision"]
            or saved["rules_sha256"] != digest or saved["path"] != path.relative_to(project.root).as_posix()
            or saved["schematic_sha256"] != schematic["sha256"]
            or saved["checksums"] != {f.relative_to(folder).as_posix(): checksum(f) for f in files}):
        raise ValueError("PCB recheck requires an unchanged initialized copy and matching evidence")
    with tempfile.TemporaryDirectory(prefix="wishboard-pcb-check-") as temp:
        copy = shutil.copytree(folder, Path(temp).resolve() / "project") / path.name
        for name, sha in saved["checksums"].items():
            if checksum(copy.parent / name) != sha:
                raise ValueError("PCB changed during copy")
        params = {"groups": groups, "write": False, "projectId": probe.project_uuid(copy),
                  "timeout": timeout * 1000}
        result = probe.invoke_headless(exe, "const groups = __CLI__.args.groups;\n" + code,
                                       params, timeout, copy.as_posix())
    if not result.get("id") or result["id"] != saved["pcb_uuid"]:
        raise ValueError("Reopened PCB differs from initialization receipt")
    return result, saved["checksums"]


def initialize(project, folder, source, rules, outline, spec, expected, digest, blank_digest, exe, timeout,
               *, recheck=False):
    path = folder / source.name
    groups = [{"page": k, "name": v} for k, v in project.read("erc")["pages"].items()]
    code = (f"const rules = {json.dumps(rules, allow_nan=False)};\n"
            f"const boardPath = {json.dumps(outline, allow_nan=False)};\n" + place.CANVAS_CODE + SYNC)
    if recheck:
        reopened, original = recheck_copy(project, path, digest, exe, timeout, groups, code)
    else:
        copy_blank(project, folder, source, blank_digest)
        written, reopened = place.canvas_sessions(exe, path, groups, timeout, code)
        if not written.get("id") or written["id"] != reopened["id"]:
            raise ValueError("PCB identity changed after reopening")
        verify_board(written, rules, outline, spec, expected, reopened=False)
    verify_board(reopened, rules, outline, spec, expected, reopened=True)
    pcb, = folder.rglob("*.epcb2")
    validation = validate_format(exe, pcb, timeout, reopened["id"], reopened["version"])
    project.verify()
    if Project(project.root).state != project.state:
        raise ValueError("Project changed during PCB initialization")
    export = folder / "pcb.enet"
    if not recheck:
        with export.open("x", encoding="utf-8") as stream:
            stream.write(reopened["netlist"])
    ok = validation["ok"]
    receipt = {
        "ok": ok, "status": "pcb_initialized" if ok else "pcb_format_review",
        "path": path.relative_to(project.root).as_posix(), "pcb_uuid": reopened["id"],
        "revision": project.state["revision"], "rules_sha256": digest, "rules": rules,
        "schematic_sha256": project.current["schematic"]["sha256"],
        "erc_eda_version": project.read("erc")["eda_version"], "stack": reopened["stack"],
        "outline_mil": reopened["outline"][0], "track_mm": reopened["width"],
        "track_gap_mm": reopened["gap"], "components": len(expected),
        "nets": len(spec[1]), "pads": len(spec[2]), "nc": sum(v is None for v in spec[2].values()),
        "sync_verified": True, "placement_complete": False, "pcb_complete": False,
        "format": validation, "eda_version": reopened["version"],
        "checksums": {p.relative_to(folder).as_posix(): checksum(p) for p in (path, pcb, export)},
    }
    if recheck:
        if receipt["checksums"] != original:
            raise ValueError("PCB changed during recheck")
        receipt["rechecked"] = True
    else:
        dump(folder / "wishboard-pcb.json", receipt)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: OK, 1: format findings, 2: blocked.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-rules", type=Path, help="Validate proposed PCB rules JSON offline")
    mode.add_argument("--project", type=Path, help="WishBoard project with registered rules and schematic checks")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--plan-only", action="store_true", help="Check project inputs without opening EDA")
    action.add_argument("--recheck", action="store_true", help="Reopen an isolated copy and revalidate an existing PCB")
    parser.add_argument("--eda", help="Desktop executable override")
    parser.add_argument("--timeout", type=int, default=120, help="Seconds per EDA operation")
    args = parser.parse_args(argv)
    folder = None
    try:
        if args.timeout <= 0:
            raise ValueError("Timeout must be positive")
        if args.check_rules:
            if args.recheck or args.plan_only:
                raise ValueError("--recheck and --plan-only require --project")
            rules = load(args.check_rules)
            print(json.dumps({"ok": True, "outline_mil": validate_rules(rules), "rules": rules}))
            return 0
        project = Project(args.project)
        inputs = preflight(project)
        target = project.root / f"pcb-r{project.state['revision']:04d}"
        if args.plan_only:
            print(json.dumps({"ok": True, "status": "pcb_planned", "rules": inputs[1],
                              "outline_mil": inputs[2], "components": len(inputs[4]), "directory": target.name}))
            return 0
        exe = probe.find_eda(args.eda)
        if not args.recheck:
            if target.exists():
                raise ValueError(f"Preserve existing {target.name}. Use --recheck to verify without writing")
            target.mkdir()
        folder = target
        result = initialize(project, folder, *inputs, exe, args.timeout, recheck=args.recheck)
    except (probe.ProbeError, OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RuntimeError, IndexError) as exc:
        print(json.dumps({"ok": False, "status": "blocked", "error": str(exc),
                          "directory": folder.name if folder else None}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
