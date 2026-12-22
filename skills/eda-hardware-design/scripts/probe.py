#!/usr/bin/env python3
"""Inspect the desktop EDA version and optionally list a project's pages."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


PROBE_CODE = """
const { path, localUuid, readyTimeout } = __CLI__.args;
const version = eda.sys_Environment.getEditorCurrentVersion();
if (!path) return { version, project: null, pages: [] };

const api = eda.dmt_Project;
const deadline = Date.now() + readyTimeout;
const pause = () => new Promise(resolve => setTimeout(resolve, 200));
let projectId;
// A folder project can already be opening via --path. Avoid racing a second open.
if (localUuid && path.toLowerCase().endsWith(".eprj3") && typeof api.waitForReady === "function") {
    const discoveryEnd = Date.now() + Math.min(3000, readyTimeout / 2);
    do {
        try {
            if ((await api.getCurrentProjectInfo())?.uuid === localUuid) {
                projectId = localUuid;
                break;
            }
        } catch (e) {
            if (!/DOCUMENT_NOT_READY|boardsArr/.test(String(e.code) + " " + e.message)) throw e;
        }
        await pause();
    } while (Date.now() < discoveryEnd);
}
do {
    if (projectId) break;
    if (localUuid && await api.openProject(localUuid)) {
        projectId = localUuid;
    } else if (await api.openProject(path)) {
        projectId = path;
    } else {
        // The CLI can return a session ID before the editor discovers local projects.
        await pause();
    }
} while (!projectId && Date.now() < deadline);
if (!projectId) {
    throw new Error("The editor could not open the requested local project");
}
let project;
if (typeof api.waitForReady === "function") {
    if (!(await api.waitForReady(projectId, Math.max(1, deadline - Date.now())))) {
        throw new Error("The requested project tree did not become ready");
    }
    project = await api.getCurrentProjectInfo();
} else {
    // V4.1.70–V4.1.78 do not expose waitForReady.
    do {
        project = await api.getCurrentProjectInfo();
        if (Array.isArray(project?.data)) break;
        await pause();
    } while (Date.now() < deadline);
}
if (!Array.isArray(project?.data) || !project.uuid) {
    throw new Error("Could not read the opened project's document tree");
}

