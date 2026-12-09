import unittest
from unittest.mock import patch

from general_reassign.paired_interaction import (
    certify_interaction_descriptors, choose_continuation,
    complete_triplet_schedule, endpoint_contrasts,
    generate_interaction_descriptors, next_interaction_descriptor)
from general_reassign.search_policy import (expand_capacity_descriptors,
                                             merge_equivalent_descriptors)


SUFFIXES = {"upper": "_upper", "bottom": "_bottom"}


def fixture():
    masters = {}
    instances = {}
    for stem in "abcd":
        for tier in SUFFIXES:
            masters[f"{stem}_{tier}"] = {"width": 1, "height": 1}
        instances[stem] = {"name": stem, "master": f"{stem}_upper",
                           "xy": [len(instances), 0],
                           "box": [len(instances), 0, len(instances) + 1, 1]}
    return {"dbu": 1, "core": [0, 0, 100, 10], "instances": instances,
            "masters": masters, "nets": {}, "hbt_pins": {}}


def tight_capacity_fixture():
    masters = {f"x_{tier}": {"width": 1, "height": 1}
               for tier in SUFFIXES}
    instances = {}
    for index, name in enumerate("abcd"):
        side = "upper" if name in "ac" else "bottom"
        instances[name] = {"name": name, "master": f"x_{side}",
                           "xy": [index, 0], "box": [index, 0, index + 1, 1]}
    return {"dbu": 1, "core": [0, 0, 4, 1], "instances": instances,
            "masters": masters, "nets": {}, "hbt_pins": {}}


def member(pair, rank, name, *, phase="triplet", base=None, responses=()):
    evidence = {"phase": phase, "pair_id": pair, "pair_rank": rank,
                "member": name, "response_endpoints": list(responses)}
    if base is not None:
        evidence["base_pair_id"] = base
    return {"candidate_id": f"{pair}_{name}_{phase}",
            "family": "paired_interaction_search", "targets": {pair: name},
            "paired_interaction_evidence": evidence}


