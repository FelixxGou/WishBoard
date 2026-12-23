#!/usr/bin/env python3
"""Place design BOM components in a new local schematic copy and verify after reopening."""

import argparse
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

from bom import ref_id
from design_state import Project, checksum, load
from pinout_check import positions
import probe
from requirements_check import check_fields, fingerprint
import schematic


LIBRARY_CODE = """
const library = new Map();
async function resolvePart(item) {
    const {lcsc, ref} = item;
    if (!library.has(lcsc)) {
        const hits = (await eda.lib_Device.getByLcscIds(lcsc, undefined, true))
            .filter(d => d.otherProperty?.["Supplier Part"] === lcsc);
        if (hits.length !== 1) throw new Error(ref + ": ambiguous or missing " + lcsc);
        const d = hits[0];
        if (!d.libraryUuid || !d.symbol?.uuid || !d.symbol.libraryUuid)
            throw new Error(ref + ": missing device or symbol library");
        const geo = await eda.lib_Symbol.getGeometry(d.symbol.uuid, d.symbol.libraryUuid);
        if (geo?.uuid !== d.symbol.uuid || !geo.pins?.length)
            throw new Error(ref + ": missing symbol geometry");
        const shape = JSON.stringify({uuid:geo.uuid, box:geo.fullBBox,
            pins:geo.pins.map(p => [String(p.pinNumber), p.x, p.y, p.side])});
        library.set(lcsc, {d, shape, numbers:geo.pins.map(p => String(p.pinNumber)).sort()});
    }
    const entry = library.get(lcsc);
    const {d, numbers, shape} = entry, props = d.otherProperty;
    if (d.uuid !== item.device_uuid || d.footprintUuid !== item.footprint_uuid ||
        props["Manufacturer Part"] !== item.mpn || props.Manufacturer !== item.manufacturer ||
        props["Supplier Footprint"] !== item.package)
        throw new Error(ref + ": live library differs from design BOM");
    if (item.pads.some(p => !numbers.includes(p))) throw new Error(ref + ": pin table mismatch");
    if (item.shape !== undefined && item.shape !== shape) throw new Error(ref + ": symbol geometry changed");
    return entry;
}
"""


CANVAS_CODE = """
const {projectId, write, timeout} = __CLI__.args;
const project = eda.dmt_Project, editor = eda.dmt_EditorControl;
const parts = eda.sch_PrimitiveComponent, doc = eda.sch_Document;
const end = Date.now() + timeout;
const remaining = () => Math.max(1, end - Date.now());
while (true) {
    try {
        const info = await project.getCurrentProjectInfo();
        if (info?.uuid === projectId && info.data?.length) break;
    } catch (e) {
        if (!/DOCUMENT_NOT_READY|boardsArr/.test(String(e.code) + " " + e.message)) throw e;
    }
    if (Date.now() >= end) throw new Error("Cannot open placement copy");
    await new Promise(resolve => setTimeout(resolve, 200));
}
if (!await project.waitForReady(projectId, remaining())) throw new Error("Project not ready");
const current = await project.getCurrentProjectInfo();
if (current?.uuid !== projectId) throw new Error("Wrong placement project");
const pages = current.data.flatMap(x => (x.schematic ?? x).page ?? []);
if (pages.length !== groups.length ||
    groups.some(g => !pages.some(p => p.uuid === g.page && p.name === g.name)))
    throw new Error("Placement page names or IDs differ from initialization");

async function active(page) {
    const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    if (info?.uuid !== page || info.parentProjectUuid !== projectId)
        throw new Error("Wrong active project or page " + page);
}
async function open(page) {
    const tab = await editor.openDocument(page);
    if (!tab || !await editor.activateDocument(tab) || !await editor.waitForDocumentReady(tab, remaining()))
        throw new Error("Page not ready " + page);
    await active(page);
}

"""