const pages = [];
function addPage(item, type, board = null, schematic = null) {
    if (typeof item.name !== "string" || !item.uuid) {
        throw new Error("Incomplete metadata for " + type);
    }
    pages.push({ type, name: item.name, uuid: item.uuid, board, schematic });
}
function addSchematic(item, board = null) {
    for (const page of item.page) {
        addPage(page, "schematic_page", board, item.name);
    }
}
for (const item of project.data) {
    switch (item.itemType) {
        case "Board":
            if (item.schematic) addSchematic(item.schematic, item.name);
            if (item.pcb) addPage(item.pcb, "pcb", item.name);
            break;
        case "Schematic":
            addSchematic(item);
            break;
        case "PCB":
            addPage(item, "pcb");
            break;
        case "Panel":
            addPage(item, "panel");
            break;
        default:
            throw new Error("Unsupported document tree item type: " + item.itemType);
    }
}
return { version, project: { name: project.friendlyName || project.name, uuid: project.uuid }, pages };
"""


class ProbeError(Exception):
    """A user-facing probe failure."""


def run_cli(executable, command, timeout):
    operation = " ".join(command[:2]) if command[0] == "session" else command[0]
    try:
        # Files avoid waiting for EOF from a background editor that inherits a pipe.
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            process = subprocess.run(
                [executable, *command],
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                timeout=timeout,
            )
            stdout.seek(0)
            response = stdout.read().decode("utf-8-sig", errors="replace")
            stderr.seek(0)
            diagnostics = stderr.read(1000).decode("utf-8-sig", errors="replace").strip()
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"EDA CLI {operation} timed out after {timeout} seconds.") from exc
    except OSError as exc:
        raise ProbeError(f"Could not run EDA CLI {operation}: {exc}") from exc

    try:
        payload = json.loads(response)
    except ValueError as exc:
        detail = diagnostics or response.strip()[:500] or "no output"
        raise ProbeError(f"EDA CLI {operation} did not return JSON: {detail}") from exc
    if not isinstance(payload, dict):
        raise ProbeError(f"EDA CLI {operation} returned an invalid JSON response.")
    if payload.get("ok") is not True or process.returncode != 0:
        error = payload.get("error")
        if isinstance(error, dict):
            detail = " ".join(str(error[key]) for key in ("code", "message") if error.get(key))
        else:
            detail = error
        raise ProbeError(f"EDA CLI {operation} failed: {detail or diagnostics or process.returncode}")
    return payload.get("value")


def find_eda(eda):
    if eda:
        executable = shutil.which(str(Path(eda).expanduser()))
        if executable is None:
            raise ProbeError(f"Could not find the EDA executable specified by --eda: {eda}")
    else:
        executable = shutil.which("lceda-pro") or shutil.which("easyeda-pro")
        if executable is None:
            raise ProbeError("Add lceda-pro or easyeda-pro to PATH, or pass its path with --eda.")
    return executable


def invoke_headless(executable, code, parameters, timeout, project_path=None):
    open_command = ["open", "--headless", "true"]
    if project_path:
        open_command.extend(["--path", project_path])
    session = run_cli(executable, open_command, timeout)
    session_id = session.get("sessionId") if isinstance(session, dict) else None
    if not isinstance(session_id, str) or not session_id.strip():
        raise ProbeError("EDA CLI open did not return a session ID.")

    failure = None
    try:
        source = ["--code-file", str(code)] if isinstance(code, Path) else ["--code", code]
        return run_cli(
            executable,
            ["invoke", "--session", session_id, *source,
             "--args", json.dumps(parameters), "--timeout", str((timeout + 5) * 1000)],
            timeout + 10,
        )
    except ProbeError as exc:
        failure = exc
        raise
    finally:
        try:
            run_cli(executable, ["session", "close", "--session", session_id, "--destroy"], timeout)
        except ProbeError as exc:
            detail = f"Could not close EDA session {session_id}: {exc}"
            message = f"{failure} {detail}" if failure else detail
            raise ProbeError(message) from exc


def project_uuid(project):
    # A folder-format project is identified by its directory.
    location = project.parent if project.suffix.lower() == ".eprj3" else project
    return hashlib.sha256(str(location).encode("utf-8")).hexdigest()


def probe(executable, project, timeout):
    project_path = project.as_posix() if project is not None else None
    local_uuid = project_uuid(project) if project is not None else None
    parameters = {"path": project_path, "localUuid": local_uuid, "readyTimeout": timeout * 1000}
    result = invoke_headless(executable, PROBE_CODE, parameters, timeout, project_path)
    if not isinstance(result, dict) or not isinstance(result.get("version"), str):
        raise ProbeError("EDA CLI invoke did not return an editor version.")
    if not result["version"].strip() or not isinstance(result.get("pages"), list):
        raise ProbeError("EDA CLI invoke returned incomplete probe data.")
    if project_path and not isinstance(result.get("project"), dict):
        raise ProbeError("EDA CLI invoke did not return the opened project.")
    return {"ok": True, **result}


def require_schematic(executable, project, timeout):
    """Retry once only if the read-only session was closed and the tree was unavailable."""
    for attempt in range(2):
        try:
            result = probe(executable, project, timeout)
        except ProbeError as exc:
            message = str(exc)
            if (attempt or "Could not close EDA session" in message or not any(
                    reason in message for reason in ("could not open the requested local project",
                                                     "project tree did not become ready",
                                                     "Could not read the opened project's document tree"))):
                raise
        else:
            if any(isinstance(page, dict) and page.get("type") == "schematic_page"
                   for page in result["pages"]):
                return result
            if attempt:
                raise ProbeError("No schematic page found after two reads of the project tree.")
        time.sleep(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="Path to a local EDA project file.")
    parser.add_argument("--require-schematic", action="store_true",
                        help="Require a schematic page in --project. Retry an unavailable tree once.")
    parser.add_argument("--eda", help="Desktop EDA executable name or path (default: search PATH).")
    parser.add_argument("--timeout", type=int, default=60, metavar="SECONDS",
                        help="Time limit for opening a session or waiting for the project tree (default: 60).")
    args = parser.parse_args(argv)
    if args.require_schematic and not args.project:
        parser.error("--require-schematic needs --project")
    if not 1 <= args.timeout <= 3600:
        parser.error("--timeout must be between 1 and 3600 seconds")

    try:
        project = None
        if args.project is not None:
            project = args.project.expanduser().resolve()
            if not project.is_file():
                raise ProbeError(f"Project file does not exist: {project}")
            if project.suffix.lower() not in {".eprj", ".eprj2", ".eprj3"}:
                raise ProbeError("Choose a local .eprj, .eprj2, or .eprj3 project file.")
        inspect = require_schematic if args.require_schematic else probe
        result = inspect(find_eda(args.eda), project, args.timeout)
    except (ProbeError, OSError, RuntimeError) as exc:
        failure = {"ok": False, "error": str(exc), "platform": "EasyEDA Pro", "status": "blocked"}
        if args.require_schematic:
            failure["next_action"] = "Verify the desktop project and a saved schematic page, then retry."
        print(json.dumps(failure), file=sys.stderr)
        return 1

    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
