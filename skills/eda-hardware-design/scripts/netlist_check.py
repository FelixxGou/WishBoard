#!/usr/bin/env python3
"""Compare an EasyEDA Pro .enet export with confirmed wiring requirements."""

import argparse
import json
from pathlib import Path
import sys


class InputError(ValueError):
    """Invalid requirements or netlist input."""


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def invalid_constant(value):
    raise InputError(f"invalid JSON constant {value!r}")


def read_json(path):
    return json.loads(
        path.read_text(encoding="utf-8-sig"),
        object_pairs_hook=unique_object,
        parse_constant=invalid_constant,
    )


def require_type(value, expected_type, location):
    if not isinstance(value, expected_type):
        kind = "object" if expected_type is dict else "array"
        raise InputError(f"{location} must be a JSON {kind}")
    return value


def require_name(value, location):
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{location} must be a non-empty string")
    return value


def endpoint_fields(endpoint):
    ref, pin = endpoint
    return {"ref": ref, "pin": pin}


def add_expected_pins(pins, net, location, components, expected):
    require_type(pins, list, location)
    if net is not None and not pins:
        raise InputError(f"{location} must list at least one pin")

    for index, entry in enumerate(pins):
        entry_location = f"{location}[{index}]"
        require_type(entry, dict, entry_location)
        if entry.keys() != {"ref", "pin"}:
            raise InputError(f"{entry_location} must contain exactly 'ref' and 'pin'")
        ref = require_name(entry["ref"], f"{entry_location}.ref")
        pin = require_name(entry["pin"], f"{entry_location}.pin")
        if ref not in components:
            raise InputError(f"{entry_location} references {ref!r}, absent from components")
        endpoint = (ref, pin)
        if endpoint in expected:
            raise InputError(f"{entry_location} repeats pin {pin!r} of {ref!r}")
        expected[endpoint] = net


def parse_requirements(data):
    require_type(data, dict, "requirements")
    if data.keys() != {"components", "nets", "nc"}:
        raise InputError("requirements must contain exactly 'components', 'nets', and 'nc'")

    components = set()
    for index, ref in enumerate(require_type(data["components"], list, "components")):
        require_name(ref, f"components[{index}]")
        if ref in components:
            raise InputError(f"components repeats designator {ref!r}")
        components.add(ref)

    nets = require_type(data["nets"], dict, "nets")
    expected = {}
    for name, pins in nets.items():
        require_name(name, "net name")
        add_expected_pins(pins, name, f"nets[{name!r}]", components, expected)
    add_expected_pins(data["nc"], None, "nc", components, expected)
    return components, set(nets), expected


def parse_netlist(data):
    require_type(data, dict, "netlist")
    version = data.get("version")
    if version != "2.0.0":
        raise InputError(
            "expected an EasyEDA Pro .enet JSON export with version '2.0.0'; "
            f"found version {version!r}"
        )

    components = set()
    actual = {}
    instances = require_type(data.get("components"), dict, "components")
    for instance, component in instances.items():
        location = f"components[{instance!r}]"
        require_type(component, dict, location)
        props = require_type(component.get("props"), dict, f"{location}.props")
        ref = require_name(props.get("Designator"), f"{location}.props.Designator")
        if ref in components:
            raise InputError(f"{location} repeats designator {ref!r}")
        components.add(ref)

        pins = require_type(component.get("pinInfoMap"), dict, f"{location}.pinInfoMap")
        for key, entry in pins.items():
            pin_location = f"{location}.pinInfoMap[{key!r}]"
            require_type(entry, dict, pin_location)
            pin = require_name(entry.get("number"), f"{pin_location}.number")
            if pin != key:
                raise InputError(f"{pin_location}.number {pin!r} does not match its key")
            net = entry.get("net")
            if net != "":
                require_name(net, f"{pin_location}.net")
            actual[(ref, pin)] = net or None

    return components, actual


def compare(expected_components, checked_nets, expected, actual_components, actual):
    differences = [
        {"code": "component_missing", "ref": ref}
        for ref in sorted(expected_components - actual_components)
    ]
    differences.extend(
        {"code": "component_unexpected", "ref": ref}
        for ref in sorted(actual_components - expected_components)
    )

    for endpoint, net in sorted(expected.items()):
        if endpoint not in actual:
            differences.append({
                "code": "pin_unlisted", **endpoint_fields(endpoint), "expected_net": net,
            })
        elif actual[endpoint] != net:
            differences.append({
                "code": "nc_connected" if net is None else "pin_net_mismatch",
                **endpoint_fields(endpoint),
                "expected_net": net,
                "actual_net": actual[endpoint],
            })

    for endpoint, net in sorted(actual.items()):
        if net in checked_nets and endpoint not in expected:
            differences.append({
                "code": "net_unexpected_pin", **endpoint_fields(endpoint), "actual_net": net,
            })

    return {
        "ok": not differences,
        "component_counts": {"expected": len(expected_components), "actual": len(actual_components)},
        "differences": differences,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requirements", required=True, type=Path, help="Confirmed requirements JSON file.")
    parser.add_argument("--netlist", required=True, type=Path, help="EasyEDA Pro .enet JSON export (version 2.0.0).")
    args = parser.parse_args(argv)

    path = args.requirements
    try:
        requirements = parse_requirements(read_json(path))
        path = args.netlist
        netlist = parse_netlist(read_json(path))
    except (ValueError, OSError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": f"{path}: {exc}"}), file=sys.stderr)
        return 2

    result = compare(*requirements, *netlist)
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
