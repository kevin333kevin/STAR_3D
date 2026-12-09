"""Focused invariants for endpoint-path joint tier coloring."""
import copy
import unittest

from general_reassign.endpoint_coloring import (
    _contexts, _domain, _filter_geometry_domains, _representative_paths)
from general_reassign.endpoint_coloring_helper import (
    _enrich_output, _solve_role, evaluate_context)


CURVE = [[0.0, 0.00], [1.0, 0.10], [2.0, 0.20]]


def output(stage, driver="d", receiver="r", path="p", endpoint="e"):
    return {
        "stage_id": stage, "path_id": path, "endpoint": endpoint,
        "driver": driver, "driver_tier": "bottom",
        "paired_driver_tier": "upper", "driver_movable": True,
        "native_output_load_ff": 1.0,
        "model_supported": True,
        "b_branches": [{"branch_key": [None, "combinational", "positive_unate"],
                        "curve": CURVE}],
        "paired_branches": [{"branch_key": [None, "combinational", "positive_unate"],
                             "curve": CURVE}],
        "hbt_caps_by_driver_tier": {"bottom": 0.1, "upper": 0.1},
        "receivers": [{"name": receiver, "before_tier": "bottom",
                       "after_tier": "upper", "before_cap_ff": 1.0,
                       "after_cap_ff": 1.0, "movable_in_context": True}],
    }


def context(outputs, paths, variables=("d", "r"), anchors=("d",), lane="wns"):
    paths = [{"complete_arc_occurrence_support": True, **row}
             for row in paths]
    return {
        "context": 0, "lane": lane, "outputs": outputs, "paths": paths,
        "anchors": list(anchors), "component_variable_sets": [list(variables)],
        "variables": [{"name": name, "path_debt_weight": 1.0,
                       "arc_weight": 1.0,
                       "unknown_incident_components": 0}
                      for name in variables],
    }


