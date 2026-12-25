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
        for count in (6, 8, 32):
            inner = count + 12
            self.board.update(copper_layers=count, inner_layers=[dict(role="unassigned")] * (count - 3)
                              + [dict(role="signal")])
            self.rules["routing_layer_ids"] = [1, inner]
            result = self.route()
            self.assertEqual({t[1] for t in result["tracks"]}, {1, inner})
            self.assertEqual(len(result["vias"]), 2)

    def test_signal_selection_and_through_holes(self):
        self.board.update(copper_layers=6, inner_layers=[dict(role="ground_reference", net="A"),
                          dict(role="signal"), dict(role="signal"), dict(role="unassigned")])
        self.rules.update(via_mm=dict(diameter=0.61, hole=0.31))
        for ids in ([1, 15], [1, 18], [1, 2, 2], [16], [True], [1, 19]):
            with self.assertRaises(ValueError):
                route.settings(dict(self.rules, routing_layer_ids=ids), self.board, {"A"})
        grid = route.Grid(self.board, self.rules, [("", 12, (90, 90, 110, 110))], {"A": 7})
        grid.obstacles("A")
        self.assertEqual(grid.layers, [1, 16, 17, 2])
        for layer in grid.layers:
            self.assertIn((25, 25), grid.blocked[layer])
        self.assertIn((25, 25), grid.no_via)

    def paired_board(self, layer=1):
        self.rows = [[ref, "1", net, x, y, 1, ["RECT", 24, 24], 0, None]
                     for ref, net, x, y in (("P1", "A", 48, 96), ("P2", "A", 408, 96),
                                            ("N1", "B", 48, 176), ("N2", "B", 408, 176))]
        self.rules["classes"][0]["nets"].append("B")
        self.rules["differential_pairs"] = [dict(nets=["A", "B"], gap_mm=0.2264,
                                                 layer_id=layer, max_skew_mm=0)]
        self.rules["via_mm"] = dict(diameter=0.61, hole=0.31)

    def test_pair_geometry_and_via_readback(self):
        self.paired_board(2)
        plan = self.route()
        self.assertEqual(len(plan["vias"]), 4)
        pair, = route.pair_report(plan, self.rules)
        self.assertEqual(pair["skew_mm"], 0)
        self.assertGreater(pair["coupled_mm"], 4)
        self.assertEqual(pair["gap_mm"], 0.2264)
        self.rows.reverse()
        self.assertEqual(self.route(), plan)
        with self.assertRaisesRegex(ValueError, "via"):
            route.pair_report(dict(plan, vias=plan["vias"][:-1]), self.rules)
        with self.assertRaises(ValueError):
            route.pair_report(dict(plan, tracks=plan["tracks"][:-1]), self.rules)

    def test_pair_skew_and_vertical_route(self):
        self.paired_board()
        self.board["height_mm"] = 12
        for row in self.rows:
            row[3], row[4] = row[4], row[3]
        result = self.route()
        self.assertEqual(route.pair_report(result, self.rules)[0]["skew_mm"], 0)
        self.assertFalse(result["vias"])
        self.rules["differential_pairs"][0]["gap_mm"] = 0.328
        with self.assertRaisesRegex(ValueError, "skew"):
            self.route()
        self.rules["differential_pairs"][0]["max_skew_mm"] = 0.09
        pair, = route.pair_report(self.route(), self.rules)
        self.assertAlmostEqual(pair["skew_mm"], 0.08417, places=4)

    def test_pair_rejects_crossed_pins_and_obstacles(self):
        self.paired_board()
        self.rows[1][4], self.rows[3][4] = self.rows[3][4], self.rows[1][4]
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()
        self.rows[1][4], self.rows[3][4] = self.rows[3][4], self.rows[1][4]
        self.rules["keepouts_mm"] = [[5, 1, 6, 6]]
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()
        self.rules.pop("keepouts_mm")
        self.rows.append(["NC", "1", "", 240, 136, 1, ["RECT", 40, 80], 0, None])
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()

    def test_paired_bends_and_continuous_minimum(self):
        self.paired_board(2)
        self.rules["keepouts_mm"] = [[5, 3.3, 6, 3.6]]
        pair = self.rules["differential_pairs"][0]
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()
        pair.update(max_detour_mm=1.5, min_coupled_mm=1.5)
        plan = self.route()
        metrics, = route.pair_report(plan, self.rules)
        self.assertEqual(metrics["coupled_sections"], 3)
        self.assertEqual(metrics["skew_mm"], 0)
        self.assertEqual(metrics["vias_per_net"], 2)
        self.assertGreaterEqual(metrics["longest_coupled_mm"], 1.5)
        self.assertEqual(self.route(), plan)
        pair["min_coupled_mm"] = metrics["coupled_mm"]
        with self.assertRaisesRegex(ValueError, "continuous"):
            route.pair_report(plan, self.rules)
        pair.update(max_detour_mm=0.1, min_coupled_mm=1)
        with self.assertRaisesRegex(ValueError, "configured limit"):
            route.pair_report(plan, self.rules)
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()

    def test_two_opposite_detours_with_tuning(self):
        self.paired_board(2)
        self.rows[1][3] = self.rows[3][3] = 648
        self.board["width_mm"] = 20
        pair = self.rules["differential_pairs"][0]
        pair.update(gap_mm=0.328, max_detour_mm=2, max_tuning_mm=0.11, min_coupled_mm=1)
        self.rules["keepouts_mm"] = [[6.7, 0, 7.1, 3.55], [11, 3.35, 11.5, 10]]
        plan = self.route()
        metrics, = route.pair_report(plan, self.rules)
        self.assertEqual((metrics["detour_count"], metrics["tuning_count"]), (2, 1))
        self.assertEqual(metrics["skew_mm"], 0)
        self.assertEqual(metrics["vias_per_net"], 2)
        self.assertEqual(self.route(), plan)
        for field in ("max_detour_mm", "max_tuning_mm"):
            old = pair.pop(field)
            with self.assertRaises(ValueError):
                route.pair_report(plan, self.rules)
            with self.assertRaises(ValueError):
                self.route()
            pair[field] = old

    def test_two_tuning_pulses(self):
        self.paired_board(2)
        self.rows[1][3] = self.rows[3][3] = 648
        self.rows[1][4] = 144
        self.board["width_mm"] = 20
        pair = self.rules["differential_pairs"][0]
        pair.update(max_tuning_mm=0.11, min_coupled_mm=1)
        metrics, = route.pair_report(self.route(), self.rules)
        self.assertEqual((metrics["detour_count"], metrics["tuning_count"]), (0, 2))
        self.assertEqual(metrics["skew_mm"], 0)

    def test_pair_tuning_on_short_lane(self):
        self.paired_board()
        pair = self.rules["differential_pairs"][0]
        pair.update(gap_mm=0.328, max_tuning_mm=0.11)
        metrics, = route.pair_report(self.route(), self.rules)
        self.assertEqual(metrics["skew_mm"], 0)
        self.assertEqual(metrics["coupled_sections"], 2)
        self.assertEqual(sorted(metrics["offsets_mm"]), [0, 0.1016])
        pair["max_tuning_mm"] = 0.1
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()

    def test_diagonal_gap_needs_perpendicular_clearance(self):
        lanes = [[((i, i+y), (i+1, i+1+y), 1) for i in range(10)] for y in (0, 4)]
        with self.assertRaisesRegex(ValueError, "clearance"):
            route.check_bend_spacing(lanes, 0, 4)

    def test_pair_rule_checks(self):
        self.paired_board()
        valid, = self.rules["differential_pairs"]
        for change in (dict(layer_id=15), dict(nets=["A", "A"]), dict(gap_mm=0.2),
                       dict(max_skew_mm=-1), dict(gap_mm=0.1)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.rules["differential_pairs"] = [dict(valid, **change)]
                self.route()
        self.rules["differential_pairs"] = [valid, valid]
        with self.assertRaises(ValueError):
            self.route()

    def test_pair_coupling_minimum_and_receipt(self):
        self.paired_board(2)
        plan = self.route()
        metrics = route.pair_report(plan, self.rules)
        report = dict(planned_mil=plan, rules=self.rules, stack_plan=pcb.stack_plan(self.board),
                      routing_layer_ids=[1, 2], via_count=4, pair_measurements=metrics)
        route.verify_layer_receipt(report, self.board)
        with self.assertRaisesRegex(ValueError, "receipt"):
            route.verify_layer_receipt(dict(report, pair_measurements=[]), self.board)
        self.rules["differential_pairs"][0]["min_coupled_mm"] = 10
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()
        with self.assertRaisesRegex(ValueError, "trunk"):
            route.pair_report(plan, self.rules)

    def test_pair_impedance_requires_matching_geometry(self):
        board = pcb.load(fixtures.SCRIPTS.parent / "assets/pcb-impedance.template.json")
        board["impedance"].pop(0)
        self.rules.update(grid_mm=0.0466, plane_inset_mm=0.6, via_mm=dict(diameter=0.61, hole=0.31),
                          classes=[dict(name="signals", width_mm=0.266, nets=["D_P", "D_N", "GND"])],
                          differential_pairs=[dict(nets=["D_P", "D_N"], gap_mm=0.2,
                                                   layer_id=2, max_skew_mm=0.1, min_coupled_mm=3)])
        widths = route.settings(self.rules, board, {"D_P", "D_N", "GND"})
        for changed in (dict(layer_id=1), dict(gap_mm=0.2466), dict(nets=["D_N", "D_P"])):
            rules = dict(self.rules, differential_pairs=[dict(self.rules["differential_pairs"][0], **changed)])
            with self.assertRaisesRegex(ValueError, "Controlled impedance"):
                route.pair_settings(rules, board, widths)
        self.rules.pop("plane_inset_mm")
        with self.assertRaisesRegex(ValueError, "Controlled impedance"):
            route.pair_settings(self.rules, board, widths)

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

    def test_native_scope_and_preflight(self):
        self.rules.update(engine="native", clearance_mm=self.board["track_gap_mm"])
        self.rules["classes"][0]["width_mm"] = self.board["track_mm"]["preferred"]
        plan = self.route()
        self.assertEqual(plan["tracks"], [])
        self.assertEqual(plan["native"], dict(RoutingNets=["A"], layers=[1], optimization=0,
                                              existingPrimitiveMode="keep"))
        self.assertEqual(route.canvas(True).count("pcb.startAutoRouting("), 1)
        self.assertIn("pcb.cancelAutoJob(", route.canvas(True))
        for change in (dict(keepouts_mm=[[2, 1, 3, 4]]), dict(clearance_mm=0.2), dict(engine="auto"),
                       dict(engine="hybrid", local_nets=["A"]), dict(local_nets=["B"])):
            with self.assertRaises(ValueError):
                route.settings(dict(self.rules, **change), self.board, {"A"})

    def test_native_receipt_and_readback(self):
        self.rules.update(engine="native", clearance_mm=self.board["track_gap_mm"])
        width = self.board["track_mm"]["preferred"]
        self.rules["classes"][0]["width_mm"] = width
        plan = self.route()
        job = dict(state="completed", jobId="job-1")
        line = ["A", 1, width/route.MIL, 48.12342, 50, 78, 50]
        state = dict(nativeJob=job, tracks=[line], vias=[])
        reopened = dict(state, tracks=[line[:3]+[78, 50, 48.1234, 50]])
        def evidence(written, final):
            return route.native_evidence(self.board, self.rules, plan, written, final)

        report = dict(planned_mil=plan, rules=self.rules, stack_plan=pcb.stack_plan(self.board),
                      routing_layer_ids=[1], track_count=1, via_count=0, native_evidence=evidence(state, reopened))
        route.verify_layer_receipt(report, self.board)
        for job_change in (dict(state="failed"), dict(state="canceled"), dict(partial=True)):
            with self.assertRaises(ValueError):
                evidence(dict(state, nativeJob=dict(job, **job_change)), reopened)
        for changed in (["A", 2]+line[2:], line[:2]+[8]+line[3:], line[:-1]+[51], ["NC"]+line[1:]):
            with self.assertRaises(ValueError):
                evidence(state, dict(state, tracks=[changed]))
        missing = dict(state, tracks=[])
        self.assertEqual(evidence(missing, missing)["missing_nets"], ["A"])
        report["native_evidence"]["reopened"]["tracks"][0][3] += 1
        with self.assertRaises(ValueError):
            route.verify_layer_receipt(report, self.board)

    def test_hybrid_preserves_local_pair(self):
        self.paired_board()
        self.rules.update(engine="hybrid", clearance_mm=self.board["track_gap_mm"], local_nets=["A", "B"])
        self.rules["classes"].append(dict(name="other", nets=["C"], width_mm=self.board["track_mm"]["preferred"]))
        self.rows.extend([[ref, "1", "C", x, 316, 1, ["RECT", 24, 24, 0], 0, None]
                          for ref, x in (("J6", 48), ("J7", 408))])
        plan = self.route()
        self.assertEqual(plan["native"]["RoutingNets"], ["C"])
        self.assertEqual({t[0] for t in plan["tracks"]}, {"A", "B"})
        with self.assertRaises(ValueError):
            route.native_geometry(self.board, self.rules, plan, dict(plan, tracks=plan["tracks"][1:]))
        self.rules["local_nets"] = ["A"]
        with self.assertRaisesRegex(ValueError, "differential"):
            self.route()

    def test_split_and_reversed_tracks(self):
        plan = dict(tracks=[["N", 1, 7, 0, 0, 16, 16]], vias=[["N", 16, 16, 12, 24]])
        read = dict(tracks=[["N", 1, 7, 0, 0, 8, 8], ["N", 1, 7, 16, 16, 8, 8]], vias=plan["vias"])
        route.verify_copper(read, plan, 4)
        for wrong in (dict(read, vias=[]), dict(read, tracks=read["tracks"][:1]),
                      dict(read, tracks=[["N", 2, 7, 0, 0, 16, 16]]),
                      dict(read, tracks=[["N", 1, 8, 0, 0, 16, 16]])):
            with self.assertRaises(ValueError):
                route.verify_copper(wrong, plan, 4)

    def plane_board(self):
        self.board.update(inner_planes=dict(ground_net="A", power_net="B"))
        self.rules.update(plane_inset_mm=0.6, via_mm=dict(diameter=0.61, hole=0.31))
        self.rules["classes"][0]["nets"].append("B")
        self.rows.extend([[ref, "1", "B", x, 80, 1, ["RECT", 24, 24, 0], 0, None]
                          for ref, x in (("J4", 48), ("J5", 408))])

    def test_fanout_limit_and_readback(self):
        self.paired_board()
        pair = self.rules["differential_pairs"][0]
        pair["max_fanout_mm"] = 1.2
        plan = self.route()
        report, = route.pair_report(plan, self.rules)
        self.assertAlmostEqual(report["longest_fanout_mm"], 8 * 0.1016 * 2**0.5)
        pair["max_fanout_mm"] = 1
        with self.assertRaisesRegex(ValueError, "corridor"):
            self.route()
        with self.assertRaisesRegex(ValueError, "fanout"):
            route.pair_report(plan, self.rules)

    def reference_case(self):
        self.plane_board()
        self.rules["classes"][0]["nets"].append("CLK")
        self.rules["reference_check"] = dict(nets=["CLK"], ground_net="A", margin_mm=0.05,
                                             max_return_via_mm=1)
        self.rows.extend([[ref, "1", "CLK", x, 316, 1, ["RECT", 24, 24, 0], 0, None]
                          for ref, x in (("J6", 48), ("J7", 408))])
        plan = self.route()
        planes = [dict(p, method="solid", islands=False, fills=1,
                       regions=[[True, 0, p["outline"]]]) for p in plan["planes"]]
        return plan, planes

    def test_reference_crossing_hole_and_edge_clearance(self):
        plan, planes = self.reference_case()
        def read():
            return route.reference_report(self.board, self.rules, plan, planes)
        self.assertTrue(read()["ok"])
        planes[0]["fills"] = 2
        planes[0]["regions"].append([False, 0, ["R", 201, 325, 1, 20, 0, 0]])
        self.assertEqual(read()["findings"][0]["reason"], "reference_gap")
        planes[0]["regions"][1][2][2] = 340
        self.assertFalse(read()["ok"])
        planes[0]["regions"][1][2][2] = 350
        self.assertTrue(read()["ok"])
        planes[0]["regions"].pop()
        with self.assertRaises(ValueError):
            read()

    def test_reference_polygon_holes_and_diagonals(self):
        outside = [0, 0, "L", 100, 0, 100, 100, 0, 100, 0, 0]
        hole = [45, 40, "L", 55, 50, 45, 60, 45, 40]
        region = route.fill_regions(dict(fills=1, regions=[[True, 0, [outside, hole]]]))
        self.assertFalse(route.covered(region, (10, 10), (90, 90), 1))
        self.assertFalse(route.covered(region, (46, 50), (50, 50), 0.2))
        self.assertTrue(route.covered(region, (10, 10), (90, 10), 1))
        region = route.fill_regions(dict(fills=1, regions=[[True, 0, [outside, ["CIRCLE", 50, 50, 5]]]]))
        self.assertFalse(route.covered(region, (10, 56), (90, 56), 1))
        self.assertTrue(route.covered(region, (10, 57), (90, 57), 1))
        with self.assertRaises(ValueError):
            route.polygon_ring([0, 0, "UNKNOWN", 5, 5, 5, 6])

    def test_reference_ten_mil_fill_with_arc_void(self):
        outer = [1.4, 1.4, "L", 1.4, 8.6, 10.6, 8.6, 10.6, 1.4, 1.4, 1.4]
        hole = [6, 3, "ARC", 180, 4, 3, "ARC", 180, 6, 3]
        plane = dict(outline=["R", 10, 90, 100, 80, 0, 0], fills=1, regions=[[True, 0, [outer, hole]]])
        region = route.fill_regions(plane)
        self.assertFalse(route.covered(region, (20, 30), (90, 30), 1))
        self.assertTrue(route.covered(region, (20, 70), (90, 70), 1))
        outer[3] = -1
        with self.assertRaisesRegex(ValueError, "units"):
            route.fill_regions(plane)

    def test_reference_transition_and_stack(self):
        plan, _ = self.reference_case()
        def read():
            return route.reference_report(self.board, self.rules, plan)
        plan["tracks"].append(["CLK", 2, 7, 100, 100, 200, 100])
        self.assertEqual(read()["findings"][0]["reason"], "no_adjacent_ground")
        plan["tracks"].pop()
        _, x, y, hole, diameter = plan["vias"][0]
        plan["vias"].append(["CLK", x+32, y, hole, diameter])
        self.assertTrue(read()["ok"])
        self.rules["reference_check"]["max_return_via_mm"] = 0.8
        self.assertEqual(read()["findings"][0]["reason"], "missing_nearby_ground_via")
        for change in (dict(ground_net="B"), dict(nets=["CLK", "CLK"]), dict(margin_mm=-1)):
            with self.assertRaises(ValueError):
                route.settings(dict(self.rules, reference_check=dict(self.rules["reference_check"], **change)),
                               self.board, {"A", "B", "CLK"})

    def test_reference_return_via_outside_plane(self):
        plan, _ = self.reference_case()
        plan["vias"].extend([["A", 22, 316, 10, 24], ["CLK", 48, 316, 10, 24]])
        report = route.reference_report(self.board, self.rules, plan)
        self.assertFalse(report["ok"])
        self.assertGreater(report["transitions"][0]["nearest_ground_mm"], 1)

    def test_reference_inner_signal_checks_both_ground_layers(self):
        plan, _ = self.reference_case()
        self.board.pop("inner_planes")
        ground = dict(role="ground_reference", net="A")
        self.board.update(copper_layers=6, inner_layers=[ground, dict(role="signal"), ground,
                                                        dict(role="power_plane", net="B")])
        plan["planes"] = route.plane_plan(self.board, self.rules)
        for row in plan["tracks"]:
            if row[0] == "CLK":
                row[1] = 16
        planes = [dict(p, fills=1, regions=[[True, 0, p["outline"]]]) for p in plan["planes"]]
        planes[1]["regions"][0][2] = [planes[1]["outline"], ["CIRCLE", 200, 316, 10]]
        result = route.reference_report(self.board, self.rules, plan, planes)
        self.assertEqual([c["reference_id"] for c in result["checked"]], [15, 17])
        self.assertEqual({c["reference_id"] for c in result["findings"]}, {17})

    def test_reference_registration_recomputes_fills(self):
        plan, planes = self.reference_case()
        final = route.reference_report(self.board, self.rules, plan, planes)
        report = dict(planned_mil=plan, rules=self.rules, stack_plan=pcb.stack_plan(self.board),
                      routing_layer_ids=[1, 2], via_count=len(plan["vias"]), planes=planes,
                      reference_preview=route.reference_report(self.board, self.rules, plan),
                      reference_written=final, reference_reopened=final)
        route.verify_layer_receipt(report, self.board)
        planes[0]["regions"][0][2] = [planes[0]["outline"], ["CIRCLE", 200, 316, 10]]
        with self.assertRaisesRegex(ValueError, "Reference"):
            route.verify_layer_receipt(report, self.board)

    def test_plane_vias_and_readback(self):
        self.plane_board()
        planned = self.route()
        self.assertEqual([v[0] for v in planned["vias"]], ["A", "B"])
        self.assertEqual([(p["net"], p["layer"]) for p in planned["planes"]], [("A", 15), ("B", 16)])
        planes = [dict(p, method="solid", islands=False, fills=1) for p in planned["planes"]]
        route.verify_copper(dict(planned, planes=planes[::-1]), planned, 4)
        for change in (dict(net="B"), dict(layer=16), dict(outline=[]), dict(fills=0),
                       dict(method="grid"), dict(islands=True)):
            with self.assertRaises(ValueError):
                route.verify_copper(dict(planned, planes=[dict(planes[0], **change), planes[1]]), planned, 4)
        self.rules.pop("plane_inset_mm")
        self.assertNotIn("planes", self.route())
        self.assertEqual(self.route()["vias"], [])

    def test_plane_constraints(self):
        self.plane_board()
        for change in (dict(via_mm=None), dict(plane_inset_mm=0.1), dict(plane_inset_mm=6),
                       dict(keepouts_mm=[[3, 2, 4, 6]])):
            with self.assertRaises(ValueError):
                route.settings(dict(self.rules, **change), self.board, {"A", "B"})
        for change in (dict(copper_layers=2), dict(edge_notches_mm=[[3, 0, 4, 2]])):
            with self.assertRaises(ValueError):
                route.settings(self.rules, dict(self.board, **change), {"A", "B"})
        self.rules["plane_inset_mm"] = 3
        with self.assertRaisesRegex(ValueError, "no safe through via"):
            self.route()

    def test_plane_receipt_requires_registered_nets_and_vias(self):
        self.plane_board()
        plan = self.route()
        report = dict(planned_mil=plan, rules=self.rules, stack_plan=pcb.stack_plan(self.board),
                      routing_layer_ids=[1, 2],
                      via_count=len(plan["vias"]),
                      planes=[dict(p, method="solid", islands=False, fills=1) for p in plan["planes"]])
        route.verify_layer_receipt(report, self.board)
        for change in (dict(planes=[]), dict(stack_plan=[]), dict(via_count=1),
                       dict(routing_layer_ids=[1, 15]),
                       dict(planned_mil=dict(plan, vias=plan["vias"][:1] * 2))):
            with self.assertRaises(ValueError):
                route.verify_layer_receipt(dict(report, **change), self.board)
        plan["tracks"][0][1] = 15
        with self.assertRaisesRegex(ValueError, "signal layers"):
            route.verify_layer_receipt(report, self.board)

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

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in four-layer PCB routing")
    def test_desktop_planes(self):
        self.desktop_board([], planes=True)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in six-layer PCB routing")
    def test_desktop_multilayer(self):
        self.desktop_board([], multilayer=6)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in eight-layer PCB routing")
    def test_desktop_eight_layers(self):
        self.desktop_board([], multilayer=8)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in differential pair")
    def test_desktop_differential(self):
        self.desktop_board([], paired=True)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in differential detour")
    def test_desktop_pair_detour(self):
        self.desktop_board([], paired=True, detour=True)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in differential tuning")
    def test_desktop_pair_tuning(self):
        self.desktop_board([], paired=True, tuning=True)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in joint detour and tuning")
    def test_desktop_pair_combined(self):
        self.desktop_board([], paired=True, detour=True, tuning=True)

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in EDA native routing")
    def test_desktop_native(self):
        self.desktop_board([], engine="native")

    @unittest.skipUnless(os.environ.get("WISHBOARD_TEST_EDA") == "1", "Opt-in EDA hybrid routing")
    def test_desktop_hybrid(self):
        self.desktop_board([], engine="hybrid")

    def desktop_board(self, cuts, planes=False, multilayer=None, paired=False, detour=False, tuning=False,
                      engine="local"):
        case = fixtures.RevisionTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.desktop_layout()

        def pin(ref, n):
            return dict(ref="C" + str(ref), pin=str(n))

        spec = dict(components=["C17", "C18", "C19", "C20"], nc=[], nets={
            "N0": [pin(17, 2), pin(18, 1)], "N1": [pin(19, 2), pin(20, 2)],
            "LINK": [pin(17, 1), pin(19, 1)], "RETURN": [pin(18, 2), pin(20, 1)]})
        if multilayer:
            spec["nets"]["LINK"][1], spec["nets"]["RETURN"][1] = pin(20, 1), pin(19, 1)
        r = invoke(case, wire, "--connections", case.write("nets.json", spec), "--timeout", "150")
        case.cli("record", "schematic", r["path"])
        invoke(case, erc)
        folder = (case.root / r["path"]).parent
        case.generate("--grade", "schematic", "--coverage", case.root / "coverage.json",
                      "--catalog", case.root / "catalog.json", "--connections", folder / "connections.json",
                      "--netlist", folder / "verified.enet")
        case.cli("complete", "TASK-4", case.write("review.json", {"simulated": True}))
        board = dict(self.board, width_mm=30, height_mm=20, copper_layers=2)
        if engine != "local":
            board.update(copper_layers=4, inner_planes=dict(ground_net="N0", power_net="N1"))
            self.rules.update(engine=engine, clearance_mm=board["track_gap_mm"])
            self.rules["classes"][0]["width_mm"] = board["track_mm"]["preferred"]
            if engine == "hybrid":
                self.rules["local_nets"] = ["N0", "N1"]
        if planes:
            self.rules["reference_check"] = dict(nets=["LINK", "RETURN"], ground_net="N0",
                                                 margin_mm=0.05, max_return_via_mm=1)
            board.update(copper_layers=4, inner_planes=dict(ground_net="N0", power_net="N1"))
        if multilayer:
            reserved = [dict(role="unassigned")] if multilayer == 8 else []
            board.update(copper_layers=multilayer, inner_layers=[
                dict(role="ground_reference", net="N0"), *reserved, dict(role="signal"),
                dict(role="signal"), *reserved, dict(role="power_plane", net="N1")])
            inner = [18] if multilayer == 8 else [16, 17]
            self.rules["routing_layer_ids"] = [1, *inner]
        if planes or multilayer:
            self.rules.update(plane_inset_mm=0.6, via_mm=dict(diameter=0.61, hole=0.31))
        if cuts:
            board["edge_notches_mm"] = cuts
        case.cli("complete", "TASK-5", case.write("pcb-rules.json", board))
        init = invoke(case, pcb)
        fixed = dict(C17=[6, 6], C18=[24, 6], C19=[6, 14], C20=[24, 14])
        constraints = dict(edge_mm=1, gap_mm=1, fixed_mm=fixed)
        if paired:
            constraints["rotation_deg"] = {"C20": 180}
            self.rules.update(via_mm=dict(diameter=0.61, hole=0.31), differential_pairs=[
                dict(nets=["N0", "N1"], gap_mm=0.328, max_skew_mm=0, layer_id=2, min_coupled_mm=6)])
            if detour:
                self.rules["differential_pairs"][0].update(max_detour_mm=2, min_coupled_mm=3)
                self.rules["keepouts_mm"] = [[14.5, 9.75, 15.5, 10.25]]
            if tuning:
                self.rules["differential_pairs"][0].update(gap_mm=0.2264, max_tuning_mm=0.15, min_coupled_mm=5)
            if detour and tuning:
                self.rules["differential_pairs"][0]["min_coupled_mm"] = 0.7
                self.rules["keepouts_mm"] = [[13.45, 0, 13.75, 10.05], [16.6, 9.95, 16.9, 20]]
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
        if engine != "local":
            self.assertNotIn("native_evidence", planned)
            scope = set(spec["nets"]) - set(self.rules.get("local_nets", []))
            self.assertEqual(set(planned["planned_mil"]["native"]["RoutingNets"]), scope)
            evidence = report["native_evidence"]
            self.assertEqual(evidence["job"]["state"], "completed")
            self.assertEqual({t[0] for t in evidence["reopened"]["tracks"]}, scope)
        if paired:
            self.assertEqual(report["pair_measurements"], planned["pair_measurements"])
            pair, = report["pair_measurements"]
            self.assertEqual(pair["skew_mm"], 0)
            self.assertEqual(pair["vias_per_net"], 2)
            if detour and tuning:
                self.assertEqual((pair["detour_count"], pair["tuning_count"]), (2, 1))
                self.assertGreaterEqual(pair["longest_coupled_mm"], 0.7)
            elif detour:
                self.assertGreaterEqual(pair["longest_coupled_mm"], 3)
                self.assertEqual(pair["coupled_sections"], 3)
            elif tuning:
                self.assertGreaterEqual(pair["longest_coupled_mm"], 5)
                self.assertEqual(sorted(pair["offsets_mm"]), [0, 0.1016])
            else:
                self.assertGreaterEqual(pair["coupled_mm"], 6)
        if multilayer:
            used = {t[1] for t in report["planned_mil"]["tracks"]}
            self.assertTrue(used <= {1, *inner} and used.intersection(inner))
        if planes:
            self.assertEqual(planned["reference_preview"]["source"], "outline")
            self.assertEqual(report["reference_reopened"]["source"], "pour_fills")
            self.assertTrue(report["reference_reopened"]["ok"])
            self.assertEqual(report["reference_written"], report["reference_reopened"])
        if planes or multilayer:
            self.assertEqual(sorted((p["layer"], p["net"]) for p in report["planes"]),
                             [(15, "N0"), (multilayer + 12 if multilayer else 16, "N1")])
            self.assertTrue(all(p["fills"] for p in report["planes"]))
            self.assertGreaterEqual(report["via_count"], 2)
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
