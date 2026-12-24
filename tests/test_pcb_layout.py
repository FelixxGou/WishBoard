"""Deterministic PCB placement, footprint geometry and readback checks."""

import unittest

import test_design_state as fixtures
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
