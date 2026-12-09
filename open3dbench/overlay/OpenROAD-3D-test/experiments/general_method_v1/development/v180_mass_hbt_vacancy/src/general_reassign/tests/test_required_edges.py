from __future__ import annotations

import copy
import unittest

from general_reassign.audit import endpoint_audit
from general_reassign.placement import legalize_hbts, legalize_targets, physical_audit
from general_reassign.selection import assess_candidate, pareto_front
from general_reassign.topology import emit_transaction_tcl, plan_migration


SUFFIXES = {"upper": "_upper", "bottom": "_bottom"}


def _inventory(*, receiver_master: str = "INV_X1_bottom", driver_master: str = "INV_X1_bottom", hbt: bool = False, third_receiver: bool = False) -> dict:
    masters = {
        "INV_X1_bottom": {"width": 2000, "height": 2000, "site": "s", "pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}}},
        "INV_X1_upper": {"width": 2000, "height": 2000, "site": "s", "pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}}},
        "HBT_BOTIN": {"width": 2000, "height": 2000, "site": "hbt", "pins": {"BOT": {"io": "INPUT"}, "TOP": {"io": "OUTPUT"}}},
        "HBT_TOPIN": {"width": 2000, "height": 2000, "site": "hbt", "pins": {"BOT": {"io": "OUTPUT"}, "TOP": {"io": "INPUT"}}},
    }
    for master in masters.values():
        master.update(symmetry_x=1, symmetry_y=1, symmetry_r90=0)
    instances = {
        "drv": {"name": "drv", "master": driver_master, "box": [3000, 3000, 5000, 5000], "xy": [3000, 3000], "orient": "FS", "status": "PLACED", "sequential": False, "block": False},
        "rcv": {"name": "rcv", "master": receiver_master, "box": [7000, 3000, 9000, 5000], "xy": [7000, 3000], "orient": "FS", "status": "PLACED", "sequential": False, "block": False},
    }
    nets = {}
    hbt_pins = {}
    if hbt:
        nets = {
            "n_bot": {"name": "n_bot", "sigtype": "SIGNAL", "pins": [{"kind": "I", "io": "OUTPUT", "name": "drv", "pin": "Y"}]},
            "n_top": {"name": "n_top", "sigtype": "SIGNAL", "pins": [{"kind": "I", "io": "INPUT", "name": "rcv", "pin": "A"}]},
        }
        instances["x_hbt"] = {"name": "x_hbt", "master": "HBT_BOTIN", "box": [11000, 11000, 13000, 13000], "xy": [11000, 11000], "orient": "R0", "status": "PLACED", "sequential": False, "block": False}
        hbt_pins = {"x_hbt": {"BOT": {"io": "INPUT", "net": "n_bot"}, "TOP": {"io": "OUTPUT", "net": "n_top"}}}
    else:
        nets = {"n": {"name": "n", "sigtype": "SIGNAL", "pins": [
            {"kind": "I", "io": "OUTPUT", "name": "drv", "pin": "Y"},
            {"kind": "I", "io": "INPUT", "name": "rcv", "pin": "A"},
        ]}}
    if third_receiver:
        instances["rcv2"] = {"name": "rcv2", "master": "INV_X1_bottom", "box": [15000, 3000, 17000, 5000], "xy": [15000, 3000], "orient": "R0", "status": "PLACED", "sequential": False, "block": False}
        nets["n_bot"]["pins"].append({"kind": "I", "io": "INPUT", "name": "rcv2", "pin": "A"})
    return {
        "dbu": 1000,
        "core": [1000, 1000, 19000, 19000],
        "die": [0, 0, 20000, 20000],
        "instances": instances,
        "masters": masters,
        "nets": nets,
        "hbt_pins": hbt_pins,
        "rows": [{"name": "row0", "site": "s", "box": [1000, 3000, 19000, 5000], "origin": [1000, 3000], "spacing": 1000, "site_height": 2000, "orient":"R0", "symmetry_x":1, "symmetry_y":1}],
        "ports": {},
    }


class HbtTransactionEdgesTest(unittest.TestCase):
    def test_creation_deletion_and_driver_direction_change(self):
        created = plan_migration(_inventory(), {"rcv": "INV_X1_upper"}, eligible_cells={"rcv"}, suffixes=SUFFIXES, candidate_id="create")
        self.assertEqual(created["edits"][0]["hbt"]["master"], "HBT_BOTIN")
        self.assertTrue(created["edits"][0]["create_nets"])
        self.assertIn("read_liberty", emit_transaction_tcl(created).splitlines()[4])

        deleted = plan_migration(_inventory(receiver_master="INV_X1_upper", hbt=True), {"rcv": "INV_X1_bottom"}, eligible_cells={"rcv"}, suffixes=SUFFIXES, candidate_id="delete")
        self.assertIsNone(deleted["edits"][0]["hbt"])
        self.assertEqual(deleted["edits"][0]["old_hbts"], ["x_hbt"])

        turned = plan_migration(_inventory(receiver_master="INV_X1_upper", hbt=True, third_receiver=True), {"drv": "INV_X1_upper"}, eligible_cells={"drv"}, suffixes=SUFFIXES, candidate_id="turn")
        self.assertEqual(turned["edits"][0]["hbt"]["master"], "HBT_TOPIN")
        self.assertFalse(turned["edits"][0]["hbt"]["reuse"])

    def test_hbt_local_budget_failure_is_terminal(self):
        before = _inventory()
        plan = plan_migration(before, {"rcv": "INV_X1_upper"}, eligible_cells={"rcv"}, suffixes=SUFFIXES, candidate_id="budget")
        after = copy.deepcopy(before)
        hbt = plan["edits"][0]["hbt"]
        hbt["xy"] = [0, 0]
        after["instances"][hbt["name"]] = {"name": hbt["name"], "master": hbt["master"], "xy": [0, 0], "box": [0, 0, 2000, 2000], "orient": "R0", "status": "PLACED"}
        with self.assertRaisesRegex(ValueError, "local legalization failed"):
            legalize_hbts(before, after, plan, budget_um=0)

    def test_fixed_port_keeps_a_cross_tier_driver_bridged(self):
        before = _inventory()
        before["nets"]["n"]["pins"].append({"kind": "B", "io": "OUTPUT", "name": "out", "pin": "out"})
        plan = plan_migration(before, {"drv": "INV_X1_upper"}, eligible_cells={"drv"}, suffixes=SUFFIXES, candidate_id="port")
        self.assertEqual(plan["edits"][0]["hbt"]["master"], "HBT_TOPIN")
        self.assertTrue(plan["edits"][0]["create_nets"])


class PlacementAndSelectionEdgesTest(unittest.TestCase):
    def test_row_site_and_orientation_are_preserved(self):
        before = _inventory()
        after = copy.deepcopy(before)
        after["instances"]["rcv"]["master"] = "INV_X1_upper"
        result = legalize_targets(before, after, {"rcv": "INV_X1_upper"}, suffixes=SUFFIXES, displacement_cap_um=None, search_radius_um=10)
        self.assertEqual(result["placements"]["rcv"]["row"], "row0")
        self.assertEqual(result["placements"]["rcv"]["orient"], "FS")

    def test_bp_design_has_no_other_design_displacement_cap(self):
        before = _inventory()
        before["core"] = [1000, 1000, 100000, 100000]
        before["die"] = [0, 0, 101000, 101000]
        before['rows'][0]['box'][2] = 100000
        after = copy.deepcopy(before)
        after["instances"]["rcv"]["master"] = "INV_X1_upper"
        after["instances"]["rcv"]["xy"] = [70000, 3000]
        after["instances"]["rcv"]["box"] = [70000, 3000, 72000, 5000]
        result = physical_audit(before, after, suffixes=SUFFIXES, targets={"rcv": "INV_X1_upper"}, displacement_cap_um=None, capacity_fraction={"upper": 0.8, "bottom": 0.8}, hbt_budget_um=10)
        self.assertTrue(result["passed"])
        self.assertGreater(result["ordinary_displacement_um"]["rcv"], 50)

    def test_zero_baseline_and_tiny_setup_regression_do_not_claim_target(self):
        closed = assess_candidate({"setup_tns_ns": 0, "setup_wns_ns": 0, "hold_tns_ns": 0, "hold_wns_ns": 0}, {"setup_tns_ns": 0, "setup_wns_ns": 0, "hold_tns_ns": 0, "hold_wns_ns": 0})
        self.assertFalse(closed["target_20pct_met"])
        regressed = assess_candidate({"setup_tns_ns": -10, "setup_wns_ns": -1, "hold_tns_ns": 0, "hold_wns_ns": 0}, {"setup_tns_ns": -7, "setup_wns_ns": -1.0000001, "hold_tns_ns": 0, "hold_wns_ns": 0})
        self.assertFalse(regressed["eligible"])
        self.assertEqual(regressed["reason"], "setup_nonregression_failure")

    def test_fallback_and_pareto_alternatives_are_retained(self):
        baseline = {"setup_tns_ns": -10, "setup_wns_ns": -1, "hold_tns_ns": 0, "hold_wns_ns": 0}
        fallback = assess_candidate(baseline, baseline, physical_passed=True, timing_passed=True)
        self.assertFalse(fallback["eligible"])
        records = [
            {"candidate_id": "tns", "status": "complete", "physical_passed": True, "timing_passed": True, "metrics": {**baseline, "setup_tns_ns": -7, "setup_wns_ns": -1}},
            {"candidate_id": "wns", "status": "complete", "physical_passed": True, "timing_passed": True, "metrics": {**baseline, "setup_tns_ns": -9, "setup_wns_ns": -0.7}},
        ]
        for record in records:
            record["assessment"] = assess_candidate(baseline, record["metrics"])
        self.assertEqual(set(pareto_front(records)), {"tns", "wns"})


class TimingAndRuntimeEdgesTest(unittest.TestCase):
    def test_endpoint_audit_requires_complete_native_endpoint_metadata(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "metrics.tsv").write_text("setup_tns_ns\t-1\nsetup_wns_ns\t-0.1\nhold_tns_ns\t0\nhold_wns_ns\t0\n", encoding="utf-8")
            (root / "endpoints.tsv").write_text("max\t752f41\t-0.1\t1\nmin\t752f41\t0\t1\n", encoding="utf-8")
            (root / "endpoint_meta.tsv").write_text("native_endpoint_count\t2\nenumerated_endpoint_count\t2\nmax_constrained_unique_endpoints\t1\nmin_constrained_unique_endpoints\t1\nmax_path_ends\t1\nmin_path_ends\t1\n", encoding="utf-8")
            self.assertTrue(endpoint_audit(root)["complete"])


if __name__ == "__main__":
    unittest.main()
