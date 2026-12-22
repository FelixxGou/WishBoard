#!/usr/bin/env python3
"""Validate selections against a reviewed plan and build a preliminary BOM."""

import argparse
import csv
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re
import sys

from requirements_check import check_fields, check_properties, check_text, fingerprint, read_json
from task_check import check_plan


IDENTITY = ("manufacturer", "mpn", "package", "lcsc")
COLUMNS = ("refs", "per_board", "quantity", *IDENTITY, "footprint", "specified_refs",
           "requirement_ids", "evidence", "reason", "stock", "unit_cny", "subtotal_cny",
           "quote_date", "quote_source", "trace")


def text_field(value, label):
    issues = []
    check_text(value, label, issues)
    if issues or value != value.strip():
        raise ValueError(f"{label} needs concrete text without surrounding whitespace")
    return value


def ref_id(ref):
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Z]+[1-9][0-9]*", ref):
        raise ValueError(f"Invalid reference {ref!r}. Use individual designators like U1 or R12")
    return ref


def strings(values, label):
    if not isinstance(values, list) or not all(isinstance(x, str) for x in values):
        raise ValueError(f"{label} must be an array of strings")
    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate entries in {label}")
    return set(values)


def read_provided(path):
    """Read a supplied BOM as constraints. Never treat its rows as extra parts."""
    aliases = {
        "designator": "refs", "位号": "refs", "manufacturer part": "mpn", "型号": "mpn",
        "supplier part": "lcsc", "立创编号": "lcsc", "封装": "package", "制造商": "manufacturer",
        "数量": "quantity", "qty": "quantity", "manufacturer part number": "mpn",
        "制造商料号": "mpn", "制造商编号": "mpn", "供应商编号": "lcsc", "lcsc part #": "lcsc",
        "supplier footprint": "package", "供应商封装": "package",
    }
    locks = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        fields = [s.strip().lower() for s in reader.fieldnames or []]
        reader.fieldnames = [aliases.get(s, s) for s in fields]
        names = set(reader.fieldnames)
        if len(names) != len(fields) or "refs" not in names or not names.intersection({"mpn", "lcsc"}):
            raise ValueError("Supplied CSV needs unique headers including refs and mpn or lcsc")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"Malformed CSV row {reader.line_num}")
            refs = re.split(r"[,，;；\s]+", row["refs"].strip())
            if row.get("quantity", "").strip() and int(row["quantity"]) != len(refs):
                raise ValueError(f"CSV row {reader.line_num}: quantity differs from designator count")
            for ref in refs:
                if ref_id(ref) in locks:
                    raise ValueError(f"Duplicate supplied reference {ref}")
                locks[ref] = {k: row[k].strip() for k in IDENTITY if row.get(k, "").strip()}
    if not locks:
        raise ValueError("Supplied CSV contains no parts")
    return locks


def check_locks(locks, placements, issues):
    if not isinstance(locks, dict):
        raise ValueError("specified must map references to required part fields")
    for ref, expected in locks.items():
        ref_id(ref)
        if (not isinstance(expected, dict) or set(expected) - set(IDENTITY)
                or not {"mpn", "lcsc"}.intersection(expected)):
            raise ValueError(f"{ref}: specify mpn or lcsc and optional manufacturer/package")
        if ref not in placements:
            issues.append(f"Missing specified part {ref}")
            continue
        for key, value in expected.items():
            if placements[ref][key] != text_field(value, f"{ref}.{key}"):
                issues.append(f"{ref}: specified {key} {value!r} cannot be replaced by {placements[ref][key]!r}")