PLACE_CODE = LIBRARY_CODE + CANVAS_CODE + """
// Resolve the complete batch before making the first change.
const sources = [];
for (const {page, items} of groups) {
    await open(page);
    if (!write) continue;
    if ((await parts.getAll("part", false)).length) throw new Error("Expected a blank page");
    for (const item of items) {
        const {d, numbers} = await resolvePart(item);
        const ref = item.ref;
        sources.push({ref, library_uuid:d.libraryUuid, device_uuid:d.uuid, symbol_uuid:d.symbol.uuid,
                      footprint_uuid:d.footprintUuid, numbers});
    }
}

const components = [];
for (const {page, items} of groups) {
    await open(page);
    if (write && items.length) {
        for (const item of items) {
            await active(page);
            // V4.1.128 create() and getState_Rotation() use opposite angle signs.
            const c = await parts.create(library.get(item.lcsc).d, item.x, item.y, undefined,
                                         (360 - item.rotation) % 360, item.mirror, true, true);
            const id = c?.getState_PrimitiveId();
            if (!id) throw new Error("Failed to place " + item.ref);
            if (c.getState_Designator() !== item.ref &&
                !await parts.modify(id, {designator:item.ref})) throw new Error("Cannot set " + item.ref);
        }
        await active(page);
        if (!await doc.save()) throw new Error("Save failed " + page);
    }
    const rows = await parts.getAll("part", false);
    if (rows.length !== items.length) throw new Error("Wrong component count on " + page);
    if (!rows.length) continue;
    const overlap = await doc.checkComponentOverlaps();
    if (overlap.pageUuid !== page || overlap.checkedCount !== rows.length ||
        overlap.uncheckedComponents.length || overlap.overlaps.length)
        throw new Error("Overlapping or unchecked components on " + page);
    for (const c of rows) {
        const id = c.getState_PrimitiveId();
        const pins = await parts.getAllPinsByPrimitiveId(id);
        components.push({page, id, ref:c.getState_Designator(), lcsc:c.getState_SupplierId(),
            mpn:c.getState_ManufacturerId(), footprint:c.getState_Footprint()?.name,
            device_id:c.getState_Component()?.uuid, symbol_id:c.getState_Symbol()?.uuid,
            footprint_id:c.getState_Footprint()?.uuid, x:c.getState_X(), y:c.getState_Y(),
            rotation:c.getState_Rotation(), mirror:c.getState_Mirror(),
            bom:c.getState_AddIntoBom(), pcb:c.getState_AddIntoPcb(),
            pins:pins.map(p => ({number:String(p.pinNumber), name:p.pinName, x:p.x, y:p.y,
                                 rotation:p.rotation, type:p.pinType}))});
    }
}
return {sources, components};
"""


def number(value):
    return type(value) in (int, float) and abs(value) <= 2**53 - 1 and math.isfinite(value)


def library_items(bom, pinout):
    parts = positions(bom)
    digest = fingerprint(parts)
    if any(data.get("placement_sha256") != digest for data in (pinout, bom)):
        raise ValueError("Design BOM and pinout must reference the same placements")
    pads = {row["ref"]: [p["pad"] for p in row["pads"]] for row in pinout["devices"]}
    items = {}
    keys = ("lcsc", "device_uuid", "footprint_uuid", "footprint", "manufacturer", "mpn", "package")
    for ref, part in parts.items():
        fields = {k: part[k] for k in keys}
        if not all(fields.values()):
            raise ValueError(f"{ref}: missing exact library mapping. Do not substitute a different part")
        items[ref] = {**fields, "ref": ref, "pads": pads.get(ref, [])}
    return items


def prepare(bom, pinout, layout, pages):
    check_fields(layout, {"placement_sha256", "components"}, "layout", optional={"auto"})
    parts = library_items(bom, pinout)
    if layout["placement_sha256"] != bom["placement_sha256"]:
        raise ValueError("Layout, design BOM and pinout must reference the same placements")
    groups = {p["name"]: {"page": p["uuid"], "name": p["name"], "items": []}
              for p in pages if p["type"] == "schematic_page"}
    if (len(groups) != sum(p["type"] == "schematic_page" for p in pages)
            or len({g["page"] for g in groups.values()}) != len(groups)):
        raise ValueError("Duplicate page name or ID in initialization receipt")
    rows = layout["components"]
    if "auto" in layout:
        auto = layout["auto"]
        if ("rules" in auto or "rules_sha256" in auto) and fingerprint(auto["rules"]) != auto["rules_sha256"]:
            raise ValueError("Automatic layout rules changed. Regenerate the layout")
        if (auto["pinout_sha256"] != fingerprint(pinout) or auto["components_sha256"] != fingerprint(rows)
                or auto["pages"] != {name: g["page"] for name, g in groups.items()}):
            raise ValueError("Automatic layout is stale or modified. Regenerate it")
        for item in parts.values():
            item["shape"] = auto["symbols"][item["lcsc"]]
    if not isinstance(rows, list) or not rows:
        raise ValueError("Provide a nonempty components array")
    seen, anchors = set(), set()
    for row in rows:
        check_fields(row, {"ref", "page", "x", "y", "rotation", "mirror"}, "component")
        ref, page = ref_id(row["ref"]), row["page"]
        if ref in seen or ref not in parts or page not in groups:
            raise ValueError(f"{ref}: duplicate or unknown designator or page {page!r}")
        seen.add(ref)
        if (not number(row["x"]) or not number(row["y"]) or type(row["mirror"]) is not bool
                or type(row["rotation"]) is not int or row["rotation"] not in (0, 90, 180, 270)):
            raise ValueError(f"{ref}: invalid position, rotation or mirror")
        anchor = page, row["x"], row["y"]
        if anchor in anchors:
            raise ValueError(f"{ref}: duplicate anchor on {page}")
        anchors.add(anchor)
        groups[page]["items"].append({**row, **parts[ref]})
    if seen != parts.keys():
        raise ValueError(f"Missing BOM designators: {sorted(parts.keys() - seen)}")
    return list(groups.values())


