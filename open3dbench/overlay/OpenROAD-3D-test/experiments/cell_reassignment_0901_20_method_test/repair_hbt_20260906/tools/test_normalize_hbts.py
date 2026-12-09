#!/usr/bin/env python3
"""Fast unit coverage for topology policy and continuous-coordinate legalization."""
import copy
import unittest

import normalize_hbts as n


def fixture():
    def cell(master, x=0):
        return {"master": master, "type": "CORE", "box": [x, 0, x + 1000, 1000],
                "xy": [x, 0], "orient": "R0", "status": "PLACED", "module": ""}
    return {"dbu": 1000, "core": [0, 0, 20000, 20000],
            "instances": {"a": cell("BUF_bottom"), "b": cell("BUF_upper", 5000)},
            "nets": {"not_a_suffix": {"sigtype": "SIGNAL", "pins": [
                {"kind": "I", "io": "OUTPUT", "name": "a", "pin": "Z"},
                {"kind": "I", "io": "INPUT", "name": "b", "pin": "A"}]}},
            "hbt_pins": {}, "port_shapes": {}, "rows": [],
            "masters": {"HBT_BOTIN": {"width": 1000, "height": 1000, "pins": {"BOT": "INPUT", "TOP": "OUTPUT"}},
                        "HBT_TOPIN": {"width": 1000, "height": 1000, "pins": {"BOT": "OUTPUT", "TOP": "INPUT"}}}}


def add_hbt(data, name, xy, bot="n1", top="n2", master="HBT_BOTIN"):
    x, y = xy
    data["instances"][name] = {"master": master, "type": "CORE", "box": [x, y, x + 1000, y + 1000],
                              "xy": [x, y], "orient": "R0", "status": "PLACED", "module": ""}
    data["hbt_pins"][name] = {"BOT": {"io": "INPUT" if master == "HBT_BOTIN" else "OUTPUT", "net": bot},
                              "TOP": {"io": "OUTPUT" if master == "HBT_BOTIN" else "INPUT", "net": top}}
    for side, net in (("BOT", bot), ("TOP", top)):
        data["nets"].setdefault(net, {"sigtype": "SIGNAL", "pins": []})["pins"].append(
            {"kind": "I", "io": data["hbt_pins"][name][side]["io"], "name": name, "pin": side})


