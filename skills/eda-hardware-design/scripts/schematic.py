#!/usr/bin/env python3
"""Initialize blank schematic pages for an approved WishBoard project, then reopen and verify."""

import argparse
import json
from pathlib import Path
import re
import sys

from design_state import Project, checksum
import probe


# A fresh local V4.1.128 project is built incrementally. Do not rename P1
# while the desktop client is still creating the board, PCB and panel.
INIT_CODE = """
const {localUuid, names, readyTimeout} = __CLI__.args;
const api = eda.dmt_Project, sch = eda.dmt_Schematic;
const deadline = Date.now() + readyTimeout;
async function until(label, read) {
    do {
        const value = await read();
        if (value) return value;
        await new Promise(resolve => setTimeout(resolve, 200));
    } while (Date.now() < deadline);
    throw new Error("Timed out waiting for " + label);
}
async function current() {
    let pr;
    try {
        pr = await api.getCurrentProjectInfo();
    } catch (e) {
        if (!/DOCUMENT_NOT_READY|boardsArr/.test(String(e.code) + " " + e.message)) throw e;
    }
    if (pr?.uuid && pr.uuid !== localUuid) throw new Error("Unexpected active project");
    return pr?.uuid ? pr.data : null;
}
const initial = await until("default board, first page, PCB and panel", async () => {
    const tree = await current();
    const board = tree?.find(x => x.itemType === "Board");
    if (board?.pcb && board.schematic?.page?.length && tree.some(x => x.itemType === "Panel")) {
        if (tree.length !== 2 || board.schematic.page.length !== 1)
            throw new Error("Unexpected initial documents");
        return board.schematic;
    }
});
const id = initial.uuid;
async function readPage(uuid, name) {
    if (!await api.waitForReady(localUuid, Math.max(1, deadline - Date.now())))
        throw new Error("Project tree not ready");
    return until("schematic page " + uuid, async () => {
        const s = await sch.getSchematicInfo(id);
        if (s?.uuid !== id || s.parentProjectUuid !== localUuid ||
            s.parentBoardName !== initial.parentBoardName) return;
        return s.page.find(p => p.uuid === uuid && p.parentSchematicUuid === id &&
            (!name || p.name.toLowerCase() === name.toLowerCase()));
    });
}
const ids = [];
for (const name of names) {
    if (!(await current()) || !id) throw new Error("Lost active project");
    const uuid = ids.length ? await sch.createSchematicPage(id) : initial.page[0].uuid;
    if (!uuid || ids.includes(uuid)) throw new Error("Failed to create page " + name);
    const page = await readPage(uuid);
    if (page.name.toLowerCase() !== name.toLowerCase()) {
        if (!(await current()) || !await sch.modifySchematicPageName(uuid, name))
            throw new Error("Failed to rename page to " + name);
        await readPage(uuid, name);
    }
    ids.push(uuid);
}
return {ids, board: initial.parentBoardName, schematic: initial.name};
"""


def validate_names(name, pages):
    for value in [name, *pages]:
        if (not value or value != value.strip() or value.endswith(".")
                or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
                or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", value.split(".")[0].rstrip(), re.I)):
            raise ValueError(f"Invalid local project or page name: {value!r}")
    if not pages or len(set(map(str.casefold, pages))) != len(pages):
        raise ValueError("Supply at least one page and use distinct names (case insensitive)")


def preflight(root):
    project = Project(root)
    status = project.execute(argparse.Namespace(action="status"))
    if (status["legacy_review_required"] or status["next"] != "schematic"
            or {"candidate", "proposal", "plan_proposal"} & project.current.keys()):
        raise ValueError(f"Expected schematic stage. Run design_state.py status. Next: {status['next']}")
    flow = project.read("plan")["board_flow"]
    if not flow or project.read("bom").get("grade") != "design":
        raise ValueError("Initialization requires an approved board plan and a design BOM")
    project.ready(flow["schematic"])
    return project.root, project.current["pinout"]["revision"]


def verify_pages(result, path, names, created):
    ids = created.get("ids") if isinstance(created, dict) else None
    if (not isinstance(ids, list) or len(ids) != len(names)
            or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids)
            or not created.get("board") or not created.get("schematic")):
        raise probe.ProbeError("Missing or duplicate page IDs or missing board/schematic")
    pages = [p for p in result["pages"] if p["type"] == "schematic_page"]
    expected = dict(zip(ids, map(str.casefold, names)))
    if (result["project"]["uuid"] != probe.project_uuid(path)
            or result["project"]["name"].casefold() != path.stem.casefold()
            or len(pages) != len(ids)
            or {p["uuid"]: p["name"].casefold() for p in pages} != expected
            or any(p["board"] != created["board"] or p["schematic"] != created["schematic"] for p in pages)):
        raise probe.ProbeError("Reopened project, board, schematic or page list differs from initialization")