def rotate(x, y, angle):
    """Rotate library offsets using canvas readback angles."""
    return ((x, y), (-y, x), (-x, -y), (y, -x))[angle // 90]


def verify(groups, written, reopened):
    expected = {row["ref"]: {**row, "page": group["page"]} for group in groups for row in group["items"]}
    sources = {s["ref"]: s for s in written["sources"]}
    if sources.keys() != expected.keys() or len(written["sources"]) != len(expected):
        raise probe.ProbeError("Incomplete source mapping")
    original = None
    for response in (written, reopened):
        actual = {}
        for row in response["components"]:
            ref = row["ref"]
            if ref in actual or ref not in expected:
                raise probe.ProbeError(f"Unexpected or duplicate designator {ref}")
            item, source = expected[ref], sources[ref]
            for key in ("page", "lcsc", "mpn", "footprint", "x", "y", "rotation", "mirror"):
                if row.get(key) != item[key]:
                    raise probe.ProbeError(f"{ref}: different {key} on canvas")
            if (row.get("bom") is not True or row.get("pcb") is not True
                    or not all(row.get(k) for k in ("id", "symbol_id", "device_id", "footprint_id"))
                    or not source.get("symbol_uuid") or not source.get("library_uuid")
                    or any(source[k] != item[k] for k in ("device_uuid", "footprint_uuid"))):
                raise probe.ProbeError(f"{ref}: missing or inconsistent device mapping")
            pins = row["pins"]
            if (not pins or sorted(p["number"] for p in pins) != source["numbers"]
                    or not set(item["pads"]).issubset(source["numbers"])
                    or any(not number(pin.get(k)) for pin in pins for k in ("x", "y", "rotation"))):
                raise probe.ProbeError(f"{ref}: invalid pin numbers or geometry")
            if "shape" in item:
                shape = json.loads(item["shape"])
                predicted = {n: rotate(x, y, item["rotation"]) for n, x, y, _ in shape["pins"]}
                for pin in pins:
                    dx, dy = predicted[pin["number"]]
                    if (abs(pin["x"] - item["x"] - dx) > 1e-6 or abs(pin["y"] - item["y"] - dy) > 1e-6):
                        raise probe.ProbeError(f"{ref}.{pin['number']}: pin differs from planned position")
            actual[ref] = {**row, "pins": sorted(pins, key=lambda p: (p["number"], p["x"], p["y"]))}
        if actual.keys() != expected.keys():
            raise probe.ProbeError("Missing components on readback")
        if original is not None and actual != original:
            raise probe.ProbeError("Saved components or pins changed after reopening")
        original = actual
    return original


def blank_project(root, revision):
    folder = root / f"eda-r{revision:04d}"
    if folder.resolve() != folder or any(f.resolve() != f for f in folder.rglob("*")):
        raise ValueError("Initialization must be a local folder without links")
    receipt = load(folder / "wishboard-init.json")
    path = root / receipt["path"]
    if (receipt["status"] != "pages_initialized" or receipt["pinout_revision"] != revision
            or path.parent != folder or path.suffix != ".eprj3" or not path.is_file()
            or receipt["project"]["uuid"] != probe.project_uuid(path)
            or list(folder.glob("*.eprj3")) != [path]):
        raise ValueError("Check the initialized project, path and pinout revision")
    files = {p.relative_to(folder).as_posix(): checksum(p) for p in folder.rglob("*.esch2")}
    if not files or files != receipt["blank_files"]:
        raise ValueError("Initialized pages changed. Preserve the existing design")
    return path, receipt


def canvas_sessions(exe, path, groups, timeout, script):
    params = {"projectId": probe.project_uuid(path), "timeout": timeout * 1000}
    # Avoid the Windows command line length limit. Only serialized JSON enters the script.
    with tempfile.TemporaryDirectory(prefix="wishboard-place-") as temp:
        code = Path(temp) / "place.js"
        data = json.dumps(groups, ensure_ascii=True, allow_nan=False)
        code.write_text(f"const groups = JSON.parse({json.dumps(data)});\n" + script, encoding="utf-8")
        written = probe.invoke_headless(exe, code, {**params, "write": True}, timeout, path.as_posix())
        reopened = probe.invoke_headless(exe, code, {**params, "write": False}, timeout, path.as_posix())
    return written, reopened


def validate_pages(exe, path, timeout):
    files = {}
    for file in path.parent.rglob("*.esch2"):
        checked = probe.run_cli(exe, ["format", "validate", "--file", str(file)], timeout)
        if not isinstance(checked, dict) or checked.get("ok") is not True:
            raise probe.ProbeError(f"Page format validation failed: {file.name}")
        files[file.relative_to(path.parent).as_posix()] = checksum(file)
    return files


def place(exe, path, groups, timeout):
    written, reopened = canvas_sessions(exe, path, groups, timeout, PLACE_CODE)
    components = verify(groups, written, reopened)
    files = validate_pages(exe, path, timeout)
    return {"ok": True, "status": "components_placed", "schematic_complete": False,
            "project_uuid": probe.project_uuid(path), "sources": written["sources"],
            "components": components, "placed_files": files}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Exit 0: verified, 1: EDA failure, 2: input or state error.")
    parser.add_argument("--project", type=Path, required=True, help="Managed WishBoard project directory")
    parser.add_argument("--layout", type=Path, required=True, help="Placement JSON bound to the design BOM")
    parser.add_argument("--eda", help="Desktop executable name or path (default: search PATH)")
    parser.add_argument("--timeout", type=int, default=90, help="Seconds per EDA operation (default: 90)")
    folder = None
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.timeout <= 3600:
            raise ValueError("--timeout must be between 1 and 3600 seconds")
        root, revision = schematic.preflight(args.project.expanduser())
        project = Project(root)
        source, receipt = blank_project(root, revision)
        bom, pinout = project.read("bom"), project.read("pinout")
        layout = load(args.layout)
        groups = prepare(bom, pinout, layout, receipt["pages"])
        target = root / f"placed-r{revision:04d}"
        if target.exists():
            raise ValueError(f"Inspect existing placement copy first: {target}")
        exe = probe.find_eda(args.eda)
        if probe.run_cli(exe, ["mode", "query"], args.timeout).get("mode") != "HALF_OFFLINE":
            raise probe.ProbeError("System library placement requires half-offline mode. No mode was changed")
        target.mkdir()
        folder = target
        for item in source.parent.iterdir():
            if item.name == "wishboard-init.json":
                continue
            if item.is_dir():
                shutil.copytree(item, target / item.name)
            else:
                shutil.copyfile(item, target / item.name)
        path = folder / source.name
        result = place(exe, path, groups, args.timeout)
        if (result["placed_files"].keys() != receipt["blank_files"].keys()
                or result["placed_files"] == receipt["blank_files"]):
            raise probe.ProbeError("Saved page set changed or no placement was persisted")
        if schematic.preflight(root) != (root, revision):
            raise ValueError("Pinout changed during placement")
        result.update(path=path.relative_to(root).as_posix(), pinout_revision=revision,
                      placement_sha256=bom["placement_sha256"], layout_sha256=fingerprint(layout),
                      layout_rules=layout.get("auto", {}).get("rules", {}))
        with (folder / "wishboard-placement.json").open("x", encoding="utf-8") as output:
            json.dump(result, output, ensure_ascii=False, indent=2)
    except (probe.ProbeError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        error = {"ok": False, "status": "blocked", "error": str(exc)}
        if folder:
            error.update(directory=str(folder), next_action="Inspect the retained copy. Do not replay writes.")
        print(json.dumps(error), file=sys.stderr)
        return 1 if folder or isinstance(exc, probe.ProbeError) else 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
