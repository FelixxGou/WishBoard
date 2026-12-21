#!/usr/bin/env python3
"""Search the desktop EDA system library without opening or editing a project."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

from probe import ProbeError, find_eda, invoke_headless
from requirements_check import fingerprint


SEARCH = """
const {queries, exact, limit} = __CLI__.args;
const api = eda.lib_Device;
const results = [];
for (const q of queries) {
    for (let attempt = 0; ; attempt++) {
        try {
            const rows = exact
                ? await api.searchByProperties({supplierId: q}, undefined, undefined, undefined, limit, 1)
                : await api.search(q, undefined, undefined, undefined, limit, 1);
            results.push(rows);
            break;
        } catch (e) {
            if (attempt >= 5 || !/DOCUMENT_NOT_READY/.test(String(e.code) + ' ' + e.message)) throw e;
            await new Promise(resolve => setTimeout(resolve, 500));
        }
    }
}
return {version: eda.sys_Environment.getEditorCurrentVersion(), results};
"""


def normalize(item):
    if not isinstance(item, dict) or not isinstance(item.get("otherProperty", {}), dict):
        raise ProbeError("Invalid device record from EDA")
    props = item.get("otherProperty", {})
    footprint = item.get("footprint") or {}
    if not isinstance(footprint, dict):
        raise ProbeError("Invalid footprint record from EDA")
    return {
        "lcsc": props.get("Supplier Part"),
        "manufacturer": props.get("Manufacturer"),
        "mpn": props.get("Manufacturer Part"),
        "package": props.get("Supplier Footprint"),
        "footprint": footprint.get("name") or item.get("footprintName"),
        "footprint_uuid": footprint.get("uuid") or item.get("footprintUuid"),
        "device_uuid": item.get("uuid"),
        "datasheet": props.get("Datasheet"),
        "description": item.get("description"),
    }


def catalog(response, queries, exact):
    if not isinstance(response, dict) or not response.get("version"):
        raise ProbeError("Missing EDA library response or version")
    groups = response.get("results")
    if not isinstance(groups, list) or len(groups) != len(queries):
        raise ProbeError("Incomplete search response")
    items, missing = [], []
    for query, group in zip(queries, groups):
        if not isinstance(group, list):
            raise ProbeError(f"Invalid search result for {query}")
        hits = [normalize(row) for row in group]
        if exact:
            hits = [row for row in hits if row["lcsc"] == query]
        if not hits:
            missing.append(query)
        items.extend(hits)
    return {
        "ok": not missing, "mode": "lcsc" if exact else "keyword",
        "version": response["version"], "queried_at": datetime.now(timezone.utc).isoformat(),
        "missing": missing, "items": items,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0: found, 1: no match, 2: input or EDA error.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--keyword", help="Keyword or MPN for candidate discovery.")
    group.add_argument("--lcsc", nargs="+", help="Exact LCSC codes, e.g. C1523 C2913192.")
    parser.add_argument("--limit", type=int, default=10, help="First-page size per query (1-50).")
    parser.add_argument("--output", type=Path, help="Also save JSON to a new file.")
    parser.add_argument("--eda", help="Desktop EDA executable (default: search PATH).")
    parser.add_argument("--timeout", type=int, default=60, help="Session timeout in seconds.")
    args = parser.parse_args()
    if not 1 <= args.limit <= 50 or not 1 <= args.timeout <= 3600:
        parser.error("Use --limit 1-50 and --timeout 1-3600")
    if args.lcsc:
        queries = list(dict.fromkeys(key.upper() for key in args.lcsc))
        if any(not re.fullmatch(r"C[1-9][0-9]*", key) for key in queries):
            parser.error("Expected LCSC codes like C1523")
    else:
        queries = [args.keyword.strip()]
        if not queries[0]:
            parser.error("--keyword cannot be empty")
    try:
        params = {"queries": queries, "exact": bool(args.lcsc), "limit": args.limit}
        response = invoke_headless(find_eda(args.eda), SEARCH, params, args.timeout)
        result = catalog(response, queries, bool(args.lcsc))
        result["catalog_sha256"] = fingerprint(result)
        if args.output:
            with args.output.open("x", encoding="utf-8") as output:
                json.dump(result, output, ensure_ascii=False, indent=2)
    except (ProbeError, OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
