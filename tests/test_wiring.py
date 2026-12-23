"""Offline routing checks. All coordinates are synthetic schematic units."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/eda-hardware-design/scripts"))
import probe
import wire


class WireTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            {"ref": ref, "lcsc": "C1", "x": x, "y": 400.5, "rotation": 0, "mirror": False,
             "pins": [{"number": "1", "x": x-15, "y": 400.5, "rotation": 180},
                      {"number": "2", "x": x+15, "y": 400.5, "rotation": 0}]}
            for ref, x in [("C1", 200.5), ("C2", 500.5)]]
        self.groups = [dict(page="a", items=self.items)]
        self.shapes = {"C1": json.dumps({"box": dict(minX=-15, maxX=15, minY=-8, maxY=8),
                                        "pins": [["1", -15, 0, "left"], ["2", 15, 0, "right"]]})}
        self.pinout = {"assignments": [dict(ref="C1", pad="2", net="SIG")], "devices": []}
        self.spec = {"components": ["C1", "C2"], "nets": {
            "SIG": [dict(ref="C1", pin="2"), dict(ref="C2", pin="1")]},
            "nc": [dict(ref="C1", pin="1"), dict(ref="C2", pin="2")]}

    def plan(self):
        return wire.plan(self.groups, self.shapes, self.spec, self.pinout)

    def test_exact_fractional_endpoints_and_split_readback(self):
        planned = wire.segments(self.plan())
        self.assertEqual(planned["a", "SIG", 0, 400.5], [[215.5, 485.5]])
        split = [dict(page="a", net="SIG", line=[485.5, 400.5, 300, 400.5, 215.5, 400.5, 300, 400.5])]
        self.assertEqual(wire.segments(None, split), planned)
        split[0]["line"][0] = 485
        self.assertNotEqual(wire.segments(None, split), planned)
        split[0]["line"][1] = 401
        with self.assertRaises(probe.ProbeError):
            wire.segments(None, split)

    def test_explicit_nc_and_pinout_conflicts(self):
        self.spec["nc"].pop()
        with self.assertRaisesRegex(ValueError, "explicit NC"):
            self.plan()
        self.spec["nets"]["SIG"].append(dict(ref="C2", pin="2"))
        self.pinout["assignments"][0]["net"] = "OTHER"
        with self.assertRaisesRegex(ValueError, "registered pinout"):
            self.plan()
        self.pinout["devices"] = [dict(ref="C2", pads=[dict(pad="2", reserved=True)])]
        with self.assertRaisesRegex(ValueError, "reserved"):
            self.plan()

    def test_nc_markers_survive_reopen_exactly(self):
        group, = self.plan()
        self.assertEqual(group["nc"], [
            dict(ref="C1", pin="1", x=185.5, y=400.5), dict(ref="C2", pin="2", x=515.5, y=400.5)])
        a, b = [dict(m, page="a", pin_id=m["ref"] + "-pin") for m in group["nc"]]
        written = dict(markers=[a, b])
        wire.verify_markers([group], written, dict(markers=[b, a]))
        for bad in ([b], [a, a, b], [a, dict(b, pin_id=a["pin_id"])], [dict(a, pin_id="changed"), b], [a, dict(b, page="b")],
                    [a, dict(b, x=515)], [dict(a, pin="2"), b], [dict(a, pin_id=""), b]):
            with self.subTest(markers=bad), self.assertRaises(probe.ProbeError):
                wire.verify_markers([group], written, dict(markers=bad))

    def test_stacked_pin_number_is_ambiguous(self):
        self.items[0]["pins"].append(dict(self.items[0]["pins"][0]))
        with self.assertRaisesRegex(ValueError, "Duplicate pin numbers"):
            self.plan()

    def test_page_with_only_nc(self):
        self.groups = [dict(page=r["ref"], items=[r]) for r in self.items]
        self.spec["nets"]["SIG"] = [dict(ref="C1", pin=n) for n in ("1", "2")]
        self.spec["nc"] = [dict(ref="C2", pin=n) for n in ("1", "2")]
        first, second = self.plan()
        self.assertFalse(first["nc"])
        self.assertFalse(second["routes"])
        self.assertEqual(len(second["nc"]), 2)

    def test_nc_clearance_before_routing(self):
        third = dict(ref="C3", lcsc="C3", x=350, y=400.5, rotation=0, mirror=False,
                     pins=[dict(number="1", x=350, y=400.5, rotation=0)])
        self.shapes["C3"] = json.dumps({"box": dict(minX=-3, maxX=3, minY=12, maxY=17),
                                        "pins": [["1", 0, 0, "bottom"]]})
        self.items.append(third)
        self.spec["components"].append("C3")
        self.spec["nc"].append(dict(ref="C3", pin="1"))
        group, = self.plan()
        for line in group["routes"][0]["lines"]:
            for i in range(0, len(line)-2, 2):
                self.assertFalse(wire.intersects((347, 397.5, 353, 403.5),
                                                 wire.bounds(line[i:i+2], line[i+2:i+4])))
        third["x"] = third["pins"][0]["x"] = 222
        with self.assertRaisesRegex(ValueError, "crosses NC"):
            self.plan()
        third["x"] = third["pins"][0]["x"] = 185
        with self.assertRaisesRegex(ValueError, "Overlapping NC"):
            self.plan()

    def test_cross_page_stubs(self):
        self.groups = [dict(page=ref["ref"], items=[ref]) for ref in self.items]
        a, b = self.plan()
        self.assertEqual(a["routes"], [dict(net="SIG", lines=[[215.5, 400.5, 225.5, 400.5]])])
        self.assertEqual(b["routes"], [dict(net="SIG", lines=[[485.5, 400.5, 475.5, 400.5]])])

    def test_single_endpoint_rejected(self):
        self.spec["nc"].append(self.spec["nets"]["SIG"].pop())
        with self.assertRaisesRegex(ValueError, "two endpoints"):
            self.plan()

    def test_changed_geometry_rejected(self):
        self.items[0]["pins"][1]["x"] += 1
        with self.assertRaisesRegex(ValueError, "differs from placement"):
            self.plan()

    def test_detour_and_branch(self):
        obstacle = (300, 350, 350, 450)
        pins = [((200, 400), (210, 400)), ((500, 400), (490, 400)), ((400, 600), (400, 590))]
        routes = wire.route_page([obstacle], {"BUS": pins})
        self.assertEqual(len(routes[0]["lines"]), 2)
        for line in routes[0]["lines"]:
            for i in range(0, len(line)-2, 2):
                a, b = line[i:i+2], line[i+2:i+4]
                self.assertTrue(a[0] == b[0] or a[1] == b[1])
                self.assertFalse(wire.intersects(obstacle, wire.bounds(a, b)))
        self.assertEqual(routes, wire.route_page([obstacle], {"BUS": pins[::-1]}))

    def test_named_branches_are_explicit_and_each_has_a_label(self):
        with self.assertRaisesRegex(ValueError, "Unknown label networks"):
            wire.plan(self.groups, self.shapes, self.spec, self.pinout, ["typo"])
        g, = wire.plan(self.groups, self.shapes, self.spec, self.pinout, ["SIG"])
        self.assertEqual([r["net"] for r in g["routes"]], ["SIG", "SIG"])
        self.assertEqual([r["route"] for r in g["labels"]], [0, 1])
        self.assertEqual(len({r["x"] for r in g["labels"]}), 2)
        self.assertEqual(wire.segments([g])["a", "SIG", 0, 400.5],
                         [[215.5, 225.5], [475.5, 485.5]])
        self.assertEqual(len(self.plan()[0]["routes"]), 1)

    def test_shield_pins_share_trunk_only_on_same_side_and_component(self):
        entries = [((200, y), (190, y), "J1") for y in (430, 435, 440, 470)]
        entries += [((200, 475), (190, 475), "J2"), ((230, 440), (240, 440), "J1")]
        chunks = wire.route_groups({"GND": entries}, {"GND"})
        self.assertEqual(sorted(map(len, chunks.values())), [1, 1, 1, 3])
        self.assertEqual(chunks, wire.route_groups({"GND": entries[::-1]}, {"GND"}))

    def test_dense_stub_extends_without_moving_source(self):
        group = {"routes": [dict(net=f"DATA{i}", lines=[[300, y, 310, y]], stub=True)
                            for i, y in enumerate([400, 410, 420])]}
        labels = wire.plan_labels(group, {"J1": (260, 370, 302, 440)}, [])
        self.assertTrue(any(r["lines"][0][-2:] != [310, 400+i*10]
                            for i, r in enumerate(group["routes"])))
        for i, label in enumerate(labels):
            line, = group["routes"][label["route"]]["lines"]
            self.assertEqual(line[:2], [300, 400+i*10])
            self.assertTrue(any(wire.intersects(wire.bounds(line[n:n+2], line[n+2:n+4]),
                                                (label["x"], label["y"], label["x"], label["y"]))
                                for n in range(0, len(line)-2, 2)))
            for other in labels[:i]:
                self.assertFalse(wire.intersects(label["bounds"], other["bounds"]))

    def test_multi_pin_text_prefers_clear_space_above_and_below(self):
        g = dict(items=[dict(ref="U1", pins=[{}]*48)], routes=[],
                 attributes=[dict(kind="part", owner="U1", key=k, value=v, text=v)
                             for k, v in (("Designator", "U1"), ("Name", "STM32F103C8T6"))])
        ref, name = wire.plan_labels(g, {"U1": (490, 365, 670, 615)}, [])
        self.assertGreater(ref["bounds"][1], 615)
        self.assertLess(name["bounds"][3], 365)

    def test_dense_page_reorders_before_writing(self):
        vertical = [((500, 220), (500, 230)), ((500, 760), (500, 750))]
        across = [((420, 490), (430, 490)), ((580, 490), (570, 490))]
        paths = wire.route_page([], {"A": vertical, "B": across})
        self.assertEqual([row["net"] for row in paths], ["B", "A"])
        self.assertEqual(paths, wire.route_page([], {"B": across, "A": vertical}))
        for line in paths[1]["lines"]:
            for i in range(0, len(line)-2, 2):
                self.assertFalse(wire.intersects((420, 490, 580, 490), wire.bounds(line[i:i+2], line[i+2:i+4])))

    def test_label_placement_keeps_user_space_and_attribute_values(self):
        g = self.groups[0]
        g["attributes"] = [dict(kind="part", owner="C1", key="Name", value="={Value}", text="音频滤波"),
                           dict(kind="part", owner="C1", key="Designator", value="C1", text="C1")]
        g["regions"] = {"C1": (140, 300, 300, 500)}
        g["keepouts"] = [(150, 412, 245, 470), (300, 390, 345, 430)]
        group, = self.plan()
        labels = group["labels"]
        self.assertEqual(len(labels), 3)
        self.assertEqual(labels[-1]["value"], "={Value}")
        self.assertEqual(labels[-1]["text"], "音频滤波")
        self.assertLess(labels[1]["y"], 400)
        for i, row in enumerate(labels):
            self.assertFalse(any(wire.intersects(b, row["bounds"]) for b in g["keepouts"]))
            self.assertFalse(any(wire.intersects(other["bounds"], row["bounds"]) for other in labels[:i]))
            if row["kind"] == "part":
                wire.layout.rectangle(row["bounds"], g["regions"]["C1"])
        line, = group["routes"][0]["lines"]
        self.assertGreater(len(line), 4)
        for i in range(0, len(line)-2, 2):
            edge = wire.bounds(line[i:i+2], line[i+2:i+4])
            self.assertFalse(any(wire.intersects(edge, b) for b in g["keepouts"]))
        g["attributes"].reverse()
        self.assertEqual(self.plan()[0]["labels"], labels)

    def test_crowded_labels_and_duplicate_attributes_stop_planning(self):
        g = self.groups[0]
        attr = dict(kind="part", owner="C1", key="Designator", value="C1", text="C1")
        g["attributes"] = [attr, attr]
        with self.assertRaisesRegex(ValueError, "duplicate visible"):
            self.plan()
        g["attributes"] = [attr]
        g["regions"] = {"C1": (180, 390, 220, 410)}
        with self.assertRaisesRegex(ValueError, "C1.Designator"):
            self.plan()

    def test_vertical_part_labels_share_one_side(self):
        group = dict(routes=[dict(net="RETURN", lines=[[400, 380, 400, 370]])],
                     attributes=[dict(kind="part", key=k, owner="R1", text=v, value=v)
                                 for k, v in [("Designator", "R1"), ("Name", "10kΩ")]])
        _, ref, value = wire.plan_labels(group, {"R1": (392, 378, 408, 422)}, [])
        self.assertEqual(ref["x"], value["x"])
        self.assertGreater(ref["x"], 408)
        self.assertGreater(ref["bounds"][1], value["bounds"][3])
        self.assertEqual((ref["align"], value["align"]), (2, 2))

    def test_net_label_stays_on_wire_without_covering_its_branch(self):
        group = dict(routes=[dict(net="BUS", lines=[[300, 400, 400, 400], [350, 400, 350, 440]])])
        label, = wire.plan_labels(group, {}, [])
        self.assertEqual((label["x"], label["y"]), (350, 400))
        self.assertLessEqual(label["bounds"][3], 400)
        self.assertGreater(wire.label_box("测试", 0, 0, 8, 3)[2], wire.label_box("ab", 0, 0, 8, 3)[2])

    def test_blocked_route_and_conflicting_exits(self):
        with self.assertRaisesRegex(ValueError, "conflicts"):
            wire.route_page([], {"A": [((200, 400), (210, 400))], "B": [((215, 400), (205, 400))]})
        with self.assertRaisesRegex(ValueError, "No clear route"):
            wire.route_page([(300, 220, 350, 760)], {"A": [((200, 400), (210, 400)),
                                                           ((500, 400), (490, 400))]})
