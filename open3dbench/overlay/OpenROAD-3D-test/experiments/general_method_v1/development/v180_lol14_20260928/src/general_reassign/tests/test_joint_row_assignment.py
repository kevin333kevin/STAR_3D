import copy
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import patch

from general_reassign.explicit_ordinary import apply
from general_reassign.joint_row_assignment import (
    _domains, _run_helper, generate_joint_row_descriptors, plan_identity,
    plan_joint_rows)
from general_reassign.joint_row_solver import solve
from general_reassign.native_repair import build_descriptor


SUFFIXES = {"upper": "_upper", "bottom": "_bottom"}


def candidate(x, y, width=2, *, distance=0, row="r"):
    return {"xy": [x, y], "orient": "R0", "row": row,
            "box": [x, y, x + width, y + 1], "tier": "bottom",
            "distance_dbu": distance, "row_rank": 0}


def fixture():
    masters = {}
    for stem in ("A", "B", "F"):
        for side in ("upper", "bottom"):
            masters[f"{stem}_{side}"] = {
                "width": 2, "height": 1, "site": "s",
                "symmetry_x": 1, "symmetry_y": 1, "pins": {}}

    def inst(name, master, x, y):
        return {"name": name, "master": master, "xy": [x, y],
                "box": [x, y, x + 2, y + 1], "orient": "R0",
                "status": "PLACED", "dont_touch": False,
                "sequential": False, "block": False}
    return {
        "dbu": 1, "die": [0, 0, 8, 2], "core": [0, 0, 8, 2],
        "masters": masters, "nets": {}, "hbt_pins": {},
        "rows": [
            {"name": "r0", "site": "s", "box": [0, 0, 8, 1],
             "origin": [0, 0], "spacing": 1, "orient": "R0",
             "site_height": 1, "symmetry_x": 1, "symmetry_y": 1},
            {"name": "r1", "site": "s", "box": [0, 1, 8, 2],
             "origin": [0, 1], "spacing": 1, "orient": "R0",
             "site_height": 1, "symmetry_x": 1, "symmetry_y": 1},
        ],
        "instances": {
            "a": inst("a", "A_upper", 0, 0),
            "b": inst("b", "B_upper", 2, 0),
            "fixed": inst("fixed", "F_bottom", 6, 0),
        },
    }


def limits(**overrides):
    value = {"max_targets": 12, "max_collateral": 4, "max_rows": 12,
             "max_slots": 8, "row_scan_cap": 128,
             "state_cap_per_seed": 4096, "solutions_per_seed": 2,
             "helper_wall_seconds": 5, "helper_cpu_seconds": 4,
             "helper_memory_mib": 256, "search_radius_um": 50}
    value.update(overrides)
    return value