class TopologyTests(unittest.TestCase):
    def test_missing_hbt_is_created_from_actual_pins(self):
        d = fixture()
        p = n.plan_topology(d, {}, set())
        self.assertEqual(len(p), 1)
        self.assertEqual(p[0]["hbt"]["master"], "HBT_BOTIN")
        self.assertTrue(p[0]["hbt"]["new"])
        self.assertEqual(p[0]["target_nets"], {"bottom": "not_a_suffix_BOT", "upper": "not_a_suffix_TOP"})

    def test_upper_driver_gets_topin(self):
        d = fixture()
        d["instances"]["a"]["master"] = "BUF_upper"
        d["instances"]["b"]["master"] = "BUF_bottom"
        self.assertEqual(n.plan_topology(d, {}, set())[0]["hbt"]["master"], "HBT_TOPIN")

    def test_wrong_side_and_direction_are_repaired(self):
        d = fixture()
        old = d["nets"].pop("not_a_suffix")["pins"]
        d["nets"]["unrelated"] = {"sigtype": "SIGNAL", "pins": [old[1]]}
        d["nets"]["different"] = {"sigtype": "SIGNAL", "pins": [old[0]]}
        add_hbt(d, "h", [7000, 7000], "unrelated", "different", "HBT_TOPIN")
        p = n.plan_topology(d, {}, set())[0]
        self.assertEqual(p["hbt"]["master"], "HBT_BOTIN")
        self.assertEqual(p["hbt"]["name"], "h")
        self.assertEqual(p["endpoint_count"], 2)
        self.assertEqual(n.logical_base(p["target_nets"]["bottom"]), n.logical_base(p["target_nets"]["upper"]))

    def test_net_suffix_never_unions_disconnected_nets(self):
        d = fixture()
        a, b = d["nets"].pop("not_a_suffix")["pins"]
        d["nets"]["foo_BOT"] = {"sigtype": "SIGNAL", "pins": [a]}
        d["nets"]["foo_TOP"] = {"sigtype": "SIGNAL", "pins": [b]}
        self.assertEqual(len(n.components(d)[0]), 2)
        self.assertIn("foo", n.audit(d, {}, set(), 1000)["refiner_logical_base_collisions"])
        p = n.plan_topology(d, {}, set())
        self.assertEqual(len(p), 2)
        self.assertTrue(all(op["reason"] == "disambiguate_disconnected_refiner_alias" and not op["hbt"] for op in p))
        self.assertNotEqual(p[0]["add_nets"], p[1]["add_nets"])

    def test_empty_alias_is_deleted_not_joined(self):
        d = fixture()
        d["instances"]["b"]["master"] = "BUF_bottom"
        d["nets"]["foo_BOT"] = d["nets"].pop("not_a_suffix")
        d["nets"]["foo_TOP"] = {"sigtype": "SIGNAL", "pins": []}
        p = n.plan_topology(d, {}, set())
        self.assertEqual(len(p), 1)
        self.assertEqual(p[0]["reason"], "remove_empty_colliding_alias")
        self.assertEqual(p[0]["remove_nets"], ["foo_TOP"])

    def test_multidriver_rejected(self):
        d = fixture()
        d["nets"]["not_a_suffix"]["pins"][1]["io"] = "OUTPUT"
        with self.assertRaisesRegex(ValueError, "exactly one real driver"):
            n.plan_topology(d, {}, set())

    def test_no_driver_rejected_on_cross_tier_net(self):
        d = fixture()
        d["nets"]["not_a_suffix"]["pins"][0]["io"] = "INPUT"
        with self.assertRaisesRegex(ValueError, "exactly one real driver"):
            n.plan_topology(d, {}, set())

    def test_clock_name_alone_is_not_exempt(self):
        d = fixture()
        d["nets"]["clk_fake"] = d["nets"].pop("not_a_suffix")
        self.assertEqual(len(n.plan_topology(d, {}, set())), 1)
        self.assertEqual(n.plan_topology(d, {}, {"clk_fake"}), [])

    def test_clock_sigtype_explicitly_exempt(self):
        d = fixture()
        d["nets"]["not_a_suffix"]["sigtype"] = "CLOCK"
        self.assertEqual(n.plan_topology(d, {}, set()), [])

    def test_unknown_cross_tier_port_rejected(self):
        d = fixture()
        d["nets"]["not_a_suffix"]["pins"].append({"kind": "B", "io": "OUTPUT", "name": "out"})
        with self.assertRaisesRegex(ValueError, "unknown endpoint tier"):
            n.plan_topology(d, {}, set())

    def test_pure_segment_port_inference_is_reported(self):
        d = fixture()
        d["instances"]["b"]["master"] = "BUF_bottom"
        d["nets"]["not_a_suffix"]["pins"].append({"kind": "B", "io": "OUTPUT", "name": "out"})
        ports, errors = n.resolve_ports(d, n.components(d)[0], {}, {})
        self.assertEqual(errors, [])
        self.assertEqual(ports["out"]["tier"], "bottom")
        self.assertEqual(ports["out"]["evidence"], "existing_pure_tier_physical_segment")

    def test_physical_port_map_contradiction_is_rejected(self):
        d = fixture()
        d["nets"]["not_a_suffix"]["pins"].append({"kind": "B", "io": "OUTPUT", "name": "out"})
        d["port_shapes"]["out"] = [{"layer": "metal11", "routing_level": 11, "box": [0, 0, 20, 20]}]
        _, errors = n.resolve_ports(d, n.components(d)[0], {"out": "bottom"}, {"metal11": "upper"})
        self.assertTrue(errors)

    def test_multiple_hbts_collapse_using_connectivity(self):
        d = fixture()
        old = d["nets"].pop("not_a_suffix")["pins"]
        d["nets"]["x"] = {"sigtype": "SIGNAL", "pins": [old[0]]}
        d["nets"]["z"] = {"sigtype": "SIGNAL", "pins": [old[1]]}
        add_hbt(d, "h1", [7000, 7000], "x", "y")
        add_hbt(d, "h2", [9000, 9000], "z", "y")
        self.assertEqual(len(n.components(d)[0]), 1)
        p = n.plan_topology(d, {}, set())[0]
        self.assertEqual(len(p["remove_hbts"]), 1)
        self.assertEqual(p["endpoint_count"], 2)


