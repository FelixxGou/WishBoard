"""Offline checks for BOM-bound placement and independent canvas readback."""

import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/eda-hardware-design/scripts"))
import place
import probe
from requirements_check import fingerprint


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.part = dict(lcsc="C1", mpn="Demo", manufacturer="Example", footprint="C0402",
                         package="0402", device_uuid="dev", footprint_uuid="fp",
                         trace=[dict(role="cap", attributes={}, refs=["C1"])])
        self.bom = dict(items=[self.part])
        digest = fingerprint(place.positions(self.bom))
        self.bom["placement_sha256"] = digest
        self.pinout = dict(placement_sha256=digest, devices=[dict(ref="C1", pads=[dict(pad="1")])])
        self.row = dict(ref="C1", page="电源", x=200, y=300, mirror=False, rotation=90)
        self.layout = dict(placement_sha256=digest, components=[self.row])
        self.pages = [dict(type="schematic_page", name="电源", uuid="pid")]
        self.source = dict(ref="C1", device_uuid="dev", footprint_uuid="fp", library_uuid="lib",
                           symbol_uuid="symbol", numbers=["1", "2"])
        self.item = dict(self.row, page="pid", mpn="Demo", footprint="C0402", lcsc="C1",
                         id="primitive", symbol_id="s", device_id="d", footprint_id="f", bom=True, pcb=True,
                         pins=[dict(number="1", x=200, y=285.5, rotation=90),
                               dict(number="2", x=200, y=314.5, rotation=270)])
        self.written = dict(sources=[self.source], components=[self.item])

    def groups(self):
        return place.prepare(self.bom, self.pinout, self.layout, self.pages)

    def test_bom_and_layout_binding(self):
        self.assertEqual(self.groups()[0]["items"][0]["pads"], ["1"])
        for change in (dict(ref="C2"), dict(x=True), dict(y=float("inf")), dict(rotation=45),
                       dict(page="其他"), dict(mirror=1), dict(lcsc="C2")):
            self.layout["components"] = [dict(self.row, **change)]
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.groups()
        self.layout["components"] = [self.row, self.row]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.groups()
        self.layout["components"] = [self.row]
        self.layout["placement_sha256"] = "old"
        with self.assertRaisesRegex(ValueError, "same placements"):
            self.groups()

    def test_missing_library_or_incomplete_layout(self):
        self.part["trace"][0]["refs"].append("C2")
        self.bom["placement_sha256"] = self.pinout["placement_sha256"] = self.layout["placement_sha256"] = (
            fingerprint(place.positions(self.bom)))
        with self.assertRaisesRegex(ValueError, "Missing BOM"):
            self.groups()
        self.layout["components"].append(dict(self.row, ref="C2"))
        with self.assertRaisesRegex(ValueError, "anchor"):
            self.groups()
        self.part["lcsc"] = None
        self.bom["placement_sha256"] = self.pinout["placement_sha256"] = self.layout["placement_sha256"] = (
            fingerprint(place.positions(self.bom)))
        with self.assertRaisesRegex(ValueError, "library mapping"):
            self.groups()

    def test_pin_precision_and_persistence(self):
        after = copy.deepcopy(self.written)
        after["components"][0]["pins"].reverse()
        rows = place.verify(self.groups(), self.written, after)
        self.assertEqual(rows["C1"]["pins"][0]["y"], 285.5)
        after["components"][0]["pins"][0]["y"] = 315
        with self.assertRaisesRegex(probe.ProbeError, "changed"):
            place.verify(self.groups(), self.written, after)

    def test_wrong_canvas_data_is_blocked(self):
        for key in ("ref", "page", "mpn", "lcsc", "footprint", "rotation", "x", "y", "mirror",
                    "device_id", "symbol_id", "footprint_id", "pcb", "bom", "pins"):
            with self.subTest(key=key), self.assertRaises(probe.ProbeError):
                place.verify(self.groups(), self.written, dict(components=[dict(self.item, **{key: None})]))
        for rows in ([], [self.item, self.item]):
            with self.assertRaises(probe.ProbeError):
                place.verify(self.groups(), self.written, dict(components=rows))
        self.source["numbers"] = ["1", "3"]
        with self.assertRaisesRegex(probe.ProbeError, "pin numbers"):
            place.verify(self.groups(), self.written, self.written)

    def test_no_replayed_writes_or_success_after_failed_format(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "board.eprj3"
            file.with_suffix(".esch2").write_text("sample")
            with patch("probe.invoke_headless", side_effect=probe.ProbeError("timeout")) as invoke:
                with self.assertRaisesRegex(probe.ProbeError, "timeout"):
                    place.place("eda", file, self.groups(), 60)
                invoke.assert_called_once()
            with patch("probe.invoke_headless", return_value=self.written) as invoke, \
                    patch("probe.run_cli", return_value={"ok": False}):
                with self.assertRaisesRegex(probe.ProbeError, "format"):
                    place.place("eda", file, self.groups(), 60)
                self.assertEqual([c.args[2]["write"] for c in invoke.call_args_list], [True, False])