def lookup(part, catalog, issues, warnings):
    code = part["lcsc"]
    if code is None:
        return None
    if not isinstance(code, str) or not re.fullmatch(r"C[1-9][0-9]*", code):
        raise ValueError("lcsc must be a C code or null")
    if not isinstance(catalog, dict) or catalog.get("mode") != "lcsc" or catalog.get("ok") is not True:
        issues.append(f"{code}: supply a successful exact catalog from part_search.py --lcsc")
        return None
    items = catalog.get("items")
    if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
        raise ValueError("Invalid catalog items")
    matches = [item for item in items if item.get("lcsc") == code]
    if len(matches) != 1:
        issues.append(f"{code}: expected one exact match, found {len(matches)}")
        return None
    item = matches[0]
    for key in IDENTITY:
        if (key in ("manufacturer", "package") and item.get(key) in ("", None)
                and part.get("sources", {}).get(key)):
            warnings.append(f"{code}: {key} missing in EDA, verify supplemental source")
            continue
        if item.get(key) != part[key]:
            issues.append(f"{code}: {key} differs from EDA library ({item.get(key)!r})")
    for key in ("device_uuid", "footprint", "footprint_uuid"):
        check_text(item.get(key) or "", f"{code}.{key}", issues)
    return item


def trace_part(part, item):
    sources = part.get("sources", {})
    provenance = {}
    for key in IDENTITY:
        if item and item.get(key):
            provenance[key] = "EDA"
        elif part[key] is not None:
            provenance[key] = sources.get(key, part["evidence"])
    return {
        "refs": part["refs"], "requirement_ids": part["requirement_ids"],
        "role": part.get("role"), "attributes": part.get("attributes", {}),
        "sources": sources, "identity_sources": provenance, "evidence": part["evidence"],
    }


def check_constraints(brief, parts, scope, issues, warnings):
    for req in brief["requirements"]:
        identifier = req["id"]
        if identifier not in scope:
            continue
        problems = issues if req["priority"] == "必须" else warnings
        for rule in req.get("hardware", []):
            role = rule["role"]
            matches = [part for part in parts if part.get("role") == role]
            label = f"{identifier}/{role}"
            count = sum(len(p["refs"]) for p in matches)
            if not count or (rule["count"] is not None and count != rule["count"]):
                problems.append(f"{label}: expected {rule['count'] or 'at least one'}, got {count}")
            if rule.get("same_model") and len({(p["manufacturer"], p["mpn"]) for p in matches}) > 1:
                problems.append(f"{label}: must use the same model")
            for part in matches:
                refs = ",".join(part["refs"])
                if identifier not in part["requirement_ids"]:
                    problems.append(f"{label}: {refs} missing requirement link")
                for key, expected in rule["attributes"].items():
                    actual = part[key] if key in IDENTITY else part.get("attributes", {}).get(key)
                    if actual != expected:
                        problems.append(f"{label}: {refs} {key} expected {expected!r}, got {actual!r}")


def apply_quote(row, quote, issues, warnings):
    row.update(stock=None, unit_cny=None, subtotal_cny=None, quote_date=None, quote_source=None)
    if quote is None:
        return
    check_fields(quote, {"source", "date", "stock", "unit_cny", "quantity"}, "quote")
    text_field(quote["source"], "quote.source")
    when = date.fromisoformat(text_field(quote["date"], "quote.date"))
    if when > date.today():
        raise ValueError("quote.date cannot be in the future")
    stock = quote["stock"]
    if stock is not None and (type(stock) is not int or stock < 0):
        raise ValueError("quote.stock must be a nonnegative integer or null")
    row.update(stock=stock, quote_source=quote["source"], quote_date=when.isoformat())
    if stock is not None and stock < row["quantity"]:
        warnings.append(f"{row['mpn']}: stock short by {row['quantity'] - stock}")
    price = quote["unit_cny"]
    if price is None:
        if quote["quantity"] is not None or stock is None:
            raise ValueError("A stock-only quote needs stock and null quantity")
        return
    if type(quote["quantity"]) is not int or quote["quantity"] != row["quantity"]:
        issues.append(f"{row['mpn']}: recheck unit price for {row['quantity']} units")
        return
    if not isinstance(price, str) or not re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,8})?", price):
        raise ValueError("quote.unit_cny must be a decimal string, e.g. 0.023")
    row.update(unit_cny=price, subtotal_cny=str(Decimal(price) * row["quantity"]))


