import copy
import inspect
import unittest
from unittest.mock import patch

from general_reassign.common import digest
from general_reassign.native_repair import (
    FIXED_ATTEMPTS, _fallback, _used_signatures, bound_path_evidence,
    build_descriptor, choose_deletion_block,
    choose_replacement_block, complete_response, initialize_state,
    next_descriptor)


SUFFIX = {"bottom": "_bottom", "upper": "_upper"}
B_METRICS = {"setup_tns_ns": -10.0, "setup_wns_ns": -1.0}


def simple_data(count=16):
    masters = {}
    for tier_name in SUFFIX:
        masters[f"BUF_{tier_name}"] = {
            "width": 10, "height": 10, "site": "s", "pins": {}}
    instances = {}
    for index in range(count):
        instances[f"c{index}"] = {
            "name": f"c{index}", "master": "BUF_bottom",
            "xy": [index * 20, 0], "box": [index * 20, 0, index * 20 + 10, 10],
            "orient": "R0", "status": "PLACED"}
    return {"dbu": 1, "core": [0, 0, 10000, 10000],
            "instances": instances, "masters": masters, "rows": []}


def source_descriptor(index, lane, names):
    targets = {name: "BUF_upper" for name in names}
    value = {"family": "path_boundary", "targets": targets,
             "lane": lane, "lane_score": 10.0 - index,
             "source": "fresh_B_inventory_and_early_STA"}
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


def fake_builder(_data, intent, retained, evidence, **_kwargs):
    value = {"family": "native_repair", "targets": dict(intent),
             "lane": evidence["lane"], "lane_score": evidence["lane_score"],
             "native_repair_evidence": {**evidence,
                 "electrical_intent": dict(intent),
                 "hard_retained_B_cells": sorted(retained),
                 "ordinary_plan_identity": digest([intent, sorted(retained)])},
             "explicit_ordinary_plan": {"identity": digest(intent)}}
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