class PairedInteractionTests(unittest.TestCase):
    def test_fresh_paths_generate_disjoint_triplets(self):
        data = fixture()
        paths = [{"mode": "max", "endpoint": "ep", "path_rank": 0,
                  "cells": ["a", "b", "c", "d"],
                  "arcs": [{"instance": name, "delay_ns": .1}
                           for name in "abcd"]}]
        with patch("general_reassign.paired_interaction.component_groups",
                   return_value=[]):
            result = generate_interaction_descriptors(
                data, paths, {"ep": -1.}, eligible=set("abcd"), protected=set(),
                suffixes=SUFFIXES,
                options={"max_blocks": 8, "max_pairs": 2,
                         "max_block_cells": 3, "continuation_pool_cap": 4,
                         "max_targets": 12})
        schedule = complete_triplet_schedule(result["descriptors"], 2)
        self.assertEqual([row["paired_interaction_evidence"]["member"]
                          for row in schedule], ["A", "B", "AB", "A", "B", "AB"])
        for descriptor in schedule:
            evidence = descriptor["paired_interaction_evidence"]
            self.assertFalse(set(evidence["block_a"]["cells"])
                             & set(evidence["block_b"]["cells"]))
        continuations = result["descriptors"][result["triplet_descriptors"]:]
        self.assertTrue(continuations)
        for descriptor in continuations:
            evidence = descriptor["paired_interaction_evidence"]
            all_experiment_cells = (set(evidence["block_a"]["cells"])
                                    | set(evidence["block_b"]["cells"]))
            self.assertEqual(set(evidence["disabled_block_cells"]),
                             all_experiment_cells - set(descriptor["targets"]))

    def test_regressing_singleton_cannot_suppress_union_and_cap_is_eight(self):
        pending = [member(pair, rank, name) for rank, pair in enumerate(("p0", "p1"))
                   for name in ("A", "B", "AB")]
        continuations = [member(f"c{i}", i, "A", phase="continuation", base="p0",
                                responses=(f"e{i}",)) for i in range(3)]
        for index, descriptor in enumerate(continuations):
            descriptor["paired_interaction_evidence"].update({
                "base_member": "AB", "added_pair_id": "p1",
                "added_member": ("A", "B", "AB")[index]})
        pending += continuations
        records, state = [], {}
        chosen = []
        tables = {}
        baseline = {f"e{i}": -1. for i in range(3)}
        for _ in range(8):
            descriptor, _ = next_interaction_descriptor(
                pending, records, state, endpoint_tables=tables,
                baseline=baseline, pair_count=2, continuation_cap=2)
            self.assertIsNotNone(descriptor)
            chosen.append(descriptor)
            record = {"candidate_id": descriptor["candidate_id"],
                      "descriptor": descriptor, "status": "complete",
                      "metrics": {"setup_tns_ns": -100., "setup_wns_ns": -10.}}
            records.append(record)
            tables[descriptor["candidate_id"]] = dict(baseline)
        self.assertEqual([row["paired_interaction_evidence"]["member"]
                          for row in chosen[:3]], ["A", "B", "AB"])
        self.assertEqual(len(state["continuation_selected"]), 2)
        descriptor, event = next_interaction_descriptor(
            pending, records, state, endpoint_tables=tables, baseline=baseline)
        self.assertIsNone(descriptor)
        self.assertEqual(event["reason"], "continuation_cap_reached")

    def test_endpoint_interaction_requires_complete_triplet(self):
        descriptors = [member("p", 0, name) for name in ("A", "B", "AB")]
        records = [{"candidate_id": row["candidate_id"], "descriptor": row,
                    "status": "complete"} for row in descriptors]
        baseline = {"e": -1.}
        tables = {descriptors[0]["candidate_id"]: {"e": -.8},
                  descriptors[1]["candidate_id"]: {"e": -.9}}
        self.assertFalse(endpoint_contrasts(records, tables, baseline)[0]["complete"])
        tables[descriptors[2]["candidate_id"]] = {"e": -.5}
        row = endpoint_contrasts(records, tables, baseline)[0]
        self.assertTrue(row["complete"])
        self.assertAlmostEqual(row["interaction_max_ns"], -.5 - (-.8) - (-.9) - 1.)
        tables[descriptors[2]["candidate_id"]] = {"other": -.5}
        self.assertFalse(endpoint_contrasts(records, tables, baseline)[0]["complete"])

    def test_composed_response_selects_nonregressing_member_union(self):
        triplets = [member(pair, rank, name)
                    for rank, pair in enumerate(("p0", "p1"))
                    for name in ("A", "B", "AB")]
        records = [{"candidate_id": row["candidate_id"], "descriptor": row,
                    "status": "complete"} for row in triplets]
        baseline = {"e0": -1.0, "e1": -0.5, "e2": 0.1}
        tables = {row["candidate_id"]: dict(baseline) for row in triplets}
        tables["p0_AB_triplet"] = {"e0": -0.7, "e1": -0.45, "e2": 0.1}
        tables["p1_A_triplet"] = {"e0": -0.9, "e1": -0.2, "e2": 0.1}
        tables["p1_B_triplet"] = {"e0": -1.4, "e1": -0.8, "e2": 0.1}

        def continuation(cid, added_member):
            row = member(cid, 0, "A", phase="continuation", base="p0")
            row["candidate_id"] = cid
            row["paired_interaction_evidence"].update({
                "base_member": "AB", "added_pair_id": "p1",
                "added_member": added_member})
            return row

        good = continuation("good", "A")
        bad = continuation("bad", "B")
        chosen, event = choose_continuation(
            [bad, good], records, tables, baseline)
        self.assertEqual(chosen["candidate_id"], "good")
        self.assertEqual(event["reason"], "measured_composed_endpoint_response")
        self.assertEqual(event["base_parent_candidate_id"], "p0_AB_triplet")
        self.assertEqual(event["added_parent_candidate_id"], "p1_A_triplet")
        self.assertGreater(event["projected_metrics"]["setup_tns_gain_fraction"], 0)
        self.assertGreater(event["projected_metrics"]["setup_wns_gain_fraction"], 0)

    def test_composition_retains_one_sided_fallback_after_triplet_host_failure(self):
        measured = member("p1", 1, "A")
        record = {"candidate_id": measured["candidate_id"],
                  "descriptor": measured, "status": "complete"}
        continuation = member("next", 0, "A", phase="continuation", base="p0",
                              responses=("e",))
        continuation["paired_interaction_evidence"].update({
            "base_member": "AB", "added_pair_id": "p1", "added_member": "A"})
        baseline = {"e": -1.0}
        tables = {measured["candidate_id"]: {"e": -0.8}}
        chosen, event = choose_continuation(
            [continuation], [record], tables, baseline)
        self.assertEqual(chosen["candidate_id"], continuation["candidate_id"])
        self.assertEqual(event["reason"], "measured_unhelped_endpoint_debt")
        self.assertEqual(event["parent_candidate_id"], measured["candidate_id"])

    def test_complete_primary_triplets_block_one_sided_backup_fallback(self):
        triplets = [member(pair, rank, name)
                    for rank, pair in enumerate(("p0", "p1"))
                    for name in ("A", "B", "AB")]
        records = [{"candidate_id": row["candidate_id"], "descriptor": row,
                    "status": "complete"} for row in triplets]
        baseline = {"e": -1.0}
        tables = {row["candidate_id"]: {"e": -0.8} for row in triplets}
        backup = member("next", 0, "A", phase="continuation", base="p0",
                        responses=("e",))
        backup["paired_interaction_evidence"].update({
            "base_member": "AB", "added_pair_id": "backup",
            "added_member": "A"})
        chosen, event = choose_continuation(
            [backup], records, tables, baseline)
        self.assertIsNone(chosen)
        self.assertEqual(event["reason"],
                         "no_supported_complete_response_composition")

    def test_identical_target_maps_do_not_merge_distinct_masks(self):
        left = member("p0", 0, "A")
        right = member("p1", 1, "A")
        right["targets"] = dict(left["targets"])
        self.assertEqual(len(merge_equivalent_descriptors([left, right])), 2)

    def test_host_failure_member_still_reserves_matching_ab(self):
        seeds = [member("p", 0, name) for name in ("A", "B", "AB")]
        seeds[0]["targets"] = {"a": "a_bottom"}
        seeds[1]["targets"] = {"b": "b_bottom"}
        seeds[2]["targets"] = {"a": "a_bottom", "b": "b_bottom"}
        for seed in seeds:
            seed["paired_interaction_evidence"].update({
                "disabled_block_cells": [], "retained_context_cells": [],
                "block_a": {"targets": {}}, "block_b": {"targets": {}}})

        def planner(_data, targets, **_kwargs):
            if set(targets) == {"a"}:
                return {"status": "bounded_exhaustion", "plans": [],
                        "states": 1, "states_charged": 1}
            placements = {name: {"master": master, "xy": [index, 0],
                                  "orient": "R0"}
                          for index, (name, master) in enumerate(targets.items())}
            return {"status": "solutions", "mode": "targets_only",
                    "states": 1, "states_charged": 1, "plans": [{
                        "placements": placements, "ordinary_repair": [],
                        "repair_steps": []}]}

        options = {"max_targets": 12, "max_cells": 16, "state_cap": 32,
                   "descriptor_cap": 8, "max_collateral": 4, "max_rows": 12,
                   "max_slots": 8, "row_scan_cap": 128,
                   "state_cap_per_seed": 8, "helper_wall_seconds": 1,
                   "helper_cpu_seconds": 1, "helper_memory_mib": 128,
                   "search_radius_um": 50, "design_wall_seconds": 5}
        with patch("general_reassign.paired_interaction._capacity_ok", return_value=True), \
             patch("general_reassign.paired_interaction.plan_joint_rows",
                   side_effect=planner):
            result = certify_interaction_descriptors(
                fixture(), seeds, eligible=set("abcd"), protected=set(),
                suffixes=SUFFIXES,
                capacity_fraction={"upper": 1., "bottom": 1.},
                displacement_cap_um=50, options=options)
        schedule = complete_triplet_schedule(result["descriptors"], 1)
        self.assertEqual(len(schedule), 3)
        self.assertTrue(schedule[0].get("host_failure"))
        self.assertEqual(schedule[-1]["paired_interaction_evidence"]["member"], "AB")

    def test_capacity_donors_exclude_disabled_and_context_cells(self):
        seed = {"candidate_id": "x", "family": "paired_interaction_search",
                "targets": {"a": "a_bottom"}, "lane_score": 1,
                "paired_interaction_evidence": {
                    "disabled_block_cells": ["b"],
                    "retained_context_cells": ["c"]}}
        descriptors = {"eligible_cells": ["a", "b", "c"],
                       "descriptors": [seed]}
        solver = patch("general_reassign.search_policy.CapacityCompensator").start()
        self.addCleanup(patch.stopall)
        instance = solver.return_value
        instance.propose.return_value = {
            "status": "already_within_capacity", "states": 0, "proposals": []}
        expand_capacity_descriptors(
            fixture(), descriptors, {"max": {}},
            entry={"tier_master_suffixes": SUFFIXES,
                   "constraints": {"tier_capacity": {"upper": 1., "bottom": 1.},
                                   "ordinary_max_displacement_um": 50}},
            options={"beam_width": 2, "branch_width": 2, "max_donors": 2,
                     "variants_per_seed": 1}, cap=4)
        self.assertEqual(instance.propose.call_args.kwargs["excluded_donors"], {"b", "c"})

    def test_inactive_composition_blocks_cannot_be_capacity_donors(self):
        data = tight_capacity_fixture()
        seed = {"candidate_id": "aa", "family": "paired_interaction_search",
                "targets": {"a": "x_bottom", "c": "x_bottom"},
                "lane": "tns", "lane_score": 1,
                "rationale": "fixture A+A composition",
                "paired_interaction_evidence": {
                    "disabled_block_cells": ["b", "d"],
                    "retained_context_cells": []}}
        descriptors = {"eligible_cells": list("abcd"), "descriptors": [seed]}
        entry = {"tier_master_suffixes": SUFFIXES,
                 "constraints": {"tier_capacity": {"upper": .5, "bottom": .5},
                                 "ordinary_max_displacement_um": 50}}
        options = {"beam_width": 2, "branch_width": 2, "max_donors": 2,
                   "variants_per_seed": 1}
        blocked = expand_capacity_descriptors(
            data, descriptors, {"max": {}}, entry=entry,
            options=options, cap=4)
        self.assertEqual(blocked["capacity_expansion"]["seeds"][0]["status"],
                         "bounded_search_exhausted")
        self.assertEqual(blocked["descriptors"][0]["targets"], seed["targets"])
        self.assertEqual(blocked["capacity_expansion"]["seeds"][0][
            "retained_path_stages_excluded_from_donors"], ["b", "d"])

        unmasked = {**seed, "candidate_id": "unmasked",
                    "paired_interaction_evidence": {
                        "disabled_block_cells": [], "retained_context_cells": []}}
        expanded = expand_capacity_descriptors(
            data, {"eligible_cells": list("abcd"), "descriptors": [unmasked]},
            {"max": {}}, entry=entry, options=options, cap=4)
        self.assertEqual(expanded["capacity_expansion"]["seeds"][0]["status"],
                         "capacity_compensated")
        self.assertEqual(set(expanded["descriptors"][0]["targets"]), set("abcd"))


if __name__ == "__main__":
    unittest.main()