def initialize(exe, path, names, timeout):
    # The folder is reserved by main. Never use this seed on an existing project.
    with path.open("x", encoding="utf-8") as seed:
        seed.write("{}")
    params = {"localUuid": probe.project_uuid(path), "names": names, "readyTimeout": timeout * 1000,
              "write": True}
    created = probe.invoke_headless(exe, INIT_CODE, params, timeout, path.as_posix())
    result = probe.require_schematic(exe, path, timeout)
    verify_pages(result, path, names, created)
    files = list(path.parent.rglob("*.esch2"))
    if len(files) != len(names) or set(f.stem.casefold() for f in files) != set(map(str.casefold, names)):
        raise probe.ProbeError("Saved .esch2 files do not match the requested pages")
    for file in files:
        checked = probe.run_cli(exe, ["format", "validate", "--file", str(file)], timeout)
        if not isinstance(checked, dict) or checked.get("ok") is not True:
            raise probe.ProbeError(f"Page format validation failed: {file.name}")
    return {**result, "status": "pages_initialized", "schematic_complete": False,
            "blank_files": {f.relative_to(path.parent).as_posix(): checksum(f) for f in files}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog="Exit 0: verified blank pages, 1: EDA failure, 2: input/state error.")
    parser.add_argument("--project", required=True, type=Path, help="Managed WishBoard directory")
    parser.add_argument("--name", required=True, help="New EDA project name without extension")
    parser.add_argument("--page", required=True, action="append", help="Page name, repeat for each page")
    parser.add_argument("--eda", help="Desktop executable name or path (default: search PATH)")
    parser.add_argument("--timeout", type=int, default=60, help="Seconds per EDA operation (default: 60)")
    args = parser.parse_args(argv)
    path = None
    try:
        if not 1 <= args.timeout <= 3600:
            raise ValueError("--timeout must be between 1 and 3600 seconds")
        validate_names(args.name, args.page)
        root, revision = preflight(args.project.expanduser())
        directory = root / f"eda-r{revision:04d}"
        if directory.exists():
            raise ValueError(f"Inspect existing initialization before proceeding: {directory}")
        exe = probe.find_eda(args.eda)
        mode = probe.run_cli(exe, ["mode", "query"], args.timeout)
        if not isinstance(mode, dict) or mode.get("mode") not in ("OFFLINE", "HALF_OFFLINE"):
            raise probe.ProbeError("Use local offline or half-offline mode. No mode was changed")
        directory.mkdir()
        path = directory / (args.name + ".eprj3")
        result = initialize(exe, path, args.page, args.timeout)
        if preflight(root) != (root, revision):
            raise ValueError("Pinout changed during initialization. Review project status")
        result.update(path=path.relative_to(root).as_posix(), pinout_revision=revision)
        with (directory / "wishboard-init.json").open("x", encoding="utf-8") as receipt:
            json.dump(result, receipt, ensure_ascii=False, indent=2)
    except (probe.ProbeError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
        error = {"ok": False, "status": "blocked", "error": str(exc)}
        if path:
            error.update(directory=str(path.parent), next_action="Inspect retained files. Do not repeat writes.")
        print(json.dumps(error), file=sys.stderr)
        return 1 if path or isinstance(exc, probe.ProbeError) else 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
