"""Safety and budget tests for the two-solver endpoint-coloring arm."""
import unittest
from unittest.mock import patch

from general_reassign import endpoint_coloring_frontier as frontier
from general_reassign import endpoint_coloring_helper as helper


def evaluation(total, worst, added=0.0):
    return {"total_debt_ns": total, "worst_debt_ns": worst,
            "added_debt_ns": added}


def solution(moved, debt, *, states=4, second=None, frontier_mode=False):
    alternatives = [{"map": list(moved), "evaluation": debt}]
    if second is not None:
        alternatives.append({"map": list(second[0]),
                             "evaluation": second[1]})
    value = {"alternatives": alternatives, "best_map": list(moved),
             "best_evaluation": debt, "states_charged": states,
             "state_cap": 32, "role": "held_anchor", "anchors_held": []}
    if frontier_mode:
        value.update(frontier_complete=True, components=2)
    return value


class BestOfTest(unittest.TestCase):
    def test_guarded_frontier_precedes_legacy_capacity_fallback(self):
        old = solution(["r"], evaluation(.20, .20), states=32)
        new = solution(["r", "s"], evaluation(.15, .15), states=31,
                       second=(["s"], evaluation(.18, .18)),
                       frontier_mode=True)
        with patch.object(helper, "_solve_role", return_value=old), \
             patch.object(frontier, "solve_role", return_value=new):
            result = helper._best_of_coloring_and_frontier(
                {}, "held_anchor", {"states_per_role": 32})
        self.assertEqual(result["selected_solver"], "component_frontier")
        self.assertEqual(result["states_charged"], 63)
        self.assertEqual(result["state_cap"], 64)
        self.assertEqual([row["map"] for row in result["alternatives"]],
                         [["r", "s"], ["s"], ["r"]])

    def test_frontier_regression_preserves_old_map(self):
        old = solution(["r"], evaluation(.20, .20), states=32)
        new = solution(["r", "s"], evaluation(.18, .22), states=32,
                       frontier_mode=True)
        with patch.object(helper, "_solve_role", return_value=old), \
             patch.object(frontier, "solve_role", return_value=new):
            result = helper._best_of_coloring_and_frontier(
                {}, "held_anchor", {"states_per_role": 32})
        self.assertEqual(result["selected_solver"], "variable_coloring")
        self.assertEqual([row["map"] for row in result["alternatives"]],
                         [["r"]])

    def test_added_debt_filters_frontier_alternative(self):
        old = solution(["r"], evaluation(.20, .20), states=32)
        new = solution(["r", "s"], evaluation(.15, .15), states=32,
                       second=(["s"], evaluation(.16, .16, .01)),
                       frontier_mode=True)
        with patch.object(helper, "_solve_role", return_value=old), \
             patch.object(frontier, "solve_role", return_value=new):
            result = helper._best_of_coloring_and_frontier(
                {}, "held_anchor", {"states_per_role": 32})
        self.assertEqual([row["map"] for row in result["alternatives"]],
                         [["r", "s"], ["r"]])

    def test_shared_component_search_honors_hold_and_state_grant(self):
        branch = [{"branch_key": [None, "combinational", "positive_unate"],
                   "curve": [[0.0, 0.0], [1.0, .1], [4.0, .4]]}]
        def stage(key, driver, receiver):
            return {"group_key": key, "stage_id": key, "driver": driver,
                    "driver_movable": True, "driver_tier": "bottom",
                    "paired_driver_tier": "upper", "native_output_load_ff": 1.0,
                    "model_supported": True, "b_branches": branch,
                    "paired_branches": branch,
                    "hbt_caps_by_driver_tier": {"bottom": .1, "upper": .1},
                    "receivers": [{"name": receiver, "before_tier": "bottom",
                                   "after_tier": "upper", "before_cap_ff": 1.0,
                                   "after_cap_ff": 1.0,
                                   "movable_in_context": True}]}
        names = ("d0", "mid", "r1")
        context = {"context": 0, "lane": "wns",
                   "outputs": [stage("g0", "d0", "mid"),
                               stage("g1", "mid", "r1")],
                   "paths": [{"path_id": "p", "endpoint": "e",
                              "baseline_slack_ns": -.2,
                              "stage_ids": ["g0", "g1"],
                              "complete_arc_occurrence_support": True}],
                   "variables": [{"name": n,
                                  "unknown_incident_components": 0}
                                 for n in names],
                   "anchors": ["d0"]}
        limits = {"states_per_role": 32, "beam_width": 4,
                  "max_moves": 3, "retained_states": 4}
        held = frontier.solve_role(context, "held_anchor", limits)
        joint = frontier.solve_role(context, "joint_release", limits)
        self.assertTrue(held["frontier_complete"])
        self.assertTrue(joint["frontier_complete"])
        self.assertLessEqual(held["states_charged"], 32)
        self.assertLessEqual(joint["states_charged"], 32)
        self.assertTrue(all("d0" not in row["map"]
                            for row in held["alternatives"]))
        self.assertTrue(all("d0" in row["map"]
                            for row in joint["alternatives"]))
