import unittest

from general_reassign.response_union import (analyze_response_unions,
                                             electrical_intent, _component_tokens,
                                             _lineage)


def parent(name, changed_endpoint, gain=0.2, *, policy="grt_a"):
    baseline = {f"e{index}": -1.0 for index in range(1, 7)}
    measured = dict(baseline)
    measured[changed_endpoint] += gain
    return {
        "candidate_id": name,
        "policy": policy,
        "canonical_solution_fingerprint": "physical_" + name,
        "descriptor": {"candidate_id": name, "family": "fixture",
                       "targets": {"cell_" + name: "X_upper"}},
        "metrics": {"setup_tns_ns": sum(min(0.0, value)
                                           for value in measured.values()),
                    "setup_wns_ns": min(measured.values())},
        "endpoints": measured,
    }


class ResponseUnionTest(unittest.TestCase):
    def setUp(self):
        self.baseline_endpoints = {f"e{index}": -1.0 for index in range(1, 7)}
        self.baseline_metrics = {"setup_tns_ns": -6.0, "setup_wns_ns": -1.0}
        self.options = {"max_endpoint_keys": 64, "max_parents": 16,
                        "subset_state_cap": 32768, "max_targets": 64,
                        "gate_min_arity": 3,
                        "gate_min_predicted_gain_percent": 5.0,
                        "max_parent_regression_percent": 1.0,
                        "min_parent_win_loss_ratio": 2.0,
                        "tradeoff_recovery_min_predicted_gain_percent": 1.0}

    def test_complementary_triple_admits_feature_selected_union(self):
        parents = [parent("a", "e1"), parent("b", "e2"),
                   parent("c", "e3"), parent("d", "e4")]
        slots, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics, parents, self.options)
        self.assertTrue(report["response_union_admissible"])
        self.assertGreaterEqual(report["compatible_nondegrading_counts"]["3"], 1)
        self.assertEqual(len(slots), 8)
        self.assertTrue(slots[0]["available"])
        self.assertEqual(slots[0]["arity"], 3)
        self.assertFalse(report["uses_design_name"])
        self.assertFalse(report["uses_routed_metrics"])

    def test_fixed_slots_cover_three_four_six_and_eight_groups(self):
        # Nine distinct parents leave at least two different arity-eight
        # subsets, so both fixed scale-eight slots can be populated without
        # reusing one physical aggregate.
        baseline_endpoints = {f"e{index}": -1.0 for index in range(1, 10)}
        baseline_metrics = {"setup_tns_ns": -9.0, "setup_wns_ns": -1.0}
        parents = []
        for index in range(1, 10):
            measured = dict(baseline_endpoints)
            measured[f"e{index}"] += 0.2
            parents.append({
                "candidate_id": f"p{index}", "policy": "grt_fixture",
                "canonical_solution_fingerprint": f"physical_p{index}",
                "descriptor": {"candidate_id": f"p{index}",
                    "family": "fixture",
                    "targets": {f"cell_p{index}": "X_upper"}},
                "metrics": {"setup_tns_ns": -8.8, "setup_wns_ns": -1.0},
                "endpoints": measured,
            })
        slots, report = analyze_response_unions(
            baseline_endpoints, baseline_metrics, parents, self.options)
        self.assertEqual([row["arity"] for row in slots],
                         [3, 3, 4, 4, 6, 6, 8, 8])
        self.assertTrue(all(row["available"] for row in slots))
        self.assertTrue(report["response_union_admissible"])

    def test_overlapping_physical_blocks_do_not_form_a_union(self):
        left, right, third = (parent("a", "e1"), parent("b", "e2"),
                              parent("c", "e3"))
        right["descriptor"]["targets"] = dict(left["descriptor"]["targets"])
        _, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics,
            [left, right, third], self.options)
        self.assertFalse(report["response_union_admissible"])
        self.assertEqual(report["compatible_nondegrading_counts"]["3"], 0)

    def test_small_same_stage_response_falls_back(self):
        parents = [parent("a", "e1", 0.01), parent("b", "e2", 0.01),
                   parent("c", "e3", 0.01), parent("d", "e4", 0.01)]
        _, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics, parents, self.options)
        self.assertFalse(report["response_union_admissible"])
        self.assertLess(report["best_gate_predicted_gain_percent"], 5.0)

    def test_bounded_tradeoff_can_recover_with_three_independent_groups(self):
        tradeoff = parent("a", "e1", 0.12)
        tradeoff["endpoints"]["e2"] -= 0.005
        tradeoff["metrics"] = {"setup_tns_ns": -5.885,
                               "setup_wns_ns": -1.005}
        complement = parent("b", "e2", 0.02)
        for key in ("e3", "e4", "e5", "e6"):
            complement["endpoints"][key] += 0.001
        complement["metrics"] = {"setup_tns_ns": -5.976,
                                 "setup_wns_ns": -1.0}
        third = parent("c", "e3", 0.01)
        slots, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics,
            [tradeoff, complement, third], self.options)
        self.assertTrue(report["response_union_admissible"])
        self.assertTrue(report["tradeoff_recovery_gate_used"])
        self.assertEqual(report["bounded_parent_response_classes"]["tns_tradeoff"], 1)
        self.assertTrue(any(slot["available"] and "a" in slot["parent_ids"]
                            for slot in slots))

    def test_complete_native_collateral_footprint_blocks_false_union(self):
        first, second, third = (parent("a", "e1"), parent("b", "e2"),
                                parent("c", "e3"))
        first["ordinary_footprint"] = ["collateral_shared"]
        second["ordinary_footprint"] = ["collateral_shared"]
        _, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics,
            [first, second, third], self.options)
        self.assertFalse(report["response_union_admissible"])
        self.assertEqual(report["compatible_nondegrading_counts"]["3"], 0)

    def test_tradeoff_remains_available_when_strict_pool_exceeds_parent_cap(self):
        strict = [parent(f"s{index}", "e1", 0.2)
                  for index in range(20)]
        tradeoff = parent("tradeoff", "e2", 0.12)
        tradeoff["endpoints"]["e3"] -= 0.005
        tradeoff["metrics"] = {"setup_tns_ns": -5.885,
                               "setup_wns_ns": -1.005}
        _, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics,
            strict + [tradeoff], self.options)
        self.assertEqual(report["bounded_distinct_positive_parent_count"], 16)
        self.assertEqual(report["bounded_parent_response_classes"][
            "tns_tradeoff"], 1)

    def test_wns_winning_tns_tradeoff_respects_one_percent_loss_cap(self):
        baseline = {"e1": -1.2, "e2": -0.1, "e3": -0.1}
        base_metrics = {"setup_tns_ns": -1.4, "setup_wns_ns": -1.2}

        def candidate(name, e2_slack):
            endpoints = {**baseline, "e1": -1.1, "e2": e2_slack}
            return {"candidate_id": name, "policy": "grt_fixture",
                    "descriptor": {"targets": {name: "X_upper"}},
                    "metrics": {"setup_tns_ns": sum(endpoints.values()),
                                "setup_wns_ns": min(endpoints.values())},
                    "endpoints": endpoints}

        _, report = analyze_response_unions(
            baseline, base_metrics,
            [candidate("bounded", -0.21), candidate("unbounded", -0.32)],
            self.options)
        self.assertEqual(report["bounded_parent_response_classes"][
            "wns_tradeoff"], 1)
        self.assertEqual(report["rejected_parent_count"], 1)

    def test_endpoint_set_mismatch_is_rejected_not_filled_with_zero(self):
        bad = parent("bad", "e1")
        del bad["endpoints"]["e6"]
        _, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics, [bad], self.options)
        self.assertEqual(report["rejected_parent_count"], 1)
        self.assertEqual(report["bounded_distinct_positive_parent_count"], 0)

    def test_paired_donors_and_masks_survive_union_adaptation(self):
        first = parent("a", "e1")
        first["descriptor"]["targets"].update({"donor": "D_upper"})
        first["descriptor"]["paired_interaction_evidence"] = {
            "capacity_donors": ["donor"],
            "disabled_block_cells": ["disabled"],
            "retained_context_cells": ["retained"],
        }
        self.assertNotIn("donor", electrical_intent(first["descriptor"]))
        slots, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics,
            [first, parent("b", "e2"), parent("c", "e3")], self.options)
        self.assertTrue(report["response_union_admissible"])
        triple = next(slot for slot in slots
                      if slot["available"] and slot["arity"] == 3)
        self.assertNotIn("donor", triple["intent"])
        self.assertTrue({"disabled", "retained"} <= set(triple["retained"]))

    def test_parent_footprint_cannot_overlap_another_parent_retain_mask(self):
        first = parent("a", "e1")
        first["descriptor"]["targets"]["shared_donor"] = "D_upper"
        first["descriptor"]["paired_interaction_evidence"] = {
            "capacity_donors": ["shared_donor"]}
        second = parent("b", "e2")
        second["descriptor"]["paired_interaction_evidence"] = {
            "retained_context_cells": ["shared_donor"]}
        _, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics,
            [first, second, parent("c", "e3")], self.options)
        self.assertFalse(report["response_union_admissible"])
        self.assertEqual(report["compatible_nondegrading_counts"]["3"], 0)

    def test_continuation_lineage_and_component_tokens_are_canonical(self):
        descriptor = {"candidate_id": "continuation",
            "paired_interaction_evidence": {
                "parent_candidate_id": "parent_a",
                "base_parent_candidate_id": "parent_a",
                "added_parent_candidate_id": "parent_b",
                "physical_net": "net_a",
                "nested": [{"physical_nets": ["net_a", "net_b"]}]}}
        self.assertEqual(_lineage(descriptor),
                         {"continuation", "parent_a", "parent_b"})
        tokens = _component_tokens(descriptor)
        self.assertIn(("net", "net_a"), tokens)
        self.assertIn(("net", "net_b"), tokens)

    def test_hbt_connected_incident_nets_conflict(self):
        data = {
            "nets": {
                "n_top": {"pins": [{"kind": "I", "name": "cell_a"}]},
                "n_bot": {"pins": [{"kind": "I", "name": "cell_b"}]},
                "n_c": {"pins": [{"kind": "I", "name": "cell_c"}]},
            },
            "hbt_pins": {"hbt": {"TOP": {"net": "n_top"},
                                    "BOT": {"net": "n_bot"}}},
        }
        first, second, third = (parent("a", "e1"), parent("b", "e2"),
                                parent("c", "e3"))
        first["descriptor"]["targets"] = {"cell_a": "X_upper"}
        second["descriptor"]["targets"] = {"cell_b": "X_upper"}
        third["descriptor"]["targets"] = {"cell_c": "X_upper"}
        _, report = analyze_response_unions(
            self.baseline_endpoints, self.baseline_metrics,
            [first, second, third], self.options, data=data)
        self.assertFalse(report["response_union_admissible"])
        self.assertEqual(report["compatible_nondegrading_counts"]["3"], 0)


if __name__ == "__main__":
    unittest.main()