class NativeRepairTests(unittest.TestCase):
    def setUp(self):
        self.data = simple_data()
        self.pending = [
            source_descriptor(0, "wns", ["c0", "c1", "c2", "c3"]),
            source_descriptor(1, "tns", ["c4", "c5", "c6", "c7"]),
            source_descriptor(2, "tns", ["c8", "c9"]),
            source_descriptor(3, "wns", ["c10", "c11"]),
            source_descriptor(4, "tns", ["c12", "c13"]),
            source_descriptor(5, "wns", ["c14", "c15"]),
        ]
        self.kwargs = dict(
            data=self.data, baseline_endpoints={"e": -1.0},
            baseline_paths=[{"mode": "max", "endpoint": "e",
                             "cells": ["c0", "c1"]}],
            observations={}, baseline_metrics=B_METRICS,
            eligible=set(self.data["instances"]), protected=set(),
            suffixes=SUFFIX, capacity_fraction={"bottom": 1.0, "upper": 1.0},
            displacement_cap_um=50,
            capacity_options={"beam_width": 2, "branch_width": 2,
                              "max_donors": 2},
            options={"max_targets": 12, "max_edit_cells": 3,
                     "max_collateral": 4, "max_rows": 12, "max_slots": 8,
                     "row_scan_cap": 128, "state_cap_per_seed": 4096,
                     "solutions_per_seed": 1, "search_radius_um": 50,
                     "helper_wall_seconds": 5, "helper_cpu_seconds": 4,
                     "helper_memory_mib": 256})

    def test_complete_join_never_fills_missing_M_with_zero(self):
        with self.assertRaisesRegex(ValueError, "identical complete endpoint keys"):
            complete_response({"a": -1.0, "b": -0.2}, {"a": -0.5})

    def test_path_support_is_bounded_but_endpoint_vectors_are_not_truncated(self):
        paths = [{"mode": "max", "endpoint": f"e{i}", "slack_ns": -1 + i / 10,
                  "path_rank": i, "cells": [f"c{i}", f"c{i+1}"],
                  "arcs": [{}, {}, {}]} for i in range(6)]
        retained, report = bound_path_evidence(
            paths, max_representatives=3, max_stages=5, max_pin_records=7)
        self.assertEqual(len(retained), 2)
        self.assertTrue(report["truncated"])
        self.assertTrue(report["complete_endpoint_vectors_untruncated"])

    def test_adverse_deletion_restores_a_cell_to_B(self):
        response = complete_response({"e": -1.0}, {"e": -2.0})
        removed = choose_deletion_block(
            {"c0": "BUF_upper", "c1": "BUF_upper", "c2": "BUF_upper"},
            response, [{"mode": "max", "endpoint": "e", "cells": ["c1"]}])
        self.assertEqual(removed, ["c1"])

    def test_replacement_comes_only_from_current_M_paths(self):
        response = complete_response({"e": -1.0}, {"e": -1.5})
        selected = choose_replacement_block(
            self.data, set(self.data["instances"]), {"c0": "BUF_upper"},
            {"c2"}, response,
            [{"mode": "max", "endpoint": "e", "cells": ["c1", "c2", "c3"]}],
            SUFFIX, max_cells=3)
        self.assertEqual(selected, ["c1", "c3"])

    def test_capacity_cannot_recruit_hard_retained_cell_and_geometry_is_fresh(self):
        class Solver:
            excluded = None
            eligible = None
            def __init__(self, _data, **kwargs):
                Solver.eligible = kwargs["eligible"]
            def propose(self, targets, *, excluded_donors=()):
                Solver.excluded = set(excluded_donors)
                return {"status": "already_within_capacity", "proposals": []}

        placement = {"placements": {"c0": {
            "xy": [0, 0], "orient": "R0", "row": "r",
            "master": "BUF_upper", "kind": "reassignment",
            "before_xy": [0, 0], "before_orient": "R0",
            "reference": "fixed_B_origin", "reference_displacement_um": 0.0}},
            "ordinary_repair": {}, "repair_steps": []}
        plan = {"plans": [placement], "mode": "joint", "states": 1,
                "backtracks": 0, "helper_hard_limits": True}
        evidence = {"trajectory": 0, "phase_index": 1, "phase": "deletion",
                    "lane": "wns", "lane_score": 1.0,
                    "parent_geometry_identity_invalidated": "old-plan"}
        with patch("general_reassign.native_repair.CapacityCompensator", Solver), \
             patch("general_reassign.native_repair._capacity_ok", return_value=True), \
             patch("general_reassign.native_repair.plan_joint_rows", return_value=plan):
            descriptor = build_descriptor(
                self.data, {"c0": "BUF_upper"}, {"c1"}, evidence,
                eligible=set(self.data["instances"]), protected=set(),
                suffixes=SUFFIX, capacity_fraction={"bottom": 1, "upper": 1},
                displacement_cap_um=50,
                capacity_options=self.kwargs["capacity_options"],
                options=self.kwargs["options"],
                baseline_endpoints={"e": -1.0}, baseline_paths=[])
        self.assertEqual(Solver.excluded, {"c1"})
        self.assertNotIn("c1", Solver.eligible)
        self.assertEqual(descriptor["explicit_ordinary_plan"]["reference"], "fixed_B")
        self.assertEqual(descriptor["native_repair_evidence"][
            "parent_geometry_identity_invalidated"], "old-plan")
        self.assertFalse(descriptor["native_repair_evidence"][
            "old_parent_donors_inherited"])

    def test_native_tier_dpl_defers_both_die_geometry_after_capacity_audit(self):
        class Solver:
            excluded = None

            def __init__(self, _data, **_kwargs):
                pass

            def propose(self, targets, *, excluded_donors=()):
                Solver.excluded = set(excluded_donors)
                return {"status": "already_within_capacity", "proposals": []}

        options = {**self.kwargs["options"],
                   "defer_geometry_to_native_tier_dpl": True}
        evidence = {"trajectory": 0, "phase_index": 0, "phase": "seed",
                    "lane": "tns", "lane_score": 2.0}
        with patch("general_reassign.native_repair.CapacityCompensator", Solver), \
             patch("general_reassign.native_repair._capacity_ok", return_value=True), \
             patch("general_reassign.native_repair.plan_joint_rows",
                   side_effect=AssertionError("host row planner must be bypassed")):
            descriptor = build_descriptor(
                self.data, {"c0": "BUF_upper"}, {"c1"}, evidence,
                eligible=set(self.data["instances"]), protected=set(),
                suffixes=SUFFIX,
                capacity_fraction={"bottom": 1, "upper": 1},
                displacement_cap_um=50,
                capacity_options=self.kwargs["capacity_options"],
                options=options, baseline_endpoints={"e": -1.0},
                baseline_paths=[])
        self.assertEqual(Solver.excluded, {"c1"})
        self.assertTrue(descriptor["defer_geometry_to_native_tier_dpl"])
        self.assertNotIn("explicit_ordinary_plan", descriptor)
        native = descriptor["native_repair_evidence"]
        self.assertTrue(native["temporary_overlap_allowed_on_both_dies"])
        self.assertFalse(native["final_overlap_allowed"])
        self.assertEqual(native["hard_retained_B_cells"], ["c1"])

    def test_fixed_slots_survive_failure_and_restart_without_branching(self):
        state = {"binding": {"config": "x", "B": "y"}}
        with patch("general_reassign.native_repair.build_descriptor",
                   side_effect=fake_builder):
            first, _ = next_descriptor(self.pending, [], state, **self.kwargs)
            restored = copy.deepcopy(state)
            failed = {"candidate_id": first["candidate_id"],
                      "descriptor": first, "status": "failed",
                      "physical_passed": False, "timing_passed": False,
                      "failure_reason": "native failure"}
            second, _ = next_descriptor(self.pending, [failed], restored,
                                        **self.kwargs)
        self.assertEqual(restored["dispatch_count"], 2)
        self.assertEqual(restored["dispatched_ids"][0], first["candidate_id"])
        self.assertNotEqual(first["candidate_id"], second["candidate_id"])
        self.assertEqual(len(restored["slot_order"]), FIXED_ATTEMPTS)
        self.assertEqual([(row["trajectory"], row["phase"]) for row in
                          restored["slot_order"][:4]],
                         [(0, "seed"), (1, "seed"),
                          (0, "deletion"), (1, "deletion")])

    def test_deleted_cell_remains_retained_after_host_failure_and_restart(self):
        state = {"binding": {"config": "x", "B": "y"}}
        initialize_state(self.pending, state)
        # Resume at trajectory-0's deletion slot with a failed parent that
        # already retained c1 at B.  The next edit removes c0 as failure
        # support; both cells must remain excluded in the rebound descriptor.
        state["dispatch_count"] = 2
        failed_descriptor = {
            "candidate_id": "failed-parent", "family": "native_repair",
            "targets": {"c0": "BUF_upper", "c2": "BUF_upper"},
            "native_repair_evidence": {
                "trajectory": 0,
                "electrical_intent": {"c0": "BUF_upper", "c2": "BUF_upper"},
                "hard_retained_B_cells": ["c1"]}}
        failed = {"candidate_id": "failed-parent", "descriptor": failed_descriptor,
                  "status": "failed", "physical_passed": False,
                  "timing_passed": False,
                  "failure_evidence": {"blocking_target": "c0"}}
        with patch("general_reassign.native_repair.build_descriptor",
                   side_effect=fake_builder):
            rebound, _ = next_descriptor(self.pending, [failed], state,
                                         **self.kwargs)
        evidence = rebound["native_repair_evidence"]
        self.assertEqual(evidence["electrical_intent"], {"c2": "BUF_upper"})
        self.assertEqual(evidence["hard_retained_B_cells"], ["c0", "c1"])

    def test_search_interface_has_no_routed_or_evaluation_input(self):
        parameters = set(inspect.signature(next_descriptor).parameters)
        self.assertFalse(parameters & {"routed_metrics", "evaluation_manifest",
                                       "historical_candidates", "design_name"})

    def test_donor_expanded_map_cannot_hide_used_intent_from_fallback(self):
        prior = {"candidate_id": "prior", "status": "complete",
                 "descriptor": {
                     "targets": {"c0": "BUF_upper", "c5": "BUF_upper"},
                     "explicit_ordinary_plan": {"identity": "plan0"},
                     "native_repair_evidence": {
                         "electrical_intent": {"c0": "BUF_upper"},
                         "capacity_donors": ["c5"],
                         "hard_retained_B_cells": []}}}
        state = {"descriptors": {}, "fallbacks": [
            {"source_candidate_id": "same-intent",
             "targets": {"c0": "BUF_upper"}},
            {"source_candidate_id": "new-intent",
             "targets": {"c1": "BUF_upper"}}]}
        used = _used_signatures([prior], state)
        intent, source = _fallback(state, used["intents"], self.data, SUFFIX)
        self.assertEqual(source["source_candidate_id"], "new-intent")
        self.assertEqual(intent, {"c1": "BUF_upper"})


if __name__ == "__main__":
    unittest.main()
