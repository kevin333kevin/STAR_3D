import copy
import unittest
from unittest.mock import patch

from general_reassign.joint_row_assignment import plan_joint_rows
from general_reassign.tests.test_path_partition import fixture as path_fixture
from general_reassign.tests.test_joint_row_assignment import fixture, limits, SUFFIXES
from general_reassign import workflow
from general_reassign.timing_geometry import (_descriptor, _failure_descriptor,
    _group_cost, _path_groups, generate_timing_geometry_descriptors,
    next_timing_geometry_descriptor, preferred_origins, score_pose)


def geometry(data):
    models = {}
    pins = {}
    for master, record in data["masters"].items():
        model = {"width": record["width"], "height": record["height"],
                 "origin": [0, 0], "pins": {
                     "A": {"io": "INPUT", "boxes": [[0, 0, 1, 1]]},
                     "Z": {"io": "OUTPUT", "boxes": [[record["width"] - 1, 0,
                                                          record["width"], 1]]}}}
        models[master] = model
    for name, inst in data["instances"].items():
        for pin in ("A", "Z"):
            offset = 0 if pin == "A" else data["masters"][inst["master"]]["width"] - 1
            pins[name + "/" + pin] = {"valid": True,
                "xy_dbu": [inst["xy"][0] + offset, inst["xy"][1]]}
    return {"dbu": data["dbu"], "masters": models, "pins": pins, "ports": {}}