class GeometryTests(unittest.TestCase):
    def test_spacing_boundary_is_legal(self):
        a, b = [0, 0, 1000, 1000], [2000, 0, 3000, 1000]
        self.assertFalse(n.intersects(a, b, 1000))
        self.assertTrue(n.intersects(a, [1999, 0, 2999, 1000], 1000))

    def test_diagonal_keepout_is_square(self):
        self.assertTrue(n.intersects([0, 0, 1000, 1000], [1700, 1700, 2700, 2700], 1000))

    def test_legal_off_grid_location_is_preserved(self):
        d = fixture()
        add_hbt(d, "h1", [123, 456])
        add_hbt(d, "h2", [7007, 8009], "x", "y")
        g = n.plan_geometry(d, [], 1000)
        self.assertEqual(g["moves"], [])

    def test_two_conflicts_only_move_one_existing_hbt(self):
        d = fixture()
        add_hbt(d, "h1", [123, 456])
        add_hbt(d, "h2", [1500, 456], "x", "y")
        g = n.plan_geometry(d, [], 1000)
        self.assertEqual(len(g["moves"]), 1)
        self.assertEqual(n.rectangle_pairs(g["final_boxes"], 1000), [])

    def test_outside_core_is_relocated_inside(self):
        d = fixture()
        add_hbt(d, "h1", [-100, 20100])
        g = n.plan_geometry(d, [], 1000)
        self.assertTrue(n.within(g["final_boxes"]["h1"], d["core"]))

    def test_exact_small_vertex_cover(self):
        self.assertEqual(n.small_vertex_cover([("a", "b"), ("b", "c"), ("b", "d")]), {"b"})

    def test_search_uses_keepout_edges_not_global_grid(self):
        index = n.SpatialBoxes(3000)
        index.add("h", [123, 456, 1123, 1456])
        xy = n.nearest_legal([1400, 500], 1000, 1000, [0, 0, 20000, 20000], 1000, index)
        self.assertEqual(xy, [2123, 500])

    def test_explicit_coordinate_quantum_preserves_legal_positions(self):
        d = fixture()
        add_hbt(d, "h1", [120, 460])
        add_hbt(d, "h2", [7020, 8000], "x", "y")
        self.assertEqual(n.plan_geometry(d, [], 1000, quantum=20)["moves"], [])

    def test_explicit_quantum_repairs_half_step_without_spacing_conflict(self):
        d = fixture()
        add_hbt(d, "h1", [130, 460])
        add_hbt(d, "h2", [2120, 460], "x", "y")
        g = n.plan_geometry(d, [], 1000, quantum=20)
        self.assertEqual(len(g["moves"]), 1)
        self.assertEqual(g["moves"][0]["after_xy"], [120, 460])
        self.assertEqual(n.rectangle_pairs(g["final_boxes"], 1000), [])
        self.assertTrue(all(b[0] % 20 == 0 and b[1] % 20 == 0 for b in g["final_boxes"].values()))

    def test_quantum_is_absolute_not_core_relative(self):
        index = n.SpatialBoxes(3000)
        xy = n.nearest_legal([123, 456], 1000, 1000, [3, 7, 20003, 20007], 1000, index, quantum=20)
        self.assertEqual(xy, [120, 460])

    def test_quantum_boundary_projection_rounds_away_from_keepout(self):
        index = n.SpatialBoxes(3000)
        index.add("h", [120, 460, 1120, 1460])
        xy = n.nearest_legal([1410, 510], 1000, 1000, [0, 0, 20000, 20000], 1000, index, quantum=20)
        self.assertEqual(xy, [2120, 500])

    def test_tcl_names_are_hex_encoded(self):
        self.assertEqual(n.tcl_string("a[3]$danger\\name"), "[unhex " + "a[3]$danger\\name".encode().hex() + "]")


if __name__ == "__main__":
    unittest.main()
