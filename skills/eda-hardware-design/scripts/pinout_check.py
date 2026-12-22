#!/usr/bin/env python3
"""Check a proposed pin assignment against a published BOM and a sourced pin table."""

import argparse
import json
from pathlib import Path
import sys

from bom import IDENTITY, ref_id, strings, text_field
from requirements_check import check_fields, fingerprint, read_json


def positions(result):
    return {
        ref: {k: item[k] for k in (*IDENTITY, "footprint", "footprint_uuid", "device_uuid")}
        | {"role": trace["role"], "attributes": trace["attributes"]}
        for item in result["items"] for trace in item["trace"] for ref in trace["refs"]
    }


def check_pinout(result, data):
    check_fields(data, {"placement_sha256", "devices", "nets", "assignments"}, "pinout")
    if not result["ok"] or result["stage"] != "bom":
        raise ValueError("A published BOM is required before pin assignment")
    parts = positions(result)
    issues = []
    if data["placement_sha256"] != fingerprint(parts):
        issues.append("Pinout was prepared for different BOM positions")
    for key in ("devices", "assignments"):
        if not isinstance(data[key], list) or not data[key]:
            raise ValueError(f"{key} must be a nonempty array")
    nets = strings(data["nets"], "nets")
    if not nets:
        raise ValueError("List the required nets")
    for net in nets:
        text_field(net, "net")
    pads, devices = {}, set()
    for device in data["devices"]:
        check_fields(device, {"ref", "mpn", "source", "pads"}, "device")
        ref = ref_id(device["ref"])
        text_field(device["source"], f"{ref}.source")
        if ref in devices or ref not in parts or parts[ref]["mpn"] != device["mpn"]:
            issues.append(f"{ref}: repeated device or BOM model mismatch")
        devices.add(ref)
        if not isinstance(device["pads"], list) or not device["pads"]:
            raise ValueError(f"{ref}: provide a pin table")
        for pad in device["pads"]:
            check_fields(pad, {"pad", "resource", "functions", "reserved"}, "pad")
            key = ref, text_field(pad["pad"], "pad")
            text_field(pad["resource"], "resource")
            if type(pad["reserved"]) is not bool:
                raise ValueError("reserved must be boolean")
            for function in strings(pad["functions"], "functions"):
                text_field(function, "function")
            if key in pads:
                issues.append(f"{key}: repeated pad definition")
            pads[key] = pad
    assigned, used, outputs, seen = set(), set(), {}, set()
    for row in data["assignments"]:
        check_fields(row, {"ref", "pad", "function", "net", "direction"}, "assignment")
        ref = ref_id(row["ref"])
        key = ref, text_field(row["pad"], "pad")
        net = text_field(row["net"], "net")
        function = text_field(row["function"], "function")
        if row["direction"] not in ("in", "out", "open_drain", "passive", "bidir"):
            raise ValueError("Invalid pin direction")
        if key not in pads:
            issues.append(f"{key}: unknown pad")
            continue
        pad = pads[key]
        resource = ref, pad["resource"].upper()
        if key in assigned or resource in used:
            issues.append(f"{key}: duplicate pad or resource {resource[1]}")
        if pad["reserved"] or function not in pad["functions"]:
            issues.append(f"{key}: reserved or unsupported function {function}")
        if row["direction"] == "out" and outputs.setdefault(net, key) != key:
            issues.append(f"{net}: multiple push-pull drivers")
        assigned.add(key)
        used.add(resource)
        seen.add(net)
    for name in sorted(nets ^ seen):
        issues.append(f"{name}: missing or undeclared net")
    for ref in sorted(devices - {key[0] for key in assigned}):
        issues.append(f"{ref}: no assigned pins")
    return {"ok": not issues, "issues": issues, "assigned": len(assigned),
            "nets": len(seen), "pinout_sha256": fingerprint(data)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit 0 valid, 1 conflicts, 2 input error.")
    parser.add_argument("--bom", type=Path, required=True, help="Published bom.json")
    parser.add_argument("--pinout", type=Path, required=True, help="Pin table and assignments JSON")
    args = parser.parse_args()
    try:
        report = check_pinout(*(read_json(p.read_bytes(), p) for p in (args.bom, args.pinout)))
    except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