class JointRowAssignmentTests(unittest.TestCase):
    def test_helper_programming_error_is_not_a_geometry_failure(self):
        completed = SimpleNamespace(returncode=1, stderr="Traceback: bug")
        with patch("general_reassign.joint_row_assignment.subprocess.run",
                   return_value=completed):
            with self.assertRaisesRegex(RuntimeError, "Traceback: bug"):
                _run_helper({}, state_cap=1, solution_cap=1,
                            wall_seconds=1, memory_mib=128, cpu_seconds=1)

    def test_helper_memory_exit_remains_a_bounded_resource_failure(self):
        completed = SimpleNamespace(returncode=73, stderr="")
        with patch("general_reassign.joint_row_assignment.subprocess.run",
                   return_value=completed):
            result = _run_helper({}, state_cap=1, solution_cap=1,
                                 wall_seconds=1, memory_mib=128,
                                 cpu_seconds=1)
        self.assertEqual(result["status"], "memory_limit")
        self.assertFalse(result["state_accounting_known"])

    def test_descriptor_build_propagates_geometry_programming_error(self):
        completed = SimpleNamespace(returncode=1, stderr="Traceback: geometry bug")
        with patch("general_reassign.joint_row_assignment.subprocess.run",
                   return_value=completed):
            with self.assertRaisesRegex(RuntimeError, "geometry bug"):
                build_descriptor(
                    fixture(), {"a": "A_bottom"}, set(), {"lane": "wns"},
                    eligible={"a", "b", "fixed"}, protected=set(),
                    suffixes=SUFFIXES,
                    capacity_fraction={"upper": 1.0, "bottom": 1.0},
                    displacement_cap_um=4,
                    capacity_options={"beam_width": 2, "branch_width": 2,
                                      "max_donors": 2},
                    options=limits(), baseline_endpoints={},
                    baseline_paths=[])

    def test_descriptor_preserves_geometry_resource_failure_provenance(self):
        completed = SimpleNamespace(returncode=73, stderr="")
        with patch("general_reassign.joint_row_assignment.subprocess.run",
                   return_value=completed):
            descriptor = build_descriptor(
                fixture(), {"a": "A_bottom"}, set(), {"lane": "wns"},
                eligible={"a", "b", "fixed"}, protected=set(),
                suffixes=SUFFIXES,
                capacity_fraction={"upper": 1.0, "bottom": 1.0},
                displacement_cap_um=4,
                capacity_options={"beam_width": 2, "branch_width": 2,
                                  "max_donors": 2},
                options=limits(), baseline_endpoints={}, baseline_paths=[])
        self.assertIn("host_failure", descriptor)
        failure = descriptor["native_repair_evidence"][
            "bounded_geometry_failure"]
        self.assertTrue(failure["helper_attempts"])
        self.assertTrue(all(row["returncode"] == 73
                            for row in failure["helper_attempts"]))

    def test_most_constrained_target_keeps_unique_slot(self):
        # A's nearest slot conflicts with B's only slot.  Sequential A-first
        # placement can fail; the finite joint solver keeps B's unique domain.
        problem = {"variables": [
            {"name": "a", "candidates": [candidate(0, 0), candidate(4, 0, distance=4)]},
            {"name": "b", "candidates": [candidate(0, 0)]},
        ]}
        result = solve(problem, state_cap=32, solution_cap=2, wall_seconds=1)
        self.assertEqual(result["status"], "solutions")
        self.assertEqual(result["solutions"][0]["b"]["xy"], [0, 0])
        self.assertEqual(result["solutions"][0]["a"]["xy"], [4, 0])
        self.assertLessEqual(result["states"], 32)

    def test_explicit_variable_cap_admits_bounded_load_policy_problem(self):
        problem = {"variables": [
            {"name": f"x{index}", "candidates": [candidate(index * 3, 0)]}
            for index in range(20)]}
        self.assertEqual(solve(problem, state_cap=64, solution_cap=1,
                               wall_seconds=1)["status"],
                         "unsupported_geometry")
        admitted = solve(problem, state_cap=64, solution_cap=1,
                         wall_seconds=1, max_variables=48)
        self.assertNotEqual(admitted["status"], "unsupported_geometry")
        self.assertLessEqual(admitted["states"], 64)

    def test_geometry_plan_is_explicit_and_consumed_without_repacking(self):
        data = fixture()
        targets = {"a": "A_bottom", "b": "B_bottom"}
        result = plan_joint_rows(
            data, targets, eligible={"a", "b", "fixed"}, protected=set(),
            suffixes=SUFFIXES, displacement_cap_um=4, limits=limits())
        self.assertEqual(result["status"], "solutions")
        self.assertTrue(result["helper_hard_limits"])
        plan = result["plans"][0]
        identity = plan_identity(targets, plan["placements"])
        certificate = {"schema": "general_reassign_explicit_ordinary_plan_v1",
                       "identity": identity, "placements": plan["placements"],
                       "repair_steps": plan["repair_steps"]}
        topology = copy.deepcopy(data)
        for name, master in targets.items():
            topology["instances"][name]["master"] = master
        placed = apply(data, topology, targets, certificate, suffixes=SUFFIXES,
                       displacement_cap_um=4)
        self.assertTrue(placed["row_audit"]["passed"])
        self.assertFalse(placed["ordinary_scope"]["repacked"])

    def test_pose_changes_descriptor_identity(self):
        first = {"a": {"master": "A_bottom", "xy": [0, 0], "orient": "R0"}}
        second = copy.deepcopy(first)
        second["a"]["xy"] = [1, 0]
        self.assertNotEqual(plan_identity({"a": "A_bottom"}, first),
                            plan_identity({"a": "A_bottom"}, second))

    def test_zero_domain_is_bounded_failure(self):
        problem = {"variables": [{"name": "a", "candidates": []}]}
        result = solve(problem, state_cap=4, solution_cap=1, wall_seconds=1)
        self.assertEqual(result["status"], "bounded_exhaustion")
        self.assertEqual(result["states"], 0)
        self.assertEqual(result["zero_domain"], ["a"])

    def test_collateral_keeps_only_original_orientation_legal_on_row(self):
        data = fixture()
        data["rows"][1].update(orient="MX", symmetry_x=0, symmetry_y=0)
        problem, _ = _domains(
            data, {"fixed": {"kind": "collateral", "master": "F_bottom"}},
            suffixes=SUFFIXES, protected=set(), budget_dbu=4,
            max_rows=12, max_slots=8, row_scan_cap=128)
        poses = problem["variables"][0]["candidates"]
        self.assertTrue(poses)
        self.assertTrue(all(pose["row"] != "r1" for pose in poses))
        self.assertTrue(all(pose["orient"] == "R0" for pose in poses))

    def test_same_tier_evacuation_can_create_target_space(self):
        data = fixture()
        data["die"] = data["core"] = [0, 0, 4, 1]
        data["rows"] = [{
            "name": "r0", "site": "s", "box": [0, 0, 4, 1],
            "origin": [0, 0], "spacing": 1, "orient": "R0",
            "site_height": 1, "symmetry_x": 1, "symmetry_y": 1}]
        data["masters"]["F_bottom"]["width"] = 1
        data["masters"]["G_bottom"] = {
            "width": 1, "height": 1, "site": "s",
            "symmetry_x": 1, "symmetry_y": 1, "pins": {}}
        data["instances"] = {
            "a": {"name": "a", "master": "A_upper", "xy": [1, 0],
                  "box": [1, 0, 3, 1], "orient": "R0", "status": "PLACED",
                  "dont_touch": False, "sequential": False, "block": False},
            "c": {"name": "c", "master": "F_bottom", "xy": [1, 0],
                  "box": [1, 0, 2, 1], "orient": "R0", "status": "PLACED",
                  "dont_touch": False, "sequential": False, "block": False},
            "blocker": {"name": "blocker", "master": "G_bottom", "xy": [3, 0],
                        "box": [3, 0, 4, 1], "orient": "R0", "status": "PLACED",
                        "dont_touch": False, "sequential": False, "block": False},
        }
        result = plan_joint_rows(
            data, {"a": "A_bottom"}, eligible={"a", "c"}, protected=set(),
            suffixes=SUFFIXES, displacement_cap_um=2, limits=limits())
        self.assertEqual(result["status"], "solutions")
        self.assertEqual(result["mode"], "same_tier_evacuation")
        self.assertTrue(result["plans"])
        self.assertIn("c", result["plans"][0]["ordinary_repair"])
        self.assertTrue(result["plans"][0]["row_audit"]["passed"])

    def test_near_and_roomy_rows_leave_room_for_alternate_slots(self):
        data = fixture()
        data["instances"] = {"a": data["instances"]["a"]}
        data["rows"] = []
        for index in range(12):
            width = 20 if index == 11 else 2
            data["rows"].append({
                "name": f"r{index}", "site": "s", "box": [0, index, width, index + 1],
                "origin": [0, index], "spacing": 1, "orient": "R0",
                "site_height": 1, "symmetry_x": 1, "symmetry_y": 1})
        problem, _ = _domains(
            data, {"a": {"kind": "target", "master": "A_bottom"}},
            suffixes=SUFFIXES, protected=set(), budget_dbu=40,
            max_rows=12, max_slots=8, row_scan_cap=128)
        poses = problem["variables"][0]["candidates"]
        counts = Counter(pose["row"] for pose in poses)
        self.assertEqual(len(poses), 8)
        self.assertIn("r11", counts)
        self.assertGreater(max(counts.values()), 1)

    def test_direct_timeout_charges_grant_before_evacuation(self):
        compact = {"variables": [{"name": "a", "candidates": [candidate(0, 0)]}]}
        timeout = {"status": "timeout", "solutions": [], "states": 0,
                   "backtracks": 0, "state_accounting_known": False}
        exhausted = {"status": "bounded_exhaustion", "solutions": [], "states": 2,
                     "backtracks": 1, "state_accounting_known": True}
        truncation = {"row_scan": 0, "row_retention": 0, "slot_retention": 0}
        with patch("general_reassign.joint_row_assignment._domains",
                   side_effect=[(copy.deepcopy(compact), truncation),
                                (copy.deepcopy(compact), truncation)]), \
             patch("general_reassign.joint_row_assignment._candidate_conflicts",
                   return_value=1), \
             patch("general_reassign.joint_row_assignment._evacuation_variables",
                   return_value=["fixed"]), \
             patch("general_reassign.joint_row_assignment._run_helper",
                   side_effect=[timeout, exhausted]) as helper:
            result = plan_joint_rows(
                fixture(), {"a": "A_bottom"}, eligible={"a", "fixed"},
                protected=set(), suffixes=SUFFIXES, displacement_cap_um=4,
                limits=limits(state_cap_per_seed=5))
        self.assertEqual([call.kwargs["state_cap"] for call in helper.call_args_list], [2, 3])
        self.assertEqual(result["states_measured"], 2)
        self.assertEqual(result["states_charged"], 4)
        self.assertLessEqual(result["states_charged"], 5)

    def test_global_state_cap_passes_partial_last_grant(self):
        regions = [{"component": name, "lane": "wns", "alternatives": [(
            {"targets": {"a": "A_bottom"}}, [])]} for name in ("x", "y")]
        grants = []

        def bounded_result(*args, **kwargs):
            grant = kwargs["limits"]["state_cap_per_seed"]
            grants.append(grant)
            return {"status": "bounded_exhaustion", "plans": [],
                    "states": grant, "states_measured": grant,
                    "states_charged": grant}

        with patch("general_reassign.joint_row_assignment._electrical_regions",
                   return_value=regions), \
             patch("general_reassign.joint_row_assignment._capacity_ok", return_value=True), \
             patch("general_reassign.joint_row_assignment.plan_joint_rows",
                   side_effect=bounded_result):
            result = generate_joint_row_descriptors(
                {}, [], eligible=set(), protected=set(), suffixes=SUFFIXES,
                capacity_fraction=0.5, displacement_cap_um=2,
                options={"max_regions": 2, "variants_per_region": 1,
                         "state_cap": 5, "state_cap_per_seed": 4,
                         "helper_wall_seconds": 0.1, "design_wall_seconds": 120})
        self.assertEqual(grants, [4, 1])
        self.assertEqual(result["states_expanded"], 5)
        self.assertEqual(result["states_measured"], 5)


if __name__ == "__main__":
    unittest.main()