def build(brief, plan, selection, catalog=None, provided=None):
    report = check_plan(brief, plan)
    if not report["ok"]:
        return {"ok": False, "source": "plan", "review": report}
    check_fields(selection, {"plan_sha256", "task_id", "completed", "boards", "specified", "parts"}, "selection")
    issues, warnings = [], []
    task_id = text_field(selection["task_id"], "task_id")
    tasks = {t["id"]: t for t in plan["tasks"]}
    if selection["plan_sha256"] != report["plan_sha256"]:
        issues.append("Plan changed. Restore the approved plan or obtain approval for the revision")
    if task_id not in tasks or (plan["board_flow"] and plan["board_flow"]["bom"] != task_id):
        issues.append(f"{task_id} is not the BOM task")
    if task_id in report["blocked_by"]:
        issues.extend(report["blocked_by"][task_id])
    completed = strings(selection["completed"], "completed")
    if completed - tasks.keys() or task_id in completed or completed.intersection(report["blocked_by"]):
        issues.append("Invalid completed task IDs")
    if issues:
        return {"ok": False, "issues": issues}
    for key in completed | {task_id}:
        missing = set(tasks[key]["depends_on"]) - completed
        if missing:
            issues.append(f"{key}: unfinished prerequisites {sorted(missing)}")
    boards = selection["boards"]
    if type(boards) is not int or boards < 1:
        raise ValueError("boards must be a positive integer")
    parts = selection["parts"]
    if not isinstance(parts, list) or not parts:
        raise ValueError("parts must be a nonempty array")
    requirements = {r["id"] for r in brief["requirements"]}
    if isinstance(catalog, dict) and "catalog_sha256" in catalog:
        raw = {k: v for k, v in catalog.items() if k != "catalog_sha256"}
        if fingerprint(raw) != catalog["catalog_sha256"]:
            issues.append("Catalog changed after lookup. Restore the raw snapshot and use sources")
    groups, placements, covered = {}, {}, set()
    by_code = {}
    for index, part in enumerate(parts):
        label = f"parts[{index}]"
        check_fields(part, {*IDENTITY, "refs", "requirement_ids", "evidence", "reason", "quote"},
                     label, {"role", "attributes", "sources"})
        if part.get("role", "") != "":
            text_field(part["role"], f"{label}.role")
        for field in ("attributes", "sources"):
            check_properties(part.get(field, {}), f"{label}.{field}", issues)
        if set(IDENTITY).intersection(part.get("attributes", {})):
            issues.append(f"{label}: identity fields cannot be overridden in attributes")
        for key in ("manufacturer", "mpn", "package", "evidence", "reason"):
            text_field(part[key], f"{label}.{key}")
        refs = strings(part["refs"], f"{label}.refs")
        links = strings(part["requirement_ids"], f"{label}.requirement_ids")
        if not refs or not links or links - requirements:
            issues.append(f"{label}: require designators and valid requirement IDs")
        covered.update(links)
        for ref in refs:
            if ref_id(ref) in placements:
                issues.append(f"Duplicate designator {ref}")
            placements[ref] = part
        item = lookup(part, catalog, issues, warnings)
        key = tuple(part[k] for k in IDENTITY)
        if part["lcsc"] and by_code.setdefault(part["lcsc"], key) != key:
            issues.append(f"{label}: conflicting identities for {part['lcsc']}")
        row = groups.setdefault(key, {
            **dict(zip(IDENTITY, key)), "refs": [], "requirement_ids": [], "reason": [], "evidence": [],
            "footprint": item.get("footprint") if item else None,
            "device_uuid": item.get("device_uuid") if item else None,
            "footprint_uuid": item.get("footprint_uuid") if item else None,
            "quote": None, "trace": [],
        })
        row["trace"].append(trace_part(part, item))
        row["refs"].extend(part["refs"])
        for field, values in (("requirement_ids", part["requirement_ids"]),
                              ("reason", [part["reason"]]), ("evidence", [part["evidence"]])):
            row[field].extend(v for v in values if v not in row[field])
        if part["quote"] is not None:
            if row["quote"] is not None and row["quote"] != part["quote"]:
                issues.append(f"{label}: conflicting quotes for the same part")
            row["quote"] = part["quote"]
    scope = set(tasks[task_id]["requirement_ids"])
    check_constraints(brief, parts, scope | covered, issues, warnings)
    uncovered = scope - covered
    if uncovered:
        issues.append(f"BOM task requirements not covered: {sorted(uncovered)}")
    locks = selection["specified"]
    check_locks(brief.get("specified", {}), placements, issues)
    check_locks(locks, placements, issues)
    if provided is not None:
        check_locks(provided, placements, issues)
    rows = list(groups.values())
    specified_refs = locks.keys() | (provided or {}).keys() | brief.get("specified", {}).keys()
    for row in rows:
        row["specified_refs"] = sorted(set(row["refs"]) & specified_refs)
        row["per_board"] = len(row["refs"])
        row["quantity"] = boards * row["per_board"]
        if not row["lcsc"]:
            warnings.append(f"{row['mpn']}: no LCSC code, independently verify part and footprint")
        apply_quote(row, row.pop("quote"), issues, warnings)
    if issues:
        return {"ok": False, "issues": issues}
    priced = [Decimal(row["subtotal_cny"]) for row in rows if row["subtotal_cny"] is not None]
    return {
        "ok": True, "stage": "preliminary", "task_id": task_id,
        "brief_sha256": report["brief_sha256"], "plan_sha256": report["plan_sha256"],
        "catalog": {k: catalog.get(k) for k in ("version", "queried_at", "catalog_sha256")}
        if isinstance(catalog, dict) else None,
        "selection_sha256": fingerprint(selection),
        "priced_lines": len(priced), "line_count": len(rows),
        "priced_subtotal_cny": str(sum(priced)) if priced else None,
        "boards": boards, "items": rows, "warnings": warnings,
        "unpriced": [r["mpn"] for r in rows if r["unit_cny"] is None],
        "total_cny": str(sum(priced)) if len(priced) == len(rows) else None,
    }