class TimingGeometryTests(unittest.TestCase):
    def test_cross_tier_native_path_maps_through_both_hbt_terminals(self):
        data, paths = path_fixture(["bottom", "upper"])
        representatives, groups, bounds = _path_groups(
            data, paths, max_paths=8, max_segments=32)
        self.assertFalse(bounds["segment_cap_reached"])
        self.assertEqual(len(groups), 3)
        self.assertEqual(len(representatives), 1)
        self.assertEqual(len(representatives[0]["groups"]), 1)
        key = representatives[0]["groups"][0]
        self.assertEqual(set(groups[key]["nets"]), {"n0", "f0"})

    def test_dispatch_is_fixed_pair_order_and_failure_does_not_hide_mate(self):
        seed = {"candidate_id": "seed", "targets": {"a": "A_bottom"}}
        rows = [
            _failure_descriptor(seed, "timing", "pair1", "failed", 1, 1),
            _failure_descriptor(seed, "control", "pair0", "failed", 0, 0),
            _failure_descriptor(seed, "timing", "pair0", "failed", 0, 1),
            _failure_descriptor(seed, "control", "pair1", "failed", 1, 0),
        ]
        state = {}
        ordered = []
        while rows:
            ordered.append(next_timing_geometry_descriptor(rows, state))
        self.assertEqual([(row["timing_geometry_evidence"]["pair_index"],
                           row["timing_geometry_evidence"]["member_index"])
                          for row in ordered], [(0, 0), (0, 1), (1, 0), (1, 1)])
        self.assertEqual(state["dispatch_count"], 4)

    @staticmethod
    def _generation_options():
        return {"max_seeds": 4, "max_targets": 12, "max_cells": 16,
                "descriptor_cap": 8, "state_cap_per_seed": 16,
                "state_cap": 64, "max_representative_paths": 8,
                "max_path_segments": 32, "max_collateral": 4,
                "max_rows": 12, "max_slots": 8, "row_scan_cap": 128,
                "solutions_per_seed": 2, "helper_wall_seconds": 1,
                "helper_cpu_seconds": 1, "helper_memory_mib": 128,
                "search_radius_um": 10, "design_wall_seconds": 30}

    @staticmethod
    def _plan(name, x):
        placement = {name: {"master": "A_bottom", "xy": [x, 0],
                            "orient": "R0", "reference_displacement_um": x}}
        return {"placements": placement, "ordinary_repair": {},
                "repair_steps": [], "row_audit": {"passed": True}}

    def test_control_failure_is_charged_without_suppressing_timing_pose(self):
        regions = []
        for index in range(4):
            seed = {"candidate_id": f"seed{index}",
                    "targets": {f"a{index}": "A_bottom"}}
            regions.append({"component": f"g{index}",
                            "alternatives": [(seed, [seed])]})
        calls = {name: 0 for name in ("a0", "a1", "a2", "a3")}

        def plan(data, targets, **kwargs):
            name = next(iter(targets))
            calls[name] += 1
            if "preferred_origins" not in kwargs:
                return {"status": "bounded_exhaustion", "plans": [],
                        "states_measured": 1, "states_charged": 1}
            return {"status": "solutions", "plans": [self._plan(name, 1)],
                    "states_measured": 1, "states_charged": 1,
                    "helper_hard_limits": True}

        with patch("general_reassign.timing_geometry._path_groups",
                   return_value=([{"weight": 1}], {}, {})), \
             patch("general_reassign.timing_geometry._electrical_regions",
                   return_value=regions), \
             patch("general_reassign.timing_geometry._capacity_ok", return_value=True), \
             patch("general_reassign.timing_geometry.preferred_origins",
                   side_effect=lambda data, geo, targets, reps:
                       {next(iter(targets)): [1, 0]}), \
             patch("general_reassign.timing_geometry.score_pose",
                   return_value={"worst_normalized_geometric_cost": .5,
                                 "debt_weighted_mean_normalized_geometric_cost": .5,
                                 "proxy_is_not_timing_or_rc_prediction": True}), \
             patch("general_reassign.timing_geometry.plan_joint_rows",
                   side_effect=plan):
            result = generate_timing_geometry_descriptors(
                {}, [], [], {}, {}, eligible=set(), protected=set(),
                suffixes=SUFFIXES, capacity_fraction=.5,
                displacement_cap_um=10, options=self._generation_options())
        self.assertEqual(len(result["descriptors"]), 8)
        for pair in range(4):
            members = result["descriptors"][pair * 2:pair * 2 + 2]
            self.assertIn("host_failure", members[0])
            self.assertEqual(members[0]["timing_geometry_evidence"]["member_index"], 0)
            self.assertNotIn("host_failure", members[1])
            self.assertEqual(members[1]["timing_geometry_evidence"]["role"],
                             "timing_unmatched")
        self.assertEqual(calls, {name: 2 for name in calls})
        # Exercise the real final preflight capacity boundary, then the real
        # dedicated dispatcher.  Failed member 0 and legal member 1 must both
        # survive for all four preregistered pairs.
        expanded = workflow._expand_initial_capacity_preserving_explicit(
            {}, {"descriptors": result["descriptors"], "eligible_cells": []},
            {}, entry={}, options={}, cap=64)
        self.assertEqual(len(expanded["descriptors"]), 8)
        self.assertEqual(expanded["timing_geometry_host_failure_bypass_count"], 4)
        pending, state, dispatched = list(expanded["descriptors"]), {}, []
        while True:
            row = next_timing_geometry_descriptor(pending, state)
            if row is None:
                break
            dispatched.append(row)
        self.assertEqual(len(dispatched), 8)
        self.assertEqual([(row["timing_geometry_evidence"]["pair_index"],
                           row["timing_geometry_evidence"]["member_index"])
                          for row in dispatched],
                         [(pair, member) for pair in range(4) for member in range(2)])

    def test_unsupported_proxy_retains_two_legal_control_poses(self):
        seed = {"candidate_id": "seed", "targets": {"a": "A_bottom"}}
        region = {"component": "g", "alternatives": [(seed, [seed])]}
        calls = 0

        def plan(*args, **kwargs):
            nonlocal calls
            calls += 1
            plans = ([self._plan("a", 0), self._plan("a", 2)]
                     if "preferred_origins" not in kwargs else [self._plan("a", 1)])
            return {"status": "solutions", "plans": plans,
                    "states_measured": 1, "states_charged": 1,
                    "helper_hard_limits": True}

        with patch("general_reassign.timing_geometry._path_groups",
                   return_value=([{"weight": 1}], {}, {})), \
             patch("general_reassign.timing_geometry._electrical_regions",
                   return_value=[region]), \
             patch("general_reassign.timing_geometry._capacity_ok", return_value=True), \
             patch("general_reassign.timing_geometry.preferred_origins",
                   return_value={"a": [1, 0]}), \
             patch("general_reassign.timing_geometry.score_pose",
                   side_effect=ValueError("unsupported proxy")), \
             patch("general_reassign.timing_geometry.plan_joint_rows",
                   side_effect=plan):
            result = generate_timing_geometry_descriptors(
                {}, [], [], {}, {}, eligible={"a"}, protected=set(),
                suffixes=SUFFIXES, capacity_fraction=.5,
                displacement_cap_um=10, options=self._generation_options())
        self.assertEqual(calls, 2)
        self.assertEqual(len(result["descriptors"]), 2)
        self.assertEqual([row["timing_geometry_evidence"]["role"]
                          for row in result["descriptors"]],
                         ["control", "control_alternate"])
        self.assertTrue(all("host_failure" not in row
                            for row in result["descriptors"]))
        self.assertEqual(result["failures"]["proxy"], 1)

    def test_preferred_origin_changes_bounded_legal_pose(self):
        data = fixture()
        control = plan_joint_rows(
            data, {"a": "A_bottom"}, eligible={"a", "b", "fixed"},
            protected=set(), suffixes=SUFFIXES, displacement_cap_um=6,
            limits=limits(solutions_per_seed=1))
        timing = plan_joint_rows(
            data, {"a": "A_bottom"}, eligible={"a", "b", "fixed"},
            protected=set(), suffixes=SUFFIXES, displacement_cap_um=6,
            limits=limits(solutions_per_seed=1), preferred_origins={"a": [4, 0]})
        self.assertTrue(control["plans"] and timing["plans"])
        control_x = control["plans"][0]["placements"]["a"]["xy"][0]
        timing_x = timing["plans"][0]["placements"]["a"]["xy"][0]
        self.assertLess(abs(timing_x - 4), abs(control_x - 4))
        self.assertNotEqual(control_x, timing_x)

    def test_off_path_receiver_remains_in_physical_net_cost(self):
        data = fixture()
        data["instances"] = {
            "d": {**data["instances"]["a"], "name": "d", "master": "A_bottom", "xy": [0, 0], "box": [0, 0, 2, 1]},
            "a": {**data["instances"]["a"], "name": "a", "master": "A_bottom", "xy": [5, 0], "box": [5, 0, 7, 1]},
            "l": {**data["instances"]["a"], "name": "l", "master": "A_bottom", "xy": [10, 0], "box": [10, 0, 12, 1]},
        }
        group = {"key": "n", "hbts": [], "endpoints": [
            {"kind": "I", "name": "d", "pin": "Z", "io": "OUTPUT"},
            {"kind": "I", "name": "a", "pin": "A", "io": "INPUT"},
            {"kind": "I", "name": "l", "pin": "A", "io": "INPUT"},
        ]}
        geo = geometry(data)
        before = _group_cost(data, geo, group, {}, {}, SUFFIXES)
        after = _group_cost(data, geo, group, {}, {"a": {"xy": [0, 0], "orient": "R0"}}, SUFFIXES)
        self.assertGreater(after, before)
        self.assertEqual(after, 10)

    def test_proxy_uses_debt_weighted_paths_and_is_not_timing(self):
        data = fixture()
        data["instances"] = {
            "d": {**data["instances"]["a"], "name": "d", "master": "A_bottom", "xy": [0, 0], "box": [0, 0, 2, 1]},
            "a": {**data["instances"]["a"], "name": "a", "master": "A_bottom", "xy": [5, 0], "box": [5, 0, 7, 1]},
        }
        group = {"key": "n", "hbts": [], "endpoints": [
            {"kind": "I", "name": "d", "pin": "Z", "io": "OUTPUT"},
            {"kind": "I", "name": "a", "pin": "A", "io": "INPUT"}]}
        reps = [{"endpoint": "a/A", "weight": .2, "groups": ["n"]}]
        result = score_pose(data, geometry(data), {}, {}, SUFFIXES, reps, {"n": group})
        self.assertGreater(result["worst_normalized_geometric_cost"], 0)
        self.assertTrue(result["proxy_is_not_timing_or_rc_prediction"])

    def test_equal_map_different_pose_keeps_distinct_descriptor_identity(self):
        data = fixture()
        first = plan_joint_rows(
            data, {"a": "A_bottom"}, eligible={"a", "b", "fixed"},
            protected=set(), suffixes=SUFFIXES, displacement_cap_um=6,
            limits=limits(solutions_per_seed=2))
        self.assertGreaterEqual(len(first["plans"]), 2)
        seed = {"candidate_id": "seed", "capacity_seed_id": "seed",
                "family": "joint_partition", "targets": {"a": "A_bottom"}}
        proxy = {"worst_normalized_geometric_cost": 1.,
                 "debt_weighted_mean_normalized_geometric_cost": 1.,
                 "proxy_is_not_timing_or_rc_prediction": True}
        a = _descriptor(seed, first["plans"][0], first, "control", "pair", proxy, 16)
        b = _descriptor(seed, first["plans"][1], first, "control_alternate", "pair", proxy, 16)
        self.assertEqual(a["targets"], b["targets"])
        self.assertNotEqual(a["candidate_id"], b["candidate_id"])
        self.assertNotEqual(a["explicit_ordinary_plan"]["identity"],
                            b["explicit_ordinary_plan"]["identity"])


if __name__ == "__main__":
    unittest.main()
