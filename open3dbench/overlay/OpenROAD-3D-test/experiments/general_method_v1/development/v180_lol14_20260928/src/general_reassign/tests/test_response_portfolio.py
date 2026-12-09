import copy
import unittest

from general_reassign.response_portfolio import (choose_response_or_legacy, endpoint_profile,
                                                  select_response_distinct)


def candidate(cid, tns, wns, physical=None):
    return {"candidate_id": cid, "canonical_solution_fingerprint": physical or cid,
            "status": "complete", "physical_passed": True, "timing_passed": True,
            "metrics": {"setup_tns_ns": tns, "setup_wns_ns": wns}, "descriptor": {}}


def profile(positive, response=None, risk=0.0, debt=0.0):
    endpoints = ["e1", "e2", "e3"]
    return {"risk_endpoints": endpoints, "risk_response": response or {e: (1.0 if e in positive else 0.0) for e in endpoints},
            "positive_risk_endpoints": sorted(positive), "risk_unimproved_debt_fraction": risk,
            "added_debt_ns": debt, "critical_k": 3, "epsilon_ns": 1e-12}


class ResponsePortfolioTest(unittest.TestCase):
    def test_profile_uses_fixed_B_risk_and_counts_new_debt(self):
        result = endpoint_profile({"e1": -1.0, "e2": -.5, "e3": .2},
                                  {"e1": -.9, "e2": -.5, "e3": -.1}, critical_k=2)
        self.assertEqual(result["risk_endpoints"], ["e1", "e2"])
        self.assertEqual(result["positive_risk_endpoints"], ["e1"])
        self.assertAlmostEqual(result["risk_unimproved_debt_fraction"], 1 / 3)
        self.assertAlmostEqual(result["added_debt_ns"], .1)

    def test_remaining_slots_prefer_nondegrading_other_arm_over_forced_second_arm_slot(self):
        baselines = {"p": {"setup_tns_ns": -10., "setup_wns_ns": -1.},
                     "q": {"setup_tns_ns": -1000., "setup_wns_ns": -100.}}
        records = {"p": [candidate("p1", -8., -.8), candidate("p_bad", -7., -1.1)],
                   "q": [candidate("q1", -800., -80.), candidate("q2", -790., -85.), candidate("q3", -850., -75.)]}
        profiles = {"p": {"p1": profile({"e1"}), "p_bad": profile({"e3"}, risk=.9)},
                    "q": {"q1": profile({"e1"}), "q2": profile({"e2"}), "q3": profile({"e3"})}}
        result = select_response_distinct(records, baselines, {"p": 1., "q": 1.}, profiles, 4)
        ids = {row["candidate_id"] for row in result["selected"]}
        self.assertNotIn("p_bad", ids)
        self.assertEqual(len(ids & {"q1", "q2", "q3"}), 3)
        self.assertFalse(result["cross_stage_metric_comparison"])

    def test_marginal_response_selects_distinct_critical_endpoint(self):
        baseline = {"setup_tns_ns": -10., "setup_wns_ns": -1.}
        records = {"p": [candidate("leader", -7., -.7), candidate("redundant", -7.1, -.71),
                           candidate("distinct", -7.2, -.72)]}
        profiles = {"p": {"leader": profile({"e1"}), "redundant": profile({"e1"}),
                           "distinct": profile({"e2"})}}
        result = select_response_distinct(records, {"p": baseline}, {"p": 1.}, profiles, 2)
        self.assertEqual({row["candidate_id"] for row in result["selected"]}, {"leader", "distinct"})
        self.assertTrue(result["response_diversity"])

    def test_incomplete_endpoint_identity_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "complete and equal"):
            endpoint_profile({"e1": -.1}, {"e2": -.1})

    def test_zero_response_does_not_win_only_by_zero_similarity(self):
        baseline = {"setup_tns_ns": -10., "setup_wns_ns": -1.}
        records = {"p": [candidate("leader", -7., -.7), candidate("covered", -7.1, -.71),
                           candidate("zero", -7.2, -.72)]}
        profiles = {"p": {"leader": profile({"e1"}), "covered": profile({"e1"}, risk=.2),
                           "zero": profile(set(), risk=1.0)}}
        result = select_response_distinct(records, {"p": baseline}, {"p": 1.}, profiles, 2)
        self.assertEqual({row["candidate_id"] for row in result["selected"]}, {"leader", "covered"})

    def test_high_unimproved_risk_does_not_win_only_by_low_similarity(self):
        baseline = {"setup_tns_ns": -10., "setup_wns_ns": -1.}
        records = {"p": [candidate("leader", -7., -.7), candidate("safer", -7.1, -.71),
                           candidate("risky", -7.2, -.72)]}
        profiles = {"p": {"leader": profile({"e1"}), "safer": profile({"e1"}, risk=.2),
                           "risky": profile({"e2"}, risk=.95)}}
        result = select_response_distinct(records, {"p": baseline}, {"p": 1.}, profiles, 2)
        self.assertEqual({row["candidate_id"] for row in result["selected"]}, {"leader", "safer"})

    def test_cross_policy_raw_delay_scale_cannot_change_response_selection(self):
        baseline = {"setup_tns_ns": -10., "setup_wns_ns": -1.}
        records = {
            "p": [candidate("p1", -7., -.7), candidate("p2", -8., -.8)],
            "q": [candidate("q1", -7., -.7), candidate("q2", -8., -.8)],
        }
        profiles = {
            "p": {"p1": profile({"e1"}, debt=0.), "p2": profile({"e2"}, debt=1.)},
            "q": {"q1": profile({"e1"}, debt=0.), "q2": profile({"e2"}, debt=2.)},
        }
        original = select_response_distinct(records, {"p": baseline, "q": baseline},
                                            {"p": 1., "q": 1.}, profiles, 3)
        scaled_records, scaled_profiles = copy.deepcopy(records), copy.deepcopy(profiles)
        scaled_baselines = {"p": {metric: value * 100 for metric, value in baseline.items()},
                            "q": baseline}
        for record in scaled_records["p"]:
            record["metrics"] = {metric: value * 100 for metric, value in record["metrics"].items()}
        for value in scaled_profiles["p"].values():
            value["added_debt_ns"] *= 100
        scaled = select_response_distinct(scaled_records, scaled_baselines, {"p": 1., "q": 1.},
                                          scaled_profiles, 3)
        selected = lambda result: {(row["policy"], row["candidate_id"])
                                   for row in result["selected"]}
        self.assertEqual(selected(original), selected(scaled))

    def test_automatic_gate_uses_within_policy_debt_percentiles(self):
        baseline = {"setup_tns_ns": -10., "setup_wns_ns": -1.}
        records = {name: candidate(name, -8., -.8) for name in ("p1", "p2", "q1", "q2")}

        def selection(ids):
            rows = [{"policy": cid[0], "candidate_id": cid, "record": records[cid]}
                    for cid in ids]
            return {"selected": rows, "n_requested": 2, "n_selected": 2, "shortage": 0,
                    "policy_counts": {"p": 1, "q": 1}, "cross_stage_metric_comparison": False,
                    "deduplicated_before_route": True}

        legacy, response = selection(("p1", "q1")), selection(("p2", "q2"))
        profiles = {
            "p": {"p1": profile({"e1", "e2"}, debt=1.), "p2": profile({"e1"}, debt=2.)},
            "q": {"q1": profile({"e1", "e2"}, debt=100.), "q2": profile({"e2"}, debt=1.)},
        }
        first = choose_response_or_legacy(legacy, response, {"p": baseline, "q": baseline}, profiles)
        scaled = copy.deepcopy(profiles)
        for value in scaled["p"].values():
            value["added_debt_ns"] *= 100
        second = choose_response_or_legacy(legacy, response, {"p": baseline, "q": baseline}, scaled)
        self.assertEqual(first["selected_strategy"], "response_diversity")
        self.assertEqual(first["selected_strategy"], second["selected_strategy"])
        self.assertNotIn("total_added_debt_ns", first["structural_ablation"]["response"])


if __name__ == "__main__":
    unittest.main()
