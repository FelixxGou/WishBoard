#!/usr/bin/env python3
"""Check a hardware design brief before presenting it for human review."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


BRIEF_FIELDS = {"goal", "requirements", "notes", "open_questions"}
ITEM_FIELDS = {"id", "category", "priority", "statement", "acceptance"}
PLACEHOLDERS = {"tbd", "todo", "?", "？", "待定", "待补充", "待确认", "未知"}


def unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"Duplicate JSON key {key!r}")
        data[key] = value
    return data


def invalid_constant(value):
    raise ValueError(f"Invalid JSON constant {value!r}")


def read_json(raw, label):
    try:
        return json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=unique_object,
            parse_constant=invalid_constant,
        )
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from exc


def check_fields(data, fields, location, optional=()):
    if not isinstance(data, dict):
        raise ValueError(f"{location} must be a JSON object")
    missing = fields - data.keys()
    extra = data.keys() - fields - set(optional)
    if missing:
        raise ValueError(f"{location} is missing fields: {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"{location} has unexpected fields: {', '.join(sorted(extra))}")


def check_text(value, location, issues):
    if not isinstance(value, str):
        raise ValueError(f"{location} must be a string")
    if not value.strip() or value.strip().casefold() in PLACEHOLDERS:
        issues.append(f"{location} needs a concrete value")


def fingerprint(data):
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_properties(values, location, issues):
    if not isinstance(values, dict):
        raise ValueError(f"{location} must be an object")
    for key, value in values.items():
        check_text(key, location, issues)
        check_text(value, f"{location}.{key}", issues)


def check_hardware(rules, location, issues):
    if not isinstance(rules, list):
        raise ValueError(f"{location} must be an array")
    roles = set()
    for i, rule in enumerate(rules):
        label = f"{location}[{i}]"
        check_fields(rule, {"role", "count", "attributes"}, label, {"same_model"})
        role = rule["role"]
        check_text(role, f"{label}.role", issues)
        if role in roles:
            issues.append(f"{label}: repeated role {role}")
        roles.add(role)
        count = rule["count"]
        if count is not None and (type(count) is not int or count < 1):
            raise ValueError(f"{label}.count must be a positive integer or null")
        if not isinstance(rule.get("same_model", False), bool):
            raise ValueError(f"{label}.same_model must be boolean")
        check_properties(rule["attributes"], f"{label}.attributes", issues)


def check_brief(brief):
    check_fields(brief, BRIEF_FIELDS, "Design brief")
    issues = []
    check_text(brief["goal"], "goal", issues)
    for field in ("requirements", "notes", "open_questions"):
        if not isinstance(brief[field], list):
            raise ValueError(f"{field} must be a JSON array")
    for field in ("notes", "open_questions"):
        for index, value in enumerate(brief[field]):
            check_text(value, f"{field}[{index}]", issues)

    if not brief["requirements"]:
        issues.append("Include at least one item in requirements")
    seen = set()
    for index, item in enumerate(brief["requirements"]):
        location = f"requirements[{index}]"
        check_fields(item, ITEM_FIELDS, location, {"hardware"})
        check_hardware(item.get("hardware", []), f"{location}.hardware", issues)
        for field in ("category", "statement", "acceptance"):
            check_text(item[field], f"{location}.{field}", issues)
        identifier = item["id"]
        if not isinstance(identifier, str) or not re.fullmatch(r"REQ-[1-9][0-9]*", identifier):
            issues.append(f"{location}.id must use the form REQ-1, REQ-2, ...")
        elif identifier in seen:
            issues.append(f"{location}.id repeats {identifier}")
        else:
            seen.add(identifier)
        if item["priority"] not in ("必须", "偏好"):
            issues.append(f"{location}.priority must be 必须 or 偏好")

    questions = brief["open_questions"]
    result = {
        "ok": not issues and not questions,
        "issues": issues,
        "open_questions": questions,
    }
    if result["ok"]:
        result["brief_sha256"] = fingerprint(brief)
    return result


def changed_fields(previous, current):
    """Report edits without copying the contents of either brief into logs."""
    changes = [key for key in ("goal", "notes") if previous[key] != current[key]]
    before = {item["id"]: item for item in previous["requirements"]}
    after = {item["id"]: item for item in current["requirements"]}
    for ref, item in before.items():
        if ref not in after:
            changes.append(f"{ref} removed")
        else:
            changes.extend(
                f"{ref}.{key}" for key in sorted(item.keys() | after[ref].keys())
                if item.get(key) != after[ref].get(key)
            )
    changes.extend(f"{ref} added" for ref in after if ref not in before)
    if [ref for ref in before if ref in after] != [ref for ref in after if ref in before]:
        changes.append("requirements order")
    return changes


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Exit 0: ready for review, 1: unresolved items, 2: invalid input.",
    )
    parser.add_argument("--requirements", required=True, help="Design brief JSON path, or - for UTF-8 stdin.")
    parser.add_argument("--previous", type=Path, help="Compare with an earlier confirmed brief JSON file.")
    args = parser.parse_args(argv)
    try:
        if args.requirements == "-":
            raw = sys.stdin.buffer.read()
        else:
            raw = Path(args.requirements).read_bytes()
        brief = read_json(raw, args.requirements)
        result = check_brief(brief)
        if args.previous and result["ok"]:
            previous = read_json(args.previous.read_bytes(), args.previous)
            review = check_brief(previous)
            if not review["ok"]:
                raise ValueError("--previous must be a valid brief without open questions")
            result["previous_sha256"] = review["brief_sha256"]
            result["changes"] = changed_fields(previous, brief)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
