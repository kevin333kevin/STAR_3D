import copy
import unittest

from general_reassign.policy_portfolio import (allocate_budget,
    allocate_portfolio_budget, characterize, policy_weights, select_distinct)
from general_reassign.joint_dispatch import reserve_joint


B = {"setup_tns_ns": -10., "setup_wns_ns": -1.}


def candidate(cid, fingerprint, tns=-8., wns=-.8):
    return {"candidate_id": cid, "canonical_solution_fingerprint": fingerprint,
            "status": "complete", "physical_passed": True, "timing_passed": True,
            "descriptor": {}, "metrics": {"setup_tns_ns": tns, "setup_wns_ns": wns}}


class PolicyPortfolioTest(unittest.TestCase):
    def test_joint_slots_survive_new_residual_backlog(self):
        records = [{'candidate_id': str(i), 'status': 'failed',
                    'descriptor': {'family': 'joint_partition'}} for i in range(4)]
        joint = {'candidate_id': 'joint_next', 'family': 'joint_partition', 'targets': {'a': 'X_upper'}}
        residual = {'candidate_id': 'new_residual', 'family': 'residual_lns', 'targets': {'b': 'X_upper'}}
        pending = [residual, joint]
        self.assertIs(reserve_joint(pending, records, B, 8, .75), joint)
        self.assertEqual(pending, [residual])
        records += records[:2]
        self.assertIsNone(reserve_joint([residual, joint], records, B, 8, .75))

    def test_feature_weights_ignore_design_and_instance_names(self):
        data = {"design": "first", "instances": {"a": {"master": "HBT_TOPIN"}, "b": {"master": "X_upper"}},
                "nets": {"n": {"sigtype": "SIGNAL", "pins": [{"io": "INPUT"}, {"io": "INPUT"}]}}}
        renamed = {"design": "arbitrary", "instances": dict(zip(("x", "y"), data["instances"].values())),
                   "nets": {"other": data["nets"]["n"]}}
        self.assertEqual(characterize(data, {"e": -.2, "f": -.1}), characterize(renamed, {"other": -.1, "last": -.2}))
        weights = policy_weights(characterize(data, {"e": -.2, "f": -.1}))
        assigned = allocate_budget(24, weights)
        self.assertEqual(sum(assigned.values()), 24)
        self.assertTrue(all(v >= 4 for v in assigned.values()))
        portfolio = allocate_portfolio_budget(32, weights, paired_attempts=8, endpoint_coloring_attempts=8,
                                              minimum=5)
        self.assertEqual(portfolio["grt_paired_interaction"], 8)
        self.assertEqual(portfolio["grt_endpoint_coloring"], 8)
        self.assertEqual(sum(portfolio.values()), 32)
        self.assertTrue(all(portfolio[name] >= 5 for name in portfolio
                            if name not in {"grt_paired_interaction", "grt_endpoint_coloring"}))

    def test_one_physical_solution_cannot_consume_two_slots(self):
        records = {"placement": [candidate("a", "same"), candidate("b", "second")],
                   "grt": [candidate("a", "same"), candidate("c", "third")]}
        before = copy.deepcopy(records)
        result = select_distinct(records, {k: B for k in records}, dict.fromkeys(records, 1.), 8)
        self.assertEqual(result["n_selected"], 3)
        self.assertEqual(result["shortage"], 5)
        same = next(r for r in result["selected"] if r["canonical_solution_fingerprint"] == "same")
        self.assertEqual(len(same["same_solution_sources"]), 2)
        self.assertEqual(before, records)

    def test_same_stage_rankings_survive_unrelated_stage_scale(self):
        records = {"placement": [candidate("p1", "p1"), candidate("p2", "p2", -7., -.9)],
                   "grt": [candidate("g1", "g1", -800., -80.), candidate("g2", "g2", -700., -90.)]}
        baselines = {"placement": B, "grt": {"setup_tns_ns": -1000., "setup_wns_ns": -100.}}
        result = select_distinct(records, baselines, dict.fromkeys(records, 1.), 4)
        self.assertEqual(result["policy_counts"], {"placement": 2, "grt": 2})
        self.assertFalse(result["cross_stage_metric_comparison"])

    def test_failed_and_noop_candidates_do_not_pad_portfolio(self):
        failed = {**candidate("bad", "bad"), "timing_passed": False}
        result = select_distinct({"p": [failed, candidate("noop", "B")]}, {"p": B}, {"p": 1.}, 8, "B")
        self.assertEqual(result["n_selected"], 0)


if __name__ == "__main__":
    unittest.main()
