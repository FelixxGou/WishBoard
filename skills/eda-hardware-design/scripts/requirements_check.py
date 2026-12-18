#!/usr/bin/env python3
"""Check a hardware design brief before presenting it for human review."""

import argparse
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


def check_fields(data, fields, location):
    if not isinstance(data, dict):
        raise ValueError(f"{location} must be a JSON object")
    missing = fields - data.keys()
    extra = data.keys() - fields
    if missing:
        raise ValueError(f"{location} is missing fields: {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"{location} has unexpected fields: {', '.join(sorted(extra))}")


def check_text(value, location, issues):
    if not isinstance(value, str):
        raise ValueError(f"{location} must be a string")
    if not value.strip() or value.strip().casefold() in PLACEHOLDERS:
        issues.append(f"{location} needs a concrete value")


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
        check_fields(item, ITEM_FIELDS, location)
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
    return {
        "ok": not issues and not questions,
        "issues": issues,
        "open_questions": questions,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Exit 0: ready for review, 1: unresolved items, 2: invalid input.",
    )
    parser.add_argument("--requirements", required=True, help="Design brief JSON path, or - for UTF-8 stdin.")
    args = parser.parse_args(argv)
    try:
        if args.requirements == "-":
            raw = sys.stdin.buffer.read()
        else:
            raw = Path(args.requirements).read_bytes()
        brief = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=unique_object,
            parse_constant=invalid_constant,
        )
        result = check_brief(brief)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