class EndpointColoringTest(unittest.TestCase):
    def test_deferred_dpl_domain_allows_occupied_destination_on_both_dies(self):
        data = {
            "dbu": 1000,
            "masters": {f"BUF_{tier}": {"width": 10, "height": 10,
                                      "site": "s"}
                        for tier in ("bottom", "upper")},
            "instances": {
                tier: {"name": tier, "master": f"BUF_{tier}",
                       "xy": [0, 0], "orient": "R0", "box": [0, 0, 10, 10],
                       "block": False, "sequential": False,
                       "dont_touch": False, "status": "PLACED"}
                for tier in ("bottom", "upper")},
            "rows": [{"name": "r", "site": "s", "box": [0, 0, 10, 10],
                      "origin": [0, 0], "spacing": 10, "orient": "R0",
                      "site_height": 10}],
        }
        contexts = [{"context": index, "variables": [{"name": tier}],
                     "anchors": [], "component_variable_sets": [],
                     "outputs": []}
                    for index, tier in enumerate(("bottom", "upper"))]
        diagnostics = _filter_geometry_domains(
            data, contexts, suffixes={"bottom": "_bottom",
                                      "upper": "_upper"},
            protected=set(), displacement_cap_um=0,
            options={"geometry_max_rows": 1, "geometry_max_slots": 1,
                     "row_scan_cap": 1})
        self.assertEqual([len(c["variables"]) for c in contexts], [1, 1])
        self.assertEqual([c["variables"][0]["bounded_geometry_domain_size"]
                          for c in contexts], [1, 1])
        self.assertTrue(all(d["temporary_overlap_allowed_on_both_dies"]
                            and not d["occupancy_gate_applied"]
                            for d in diagnostics))
        data["rows"][0]["site"] = "incompatible"
        _filter_geometry_domains(
            data, contexts, suffixes={"bottom": "_bottom",
                                      "upper": "_upper"},
            protected=set(), displacement_cap_um=0,
            options={"geometry_max_rows": 1, "geometry_max_slots": 1,
                     "row_scan_cap": 1})
        self.assertEqual([len(c["variables"]) for c in contexts], [0, 0])

    def test_delay_driver_reserve_keeps_deep_alternative_path(self):
        domain = {
            "paths": [
                {"path_id": "p0", "endpoint": "e0", "group": "g",
                 "baseline_slack_ns": -0.20, "stage_ids": ["s0"],
                 "complete_arc_occurrence_support": True},
                {"path_id": "p1", "endpoint": "e1", "group": "g",
                 "baseline_slack_ns": -0.10, "stage_ids": ["s1"],
                 "complete_arc_occurrence_support": True}],
            "outputs": [
                {"stage_id": "s0", "group_key": "g0", "driver": "a",
                 "driver_movable": True, "path_debt_ns": 1.0,
                 "native_cell_increment_ns": 0.01,
                 "native_output_load_ff": 1.0,
                 "receivers": [{"name": "crowd", "movable": True}]},
                {"stage_id": "s1", "group_key": "g1", "driver": "deep",
                 "driver_movable": True, "path_debt_ns": 0.1,
                 "native_cell_increment_ns": 0.20,
                 "native_output_load_ff": 1.0, "receivers": []}],
            "groups_by_name": {},
        }
        limits = {"endpoints_per_context": 2, "paths_per_context": 2,
                  "arcs_per_context": 2, "variables_per_context": 2,
                  "core_arc_reserve": 1, "core_variable_reserve": 1,
                  "core_driver_reserve": 1, "delay_driver_reserve": 1,
                  "anchors_per_context": 1}
        selected = _contexts(domain, limits)[0]
        self.assertEqual({row["name"] for row in selected["variables"]},
                         {"a", "deep"})
        self.assertTrue(next(row for row in selected["outputs"]
                             if row["driver"] == "deep")["driver_movable"])
        without_reserve = _contexts(domain, {**limits,
                                              "delay_driver_reserve": 0})[0]
        self.assertNotIn("deep", {row["name"]
                                  for row in without_reserve["variables"]})

    def test_representative_path_small_caps_are_exact(self):
        paths = [{"mode": "max", "endpoint": f"e{index}",
                  "slack_ns": -1.0 + index / 10,
                  "group": f"g{index % 2}",
                  "startpoint_description": f"s{index}", "points": []}
                 for index in range(8)]
        slacks = {row["endpoint"]: row["slack_ns"] for row in paths}
        for cap in (1, 2, 3):
            selected, counts = _representative_paths(paths, slacks, cap)
            self.assertEqual(len(selected), cap)
            self.assertEqual(counts["selected_paths"], cap)

    def test_missing_load_occurrence_makes_path_incomplete(self):
        masters = {
            f"BUF_{side}": {"pins": {"A": {"io": "INPUT"},
                                      "Y": {"io": "OUTPUT"}}}
            for side in ("bottom", "upper")}
        def instance(name):
            return {"name": name, "master": "BUF_bottom",
                    "sequential": False, "block": False,
                    "dont_touch": False}
        def pin(name, pin_name, io):
            return {"kind": "I", "name": name, "pin": pin_name, "io": io}
        data = {
            "instances": {name: instance(name) for name in ("g", "b", "r")},
            "masters": masters,
            "nets": {
                "ng": {"name": "ng", "sigtype": "SIGNAL",
                       "pins": [pin("g", "Y", "OUTPUT"),
                                pin("b", "A", "INPUT")]},
                "nb": {"name": "nb", "sigtype": "SIGNAL",
                       "pins": [pin("b", "Y", "OUTPUT"),
                                pin("r", "A", "INPUT")]},
            },
            "hbt_pins": {}, "rows": [],
        }
        points = [
            {"pin": "g/A", "slew_ns": .1, "load_ff": .2,
             "polarity": "rise", "delay_ns": .01},
            {"pin": "g/Y", "slew_ns": .1, "load_ff": .2,
             "polarity": "rise", "delay_ns": .01},
            {"pin": "b/A", "slew_ns": .1, "load_ff": .2,
             "polarity": "rise", "delay_ns": .01},
            {"pin": "b/Y", "slew_ns": .1, "load_ff": None,
             "polarity": "rise", "delay_ns": .01},
        ]
        limits = {"max_inventory_instances": 10, "max_rows": 10,
                  "max_nets": 10, "max_net_pins": 20,
                  "max_endpoint_table": 10, "max_input_paths": 10,
                  "max_component_groups": 10,
                  "max_component_terminals_total": 20,
                  "component_terminal_cap": 20,
                  "max_representative_paths": 8, "max_path_stages": 8}
        result = _domain(data, [{"mode": "max", "endpoint": "e",
            "slack_ns": -.2, "points": points}], {"e": -.2},
            suffixes={"bottom": "_bottom", "upper": "_upper"},
            eligible=set(data["instances"]), protected=set(), limits=limits)
        self.assertEqual(len(result["paths"]), 1)
        path = result["paths"][0]
        self.assertEqual(path["ordinary_arc_occurrences"], 2)
        self.assertEqual(path["modeled_ordinary_arc_occurrences"], 1)
        self.assertFalse(path["complete_arc_occurrence_support"])

    def test_joint_absolute_tiers_distinguish_cut_from_moving_both(self):
        ctx = context([output("s")], [{"path_id": "p", "endpoint": "e",
            "baseline_slack_ns": -0.20, "stage_ids": ["s"]}])
        receiver_only = evaluate_context(ctx, {"r"})
        both = evaluate_context(ctx, {"d", "r"})
        self.assertLess(receiver_only["worst_debt_ns"], both["worst_debt_ns"])
        self.assertAlmostEqual(both["total_relief_ns"], 0.0)

    def test_duplicate_paths_do_not_multiply_endpoint_debt(self):
        paths = [{"path_id": name, "endpoint": "e",
                  "baseline_slack_ns": -0.20, "stage_ids": ["s"]}
                 for name in ("p0", "p1")]
        ctx = context([output("s")], paths)
        result = evaluate_context(ctx, set())
        self.assertAlmostEqual(result["total_debt_ns"], 0.20)
        self.assertEqual(result["endpoints"][0]["represented_paths"], 2)

    def test_held_and_joint_share_declared_bounded_grants(self):
        ctx = context([output("s")], [{"path_id": "p", "endpoint": "e",
            "baseline_slack_ns": -0.20, "stage_ids": ["s"]}])
        limits = {"states_per_role": 8, "beam_width": 4,
                  "children_per_state": 4, "max_moves": 4,
                  "retained_states": 4}
        held = _solve_role(ctx, "held_anchor", limits)
        joint = _solve_role(ctx, "joint_release", limits)
        self.assertLessEqual(held["states_charged"], 8)
        self.assertLessEqual(joint["states_charged"], 8)
        self.assertEqual(held["anchors_held"], ["d"])
        self.assertEqual(joint["anchors_held"], [])
        self.assertTrue(set(joint["best_map"]) & {"d"})

    def test_conditional_catalogue_mismatch_is_unknown(self):
        raw = output("s")
        raw.pop("model_supported")
        raw.pop("b_branches")
        raw.pop("paired_branches")
        raw.pop("hbt_caps_by_driver_tier")
        raw.update({"b_arc_query_id": "b", "paired_arc_query_id": "p",
                    "hbt_cap_query_ids": {"bottom": "hb", "upper": "hu"},
                    "required_hbt_tiers": ["bottom", "upper"]})
        receiver = raw["receivers"][0]
        receiver.update({"before_cap_query_id": "cb",
                         "after_cap_query_id": "ca"})
        models = {"arcs": {
            "b": {"supported": True, "branches": [{
                "branch_key": [None, "combinational", "positive_unate"],
                "curve": CURVE}]},
            "p": {"supported": True, "branches": [{
                "branch_key": ["A", "combinational", "positive_unate"],
                "curve": CURVE}]}},
            "caps": {"hb": .1, "hu": .1, "cb": 1., "ca": 1.}}
        enriched = _enrich_output(raw, models)
        self.assertFalse(enriched["model_supported"])
        self.assertIn("catalogue mismatch", enriched["unknown_reason"])

    def test_unsupported_arc_is_zero_only_when_complete_component_unchanged(self):
        unsupported = output("s")
        unsupported.update({"model_supported": False,
                            "unknown_reason": "missing table"})
        ctx = context([unsupported], [{"path_id": "p", "endpoint": "e",
            "baseline_slack_ns": -0.20, "stage_ids": ["s"]}])
        unchanged = evaluate_context(ctx, set())
        changed = evaluate_context(ctx, {"r"})
        self.assertEqual(unchanged["unknown_count"], 0)
        self.assertTrue(unchanged["paths"][0]["model_supported"])
        self.assertFalse(changed["paths"][0]["model_supported"])

    def test_out_of_table_b_load_does_not_poison_unchanged_stage(self):
        changed_stage = output("changed", driver="d0", receiver="r0")
        retained_stage = output("retained", driver="d1", receiver="r1")
        retained_stage["native_output_load_ff"] = 3.0  # table ends at 2 fF
        ctx = context([changed_stage, retained_stage], [{
            "path_id": "p", "endpoint": "e", "baseline_slack_ns": -0.20,
            "stage_ids": ["changed", "retained"]}],
            variables=("d0", "r0", "d1", "r1"))
        supported = evaluate_context(ctx, {"r0"})
        self.assertTrue(supported["paths"][0]["model_supported"])
        self.assertEqual(supported["unknown_count"], 0)
        self.assertTrue(next(row for row in supported["stage_results"]
                             if row["stage_id"] == "retained")[
                                 "unchanged_component_at_B"])
        unknown = evaluate_context(ctx, {"r0", "r1"})
        self.assertFalse(unknown["paths"][0]["model_supported"])
        self.assertGreater(unknown["unknown_count"], 0)

    def test_external_move_cannot_use_unchanged_component_shortcut(self):
        ctx = context([output("s")], [{"path_id": "p", "endpoint": "e",
            "baseline_slack_ns": -0.20, "stage_ids": ["s"]}])
        with self.assertRaisesRegex(ValueError, "outside the declared context"):
            evaluate_context(ctx, {"external_donor"})

    def test_off_path_receiver_move_keeps_complete_output_affected(self):
        stage = output("s")
        stage["receivers"].append({
            "name": "off_path", "before_tier": "bottom",
            "after_tier": "upper", "before_cap_ff": 0.25,
            "after_cap_ff": 0.25, "movable_in_context": True})
        ctx = context([stage], [{"path_id": "p", "endpoint": "e",
            "baseline_slack_ns": -0.20, "stage_ids": ["s"]}],
            variables=("d", "r", "off_path"))
        result = evaluate_context(ctx, {"off_path"})
        self.assertFalse(result["stage_results"][0].get(
            "unchanged_component_at_B", False))
        self.assertTrue(result["stage_results"][0]["supported"])
        self.assertNotEqual(result["stage_results"][0][
            "conditional_delay_delta_ns"], 0.0)

    def test_unknown_worst_alternative_cannot_create_endpoint_relief(self):
        supported = output("s0", receiver="r0", path="p0")
        unsupported = output("s1", receiver="r1", path="p1")
        unsupported.update({"model_supported": False,
                            "unknown_reason": "missing table"})
        ctx = context([supported, unsupported], [
            {"path_id": "p0", "endpoint": "e",
             "baseline_slack_ns": -0.05, "stage_ids": ["s0"]},
            {"path_id": "p1", "endpoint": "e",
             "baseline_slack_ns": -0.20, "stage_ids": ["s1"]},
        ], variables=("d", "r0", "r1"))
        result = evaluate_context(ctx, {"r1"})
        self.assertAlmostEqual(result["endpoints"][0][
            "hypothetical_worst_slack_ns"], -0.20)
        self.assertAlmostEqual(result["total_relief_ns"], 0.0)
        self.assertEqual(result["unknown_count"], 1)

    def test_incomplete_path_never_claims_modeled_relief(self):
        ctx = context([output("s")], [{
            "path_id": "p", "endpoint": "e", "baseline_slack_ns": -0.20,
            "stage_ids": ["s"], "complete_arc_occurrence_support": False}])
        result = evaluate_context(ctx, {"r"})
        self.assertFalse(result["paths"][0]["model_supported"])
        self.assertAlmostEqual(result["total_relief_ns"], 0.0)

    def test_low_rank_anchor_is_reserved_in_joint_search(self):
        names = tuple(f"a{index:02d}" for index in range(17))
        anchor = names[-1]
        variables = [{"name": name,
                      "path_debt_weight": 100.0 - index,
                      "arc_weight": 1.0,
                      "unknown_incident_components": 0}
                     for index, name in enumerate(names)]
        ctx = context([], [], variables=names, anchors=(anchor,))
        ctx["variables"] = variables
        ctx["component_variable_sets"] = []
        limits = {"states_per_role": 32, "beam_width": 4,
                  "children_per_state": 16, "max_moves": 4,
                  "retained_states": 8}
        joint = _solve_role(ctx, "joint_release", limits)
        self.assertTrue(joint["alternatives"])
        self.assertTrue(all(anchor in row["map"]
                            for row in joint["alternatives"]))

    def test_unrepresented_endpoint_worst_path_is_a_baseline_guard(self):
        ctx = context([output("s")], [{
            "path_id": "p", "endpoint": "e", "baseline_slack_ns": -0.05,
            "endpoint_baseline_slack_ns": -0.20, "stage_ids": ["s"]}])
        result = evaluate_context(ctx, {"r"})
        self.assertAlmostEqual(result["endpoints"][0][
            "hypothetical_worst_slack_ns"], -0.20)
        self.assertFalse(result["endpoints"][0][
            "endpoint_baseline_path_present"])
        self.assertAlmostEqual(result["total_relief_ns"], 0.0)

    def test_report_rounding_does_not_hide_represented_worst_path(self):
        ctx = context([output("s")], [{
            "path_id": "p", "endpoint": "e",
            "baseline_slack_ns": -0.4178960621,
            "endpoint_baseline_slack_ns": -0.4178960629158965,
            "stage_ids": ["s"]}])
        result = evaluate_context(ctx, {"r"})
        endpoint = result["endpoints"][0]
        self.assertTrue(endpoint["endpoint_baseline_path_present"])
        self.assertGreater(endpoint["endpoint_baseline_path_gap_ns"], 0)
        self.assertLess(endpoint["endpoint_baseline_path_gap_ns"], 1e-7)
        self.assertGreater(result["total_relief_ns"], 0)

    def test_rounded_path_envelope_is_exactly_neutral_for_empty_map(self):
        for endpoint_slack in (-0.20000005, -0.19999995):
            with self.subTest(endpoint_slack=endpoint_slack):
                ctx = context([output("s")], [{
                    "path_id": "p", "endpoint": "e",
                    "baseline_slack_ns": -0.20,
                    "endpoint_baseline_slack_ns": endpoint_slack,
                    "stage_ids": ["s"]}])
                result = evaluate_context(ctx, set())
                endpoint = result["endpoints"][0]
                self.assertTrue(endpoint["endpoint_baseline_path_present"])
                self.assertEqual(endpoint["baseline_worst_slack_ns"],
                                 endpoint["hypothetical_worst_slack_ns"])
                self.assertEqual(result["total_relief_ns"], 0.0)
                self.assertEqual(result["added_debt_ns"], 0.0)

    def test_reported_path_materially_worse_than_endpoint_is_guarded(self):
        ctx = context([output("s")], [{
            "path_id": "p", "endpoint": "e",
            "baseline_slack_ns": -0.200001,
            "endpoint_baseline_slack_ns": -0.20,
            "stage_ids": ["s"]}])
        result = evaluate_context(ctx, {"r"})
        endpoint = result["endpoints"][0]
        self.assertFalse(endpoint["endpoint_baseline_path_present"])
        self.assertEqual(endpoint["baseline_worst_slack_ns"],
                         endpoint["hypothetical_worst_slack_ns"])
        self.assertEqual(result["total_relief_ns"], 0.0)


if __name__ == "__main__":
    unittest.main()