def cell(value):
    if isinstance(value, list):
        value = json.dumps(value, ensure_ascii=False) if value and isinstance(value[0], dict) else ", ".join(value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_csv(path, result):
    if not result["ok"]:
        raise ValueError("Cannot export invalid BOM")
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow((*COLUMNS, "stage", "revision", "grade"))
        for row in result["items"]:
            writer.writerow([cell(row[key]) for key in COLUMNS] +
                            [result["stage"], result.get("revision", ""), result.get("grade", "preview")])


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="Exit 0: preliminary BOM, 1: unresolved issues, 2: input/output error.",
    )
    parser.add_argument("--input", help="JSON containing brief, plan, selection. Use - for stdin.")
    parser.add_argument("--requirements", type=Path, help="Original confirmed design brief JSON.")
    parser.add_argument("--plan", type=Path, help="Approved task plan JSON.")
    parser.add_argument("--selection", help="Selection JSON file, or - for stdin.")
    parser.add_argument("--catalog", type=Path, help="Exact catalog JSON from part_search.py --lcsc.")
    parser.add_argument("--provided", type=Path, help="User-mandated CSV with refs and mpn or lcsc.")
    parser.add_argument("--csv", type=Path, help="Write a new UTF-8 CSV file only after successful checks.")
    args = parser.parse_args()
    files = (args.requirements, args.plan, args.selection)
    if (args.input and any(files)) or (not args.input and not all(files)):
        parser.error("Use --input or supply --requirements, --plan and --selection together")
    try:
        source = args.input or args.selection
        raw = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
        if args.input:
            bundle = read_json(raw, source)
            check_fields(bundle, {"brief", "plan", "selection"}, "input")
        else:
            bundle = {
                "brief": read_json(args.requirements.read_bytes(), args.requirements),
                "plan": read_json(args.plan.read_bytes(), args.plan),
                "selection": read_json(raw, source),
            }
        catalog = read_json(args.catalog.read_bytes(), args.catalog) if args.catalog else None
        provided = read_provided(args.provided) if args.provided else None
        result = build(**bundle, catalog=catalog, provided=provided)
        if result["ok"] and args.csv:
            write_csv(args.csv, result)
    except (ValueError, OSError, csv.Error, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
