"""Local copper planning tests, including blocked routes and a disposable desktop board."""

from contextlib import redirect_stderr
from io import StringIO
import os
import unittest

import test_design_state as fixtures
from test_complex_schematic import invoke
import erc
import pcb
import pcb_layout
import pcb_route as route
import wire


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.board = pcb.load(fixtures.SCRIPTS.parent / "assets/pcb-rules.template.json")
        self.board.update(width_mm=12, height_mm=10)
        self.rules = dict(grid_mm=0.1016, clearance_mm=0.17, edge_mm=0.4, via_mm=None,
                          classes=[dict(name="signal", nets=["A"], width_mm=0.18)])
        self.rows = [[ref, "1", net, x, y, 1, ["RECT", 24, 24, 0], 0, None]
                     for ref, net, x, y in (("J1", "A", 48, 200), ("J2", "A", 408, 200),
                                            ("J3", "", 232, 200))]

    def route(self):
        pins = {(ref, pin): net or None for ref, pin, net, *_ in self.rows}
        return route.plan(self.board, self.rules, (set(), set(pins.values()) - {None}, pins), self.rows)

    def test_detours_around_nc_and_keepout(self):
        self.rules["keepouts_mm"] = [[3, 2, 4, 6]]
        result = self.route()
        self.rows.reverse()
        self.assertEqual(result, self.route())
        self.assertEqual(result["vias"], [])
        self.assertGreater(len(result["tracks"]), 1)
        for net, layer, _, p, q in route.edges(result["tracks"], 4):
            self.assertEqual((net, layer), ("A", 1))
            for x, y in (p, q):
                self.assertFalse(3 <= x * 0.1016 <= 4 and 2 <= y * 0.1016 <= 6)
                self.assertGreater(max(abs(x * 4 - 232), abs(y * 4 - 200)), 21)

    def test_notch_excludes_both_layers_and_via_annulus(self):
        self.board["edge_notches_mm"] = [[5, 4, 6, 10]]
        self.rules["via_mm"] = dict(diameter=0.61, hole=0.31)
        grid = route.Grid(self.board, self.rules, [], {"A": 7})
        grid.obstacles("A")
        for layer in (1, 2):
            self.assertIn((46, 50), grid.blocked[layer])
            self.assertIn((55, 50), grid.blocked[layer])
            self.assertNotIn((43, 50), grid.blocked[layer])
        self.assertIn((43, 50), grid.no_via)
        self.assertNotIn((41, 50), grid.no_via)

    def test_crossing_needs_vias(self):
        self.rows[2:] = [[ref, "1", "B", 224, y, 1, ["RECT", 24, 24], 0, None]
                         for ref, y in (("U1", 20), ("U2", 368))]
        self.rows[0][3], self.rows[1][3] = 20, 452
        self.rules["classes"][0]["nets"].append("B")
        with self.assertRaisesRegex(ValueError, "no path"):
            self.route()
        self.rules["via_mm"] = {"diameter": 0.61, "hole": 0.31}
        result = self.route()
        self.assertEqual(len(result["vias"]), 2)
        self.assertTrue(any(t[1] == 2 for t in result["tracks"]))

    def test_branch_and_impossible_board(self):
        self.rows[2][2] = "A"
        self.rows[2][4] = 300
        self.assertGreaterEqual(len(self.route()["tracks"]), 2)
        self.rules["keepouts_mm"] = [[5, 0, 6, 10]]
        with self.assertRaises(ValueError):
            self.route()

    def test_invalid_rules_and_geometry(self):
        for changes in ({"grid_mm": 0}, {"edge_mm": False}, {"clearance_mm": 0.01},
                        {"classes": []}, {"via_mm": dict(hole=0.4, diameter=0.3)},
                        {"classes": [self.rules["classes"][0]] * 2}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                route.settings(dict(self.rules, **changes), self.board, {"A"})
        self.rows[0][7] = 45
        with self.assertRaisesRegex(ValueError, "Unsupported pad"):
            self.route()

    def test_pad_rotation_and_connectivity(self):
        row = ["U1", "1", "P", 80, 100, 1, ["OVAL", 10, 50], -90, None]
        pins = {("U1", "1"): "P"}
        self.assertEqual(route.pad_boxes([row], pins), [("P", 1, (55, 95, 105, 105))])
        for rows in ([], [row, row], [["U1", "1", "", *row[3:]]]):
            with self.assertRaises(ValueError):
                route.pad_boxes(rows, pins)

    def test_desktop_writes_only_explicit_paths(self):
        self.assertIn("pcb_PrimitiveLine.create", route.CANVAS)
        self.assertIn("pcb_PrimitiveVia.create", route.CANVAS)
        self.assertNotRegex(route.CANVAS, r"(?i)autoRout|autoJob")

    def test_split_and_reversed_tracks(self):
        plan = dict(tracks=[["N", 1, 7, 0, 0, 16, 16]], vias=[["N", 16, 16, 12, 24]])
        read = dict(tracks=[["N", 1, 7, 0, 0, 8, 8], ["N", 1, 7, 16, 16, 8, 8]], vias=plan["vias"])
        route.verify_copper(read, plan, 4)
        for wrong in (dict(read, vias=[]), dict(read, tracks=read["tracks"][:1]),
                      dict(read, tracks=[["N", 2, 7, 0, 0, 16, 16]]),
                      dict(read, tracks=[["N", 1, 8, 0, 0, 16, 16]])):
            with self.assertRaises(ValueError):
                route.verify_copper(wrong, plan, 4)

    def test_drc_or_ratlines_block(self):
        report = dict(state="passed", totalCount=0, failedItems=0, violations=[])
        rats = dict(items=[], total=0, hasMore=False)
        self.assertTrue(route.checks(dict(report=report, rats=rats)))
        self.assertFalse(route.checks(dict(report=report, rats=dict(rats, items=[{}], total=1))))
        self.assertFalse(route.checks(dict(report=dict(report, state="failed", totalCount=1,
                                                        violations=[{}]), rats=rats)))
        with self.assertRaises(ValueError):
            route.checks(dict(report=dict(report, failedItems=1), rats=rats))
        with self.assertRaises(ValueError):
            route.checks(dict(report=report, rats=dict(rats, hasMore=True)))

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in local PCB routing")
    def test_desktop_local_routing(self):
        self.desktop_board([])

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in notched PCB routing")
    def test_desktop_notched_board(self):
        self.desktop_board([[13, 12, 17, 20]])

    def desktop_board(self, cuts):
        case = fixtures.RevisionTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.desktop_layout()

        def pin(ref, n):
            return dict(ref="C" + str(ref), pin=str(n))

        spec = dict(components=["C17", "C18", "C19", "C20"], nc=[], nets={
            "N0": [pin(17, 2), pin(18, 1)], "N1": [pin(19, 2), pin(20, 2)],
            "LINK": [pin(17, 1), pin(19, 1)], "RETURN": [pin(18, 2), pin(20, 1)]})
        r = invoke(case, wire, "--connections", case.write("nets.json", spec), "--timeout", "150")
        case.cli("record", "schematic", r["path"])
        invoke(case, erc)
        folder = (case.root / r["path"]).parent
        case.generate("--grade", "schematic", "--coverage", case.root / "coverage.json",
                      "--catalog", case.root / "catalog.json", "--connections", folder / "connections.json",
                      "--netlist", folder / "verified.enet")
        case.cli("complete", "TASK-4", case.write("review.json", {"simulated": True}))
        board = dict(self.board, width_mm=30, height_mm=20, copper_layers=2)
        if cuts:
            board["edge_notches_mm"] = cuts
        case.cli("complete", "TASK-5", case.write("pcb-rules.json", board))
        init = invoke(case, pcb)
        fixed = dict(C17=[6, 6], C18=[24, 6], C19=[6, 14], C20=[24, 14])
        constraints = dict(edge_mm=1, gap_mm=1, fixed_mm=fixed)
        if cuts:
            self.assertEqual(init["outline_mil"][2], "L")
            fixed.pop("C20")
            constraints["edge_anchors_mm"] = {"C20": dict(edge="right", along=14, inset=6)}
        layout = invoke(case, pcb_layout, "--rules", case.write("layout.json", constraints))
        self.assertAlmostEqual(layout["actual_mm"]["C20"]["x"], 24, places=5)
        self.assertTrue(layout["mechanical"]["ok"])
        self.assertEqual(layout["mechanical"]["unconnected_count"], 8)
        original = case.root / layout["path"]
        saved = original.read_bytes()
        original.write_bytes(b"changed")
        case.cli("complete", "TASK-6", layout["receipt"], code=2)
        original.write_bytes(saved)
        case.cli("complete", "TASK-6", layout["receipt"])
        self.rules["classes"][0]["nets"] = list(spec["nets"])
        flags = ["--rules", str(case.write("routing.json", self.rules))]
        planned = invoke(case, route, *flags, "--plan-only")
        self.assertFalse(list(case.root.glob("pcb-routed-r*")))
        report = invoke(case, route, *flags)
        self.assertEqual(planned["planned_mil"], report["planned_mil"])
        self.assertEqual(report["initial_ratlines"], 4)
        self.assertEqual(report["ratlines"]["total"], 0)
        self.assertEqual(report["drc"]["state"], "passed")
        if cuts:
            for net, _, _, p, q in route.edges(report["planned_mil"]["tracks"], 4):
                for x, y in (p, q):
                    self.assertFalse(12.6 <= x * 0.1016 <= 17.4 and y * 0.1016 >= 11.6, net)
        with redirect_stderr(StringIO()):
            self.assertEqual(route.main(["--project", str(case.root), *flags]), 2)
        case.cli("complete", "TASK-7", report["path"], code=2)
        case.cli("complete", "TASK-7", report["receipt"])
        self.assertNotIn("TASK-8", case.cli("status")["completed"])
        (case.root / report["path"]).write_text("changed", encoding="utf-8")
        self.assertIn("modified artifact", case.cli("status", code=2)["error"])
