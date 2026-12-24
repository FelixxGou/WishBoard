"""Deterministic PCB placement, footprint geometry and readback checks."""

import json
from pathlib import Path
import tempfile
import unittest

import test_design_state as fixtures
from design_state import verify_layout_review
import pcb_layout as layout


def component(ref, x=0, y=0, bounds=(-1, -1, 1, 1), rotation=0):
    return dict(ref=ref, x=x, y=y, rotation=rotation, bounds=bounds, layer=1, locked=False)


class PcbLayoutTests(unittest.TestCase):
    def setUp(self):
        self.board = dict(width_mm=20, height_mm=16)
        self.rules = dict(edge_mm=1, gap_mm=0.5)
        self.parts = {ref: dict(x=0, y=0, rotation=0, bounds=[-1, -1, 1, 1])
                      for ref in ("C1", "C2", "U1")}
        self.parts["U1"]["bounds"] = [-2, -2, 2, 2]
        self.pins = {("C1", "1"): "A", ("U1", "1"): "A", ("C2", "1"): None}

    def plan(self, **options):
        return layout.plan(self.parts, self.board, dict(self.rules, **options), self.pins)

    def test_order_independent_and_network_proximity(self):
        first = self.plan()
        self.parts = dict(reversed(list(self.parts.items())))
        self.pins = dict(reversed(list(self.pins.items())))
        self.assertEqual(first, self.plan())
        self.assertEqual(first["U1"]["bounds"], [8, 6, 12, 10])
        c = first["C1"]
        self.assertAlmostEqual(abs(c["x"] - 10) + abs(c["y"] - 8), 3.501)

    def test_fixed_area_keepout_and_near(self):
        result = self.plan(fixed_mm={"U1": [5, 5]}, keepouts_mm=[[8, 1, 10, 8]],
                           groups=[dict(refs=["C1"], bounds_mm=[8, 1, 19, 7])], near={"C1": "U1"})
        self.assertEqual(result["U1"]["bounds"], [3, 3, 7, 7])
        self.assertGreaterEqual(result["C1"]["bounds"][0], 10.5)
        self.assertEqual(result["C1"]["y"], 5)

    def test_rotate_about_offset_anchor(self):
        part = dict(x=10, y=12, rotation=0, bounds=[9, 10, 14, 15])
        self.assertEqual(layout.offsets(part, 90), (-3, -1, 2, 4))
        self.assertEqual(layout.offsets(dict(part, rotation=90), 0), (-2, -4, 3, 1))

    def test_no_overlaps_or_silent_fallback(self):
        for options in (dict(fixed_mm={"U1": [2, 2]}),
                        dict(fixed_mm={"U1": [6, 6], "C1": [9.3, 6]}),
                        dict(keepouts_mm=[[0, 0, 20, 16]]),
                        dict(groups=[dict(refs=["U1"], bounds_mm=[1, 1, 3, 3])])):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "no clear position"):
                self.plan(**options)

    def test_invalid_constraints(self):
        for options in (dict(gap_mm=False), dict(edge_mm=-1), dict(rotation_deg={"U1": 45}),
                        dict(fixed_mm={"C7": [1, 2]}), dict(near={"C1": "C2", "C2": "C1"}),
                        dict(near={"C2": "R1"}), dict(margin=2),
                        dict(groups=[dict(refs=["C1", "C1"], bounds_mm=[1, 1, 10, 8])])):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.plan(**options)

    def test_geometry_rejects_missing_duplicate_locked_or_wrong_side(self):
        row = component("U1")
        for rows in ([], [row, row], [dict(row, locked=True)], [dict(row, layer=2)],
                     [dict(row, rotation=45)], [dict(row, bounds=[0, 0, 0, 0])]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                layout.geometry(rows, {"U1"})

    def test_readback_must_match_position_orientation_extents_and_gap(self):
        row = component("U1", 200, 200, [150, 150, 250, 250], 90)
        planned = layout.geometry([row], {"U1"})
        self.assertAlmostEqual(planned["U1"]["x"], 5.08)
        layout.verify([row], planned, self.board, self.rules)
        for bad in (dict(row, rotation=0), dict(row, x=201), dict(row, bounds=[150, 150, 252, 250])):
            with self.subTest(row=bad), self.assertRaises(ValueError):
                layout.verify([bad], planned, self.board, self.rules)
        with self.assertRaisesRegex(ValueError, "clearance"):
            layout.verify([row], planned, self.board, dict(self.rules, keepouts_mm=[[4, 4, 6, 6]]))

    def test_template_coordinates_fit_example_board(self):
        assets = fixtures.SCRIPTS.parent / "assets"
        rules = layout.load(assets / "pcb-layout.template.json")
        refs = {"U1", "U2", "J1", "R1"} | {f"C{i}" for i in range(1, 8)}
        layout.constraints(rules, layout.load(assets / "pcb-rules.template.json"), refs)

    def test_edge_relative_anchors_and_notch_margin(self):
        self.board["edge_notches_mm"] = [[7, 0, 12, 6]]
        relative = {"U1": dict(edge="right", along=9, inset=4)}
        placed = self.plan(edge_anchors_mm=relative)
        self.assertEqual((placed["U1"]["x"], placed["U1"]["y"]), (16, 9))
        for part in placed.values():
            l, b, r, t = part["bounds"]
            self.assertGreaterEqual(max(l - 12, 7 - r, b - 6), 1 - layout.TOLERANCE)
        for options in (dict(fixed_mm={"C1": [9, 7.7]}), dict(fixed_mm={"U1": [6, 8]}, edge_anchors_mm=relative),
                        dict(edge_anchors_mm={"U1": dict(edge="bottom", along=9, inset=4)}),
                        dict(edge_anchors_mm={"U1": dict(edge="right", along=17, inset=2)})):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.plan(**options)


class RecessedTests(unittest.TestCase):
    def setUp(self):
        self.board = dict(width_mm=20, height_mm=20, edge_notches_mm=[[6, 0, 14, 4]])
        self.mount = dict(ref="J1", notch_index=0, max_overhang_mm=1)
        self.rules = dict(edge_mm=0.6, gap_mm=0.5, recessed=self.mount)
        self.points = [[4, 0], [6, 0], [6, 4], [14, 4], [14, 0], [16, 0]]
        self.part = dict(x=0, y=0, rotation=0, bounds=[-6, -4, 6, 3])

    def features(self, points):
        return [dict(ref="J1", primitive="slot", points_mm=points)]

    def test_join_four_edges_and_reverse_readback(self):
        points = self.points
        for _ in range(4):
            xs, ys = zip(*points[1:5])
            self.board["edge_notches_mm"] = [[min(xs), min(ys), max(xs), max(ys)]]
            for order in (points, points[::-1]):
                path = layout.joined_outline(self.board, self.rules, self.features(order))
                values = iter(path[:2] + path[3:])
                actual = [(round(x * 0.0254), round(y * 0.0254)) for x, y in zip(values, values)]
                self.assertEqual(set(actual[1:-1]), {(0, 0), (20, 0), (20, 20), (0, 20)})
                self.assertEqual({actual[0], actual[-1]}, {tuple(points[0]), tuple(points[-1])})
                reverse = [v for x, y in actual[::-1] for v in (x / 0.0254, y / 0.0254)]
                reverse.insert(2, "L")
                self.assertTrue(layout.pcb.same_outline(reverse, path))
                reverse[-1] += 0.01
                self.assertFalse(layout.pcb.same_outline(reverse, path))
            points = [[20 - y, x] for x, y in points]

    def test_overhang_is_limited_to_assigned_notch(self):
        local = [[x - 10, y - 3] for x, y in self.points]
        anchor, _ = layout.recessed_geometry(self.board, self.rules, self.features(local))
        self.assertEqual(anchor, (10, 3))
        parts = {"J1": self.part, "C1": dict(self.part, bounds=[-1, -1, 1, 1])}
        planned = layout.plan(parts, self.board, self.rules, {}, anchor)
        self.assertEqual(planned["J1"]["bounds"], [4, -1, 16, 6])
        for change in (dict(recessed=dict(self.mount, max_overhang_mm=0.9)),
                       dict(fixed_mm={"J1": [10, 3]}), dict(fixed_mm={"C1": [10, 3]}),
                       dict(keepouts_mm=[[9, 2, 10, 3]]), dict(recessed=dict(self.mount, notch_index=-1))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                layout.plan(parts, self.board, dict(self.rules, **change), {}, anchor)

    def test_reject_unmatched_geometry(self):
        outlines = self.features(self.points)
        for features in ([], outlines * 2, [dict(ref="J2", points_mm=self.points)],
                         self.features([[x, y + 1] for x, y in self.points]),
                         self.features([[x, y * 2] for x, y in self.points]),
                         self.features([[0, 0]] + self.points[1:])):
            with self.assertRaises(ValueError):
                layout.joined_outline(self.board, self.rules, features)
        self.board["edge_notches_mm"].append([3, 0, 5, 2])
        with self.assertRaisesRegex(ValueError, "neighboring"):
            layout.joined_outline(self.board, self.rules, outlines)

    def test_join_preserves_drc_gate_and_registration_evidence(self):
        outlines = self.features(self.points)
        path = layout.joined_outline(self.board, self.rules, outlines)
        report = dict(state="failed", failedItems=0, totalCount=1, violations=[dict(errorType="No Connection")])
        review = layout.layout_review((outlines, {}), report, path)
        receipt = dict(layout_rules=self.rules, actual_mm={"J1": {}}, layout_drc=report,
                       footprint_outlines=outlines, joined_path_mil=path, mechanical=review)
        verify_layout_review(receipt, self.board)
        with self.assertRaises(ValueError):
            verify_layout_review(dict(receipt, joined_path_mil=path[:-2]), self.board)
        report["violations"][0]["errorType"] = "Safe Spacing"
        self.assertFalse(layout.layout_review((outlines, {}), report, path)["ok"])
        with self.assertRaises(ValueError):
            verify_layout_review(receipt, self.board)


class MechanicalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "sample.epcb2"
        self.record("DOCHEAD", docType="FOOTPRINT", uuid="usb")
        self.record("PAD", "pad", num="3", layerId=1)
        self.row = dict(ref="J2", primitive="a")
        self.position = dict(x=5, y=8, rotation=90)

    def record(self, kind, key=None, **fields):
        header = json.dumps(dict(type=kind, id=key))
        with self.file.open("a", encoding="utf-8") as stream:
            stream.write(header + "||" + (json.dumps(fields) if fields else "") + "|\n")

    def features(self):
        return layout.footprint_features(self.file, [self.row], {"J2": self.position},
                                         {"J2": ("part", "usb", "usb")}, dict(width_mm=30, height_mm=20))

    def test_u_profile_is_diagnostic_only(self):
        points = [[4, 2], [6, 2], [6, 7], [14, 7], [14, 2], [16, 2]]
        board = dict(width_mm=30, height_mm=20)
        for order in (points, points[::-1]):
            self.assertEqual(layout.edge_profile(order, board),
                             dict(edge="bottom", offset_mm=2, width_mm=8, depth_mm=5))
        self.assertEqual(layout.edge_profile([[30-y, x] for x, y in points], board)["edge"], "right")
        self.assertIsNone(layout.edge_profile(points[:-1] + [[10, 2]], board))
        self.assertIsNone(layout.edge_profile(points[:-1] + [[16, 3]], board))

    def review(self, *violations):
        report = dict(state="failed" if violations else "passed", totalCount=len(violations),
                      violations=list(violations), failedItems=0)
        return layout.layout_review(self.features(), report)

    def test_rotated_outline_and_reversed_drc_objects(self):
        self.record("POLY", "slot", layerId=11, path=[0, 0, "L", 10, 20, 10, 0])
        self.record("DOCHEAD", docType="PCB", uuid="board")
        self.record("POLY", "outer", layerId=11, path=["R", 0, 100, 100, 100, 0, 0])
        review = self.review(dict(errorType="No Connection"),
                             dict(errorType="Safe Spacing", obj1="apad", obj2="aslot",
                                  minDistance=0.1, clearance=1.18))
        self.assertFalse(review["ok"])
        outline, = review["footprint_outlines"]
        self.assertFalse(outline["closed"])
        self.assertEqual(outline["points_mm"], [[5, 8], [4.492, 8.254], [5, 8.254]])
        issue, = review["issues"]
        self.assertEqual(issue, dict(index=1, type="Safe Spacing", pads=["J2.3"], outlines=["J2"],
                                     actual_mm=0.0254, required_mm=0.29972))

    def test_unhandled_outline_blocks_even_if_drc_passed(self):
        self.record("ARC", "arc", layerId=11)
        self.assertFalse(self.review()["ok"])
        self.record("ARC", "arc")
        self.record("DOCHEAD", docType="FOOTPRINT", uuid="unused")
        self.record("POLY", "other", layerId=11)
        self.assertTrue(self.review(dict(errorType="No Connection"))["ok"])
        self.assertFalse(self.review(dict(errorType="Unknown rule"))["ok"])

    def test_missing_or_ambiguous_footprint(self):
        self.file.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "missing embedded"):
            self.features()
        for _ in range(2):
            self.record("DOCHEAD", docType="FOOTPRINT", uuid="usb")
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.features()

    def test_registration_rechecks_raw_findings(self):
        nc = dict(errorType="No Connection")
        report = dict(state="failed", failedItems=0, totalCount=1, violations=[nc])
        receipt = dict(mechanical=self.review(nc), layout_drc=report, footprint_outlines=[])
        verify_layout_review(receipt)
        for invalid in (dict(report, failedItems=1), dict(report, totalCount=2),
                        dict(report, violations=[dict(errorType="Safe Spacing")])):
            with self.assertRaises(ValueError):
                verify_layout_review(dict(receipt, layout_drc=invalid))
        with self.assertRaises(ValueError):
            verify_layout_review(dict(receipt, footprint_outlines=[dict(ref="J1")]))
