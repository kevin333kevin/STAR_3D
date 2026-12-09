from __future__ import annotations

import tempfile
import unittest
import json
from pathlib import Path

from general_reassign.audit import compare_routed_state, liberty_coverage, repeat_timing_difference, route_coverage
from general_reassign.cli import build_parser
from general_reassign.ledger import InvocationLedger
from general_reassign.propose import generate_descriptors
from general_reassign.placement import legalize_targets, physical_audit
from general_reassign.resources import ResourceManager
from general_reassign.selection import assess_candidate, select_portfolio
from general_reassign.topology import paired_master


class SelectionContractTest(unittest.TestCase):
    def setUp(self):
        self.baseline = {"setup_tns_ns": -10.0, "setup_wns_ns": -1.0, "hold_tns_ns": 0.0, "hold_wns_ns": 0.0}

    def test_exact_ten_percent_does_not_pass(self):
        result = assess_candidate(self.baseline, {"setup_tns_ns": -9.0, "setup_wns_ns": -1.0, "hold_tns_ns": 0.0, "hold_wns_ns": 0.0})
        self.assertFalse(result["target_met"])
        self.assertTrue(result["eligible"])
        self.assertEqual(result["reason"], "eligible")

    def test_below_target_improvement_is_selected_without_target_claim(self):
        record = {"candidate_id":"small_gain", "status":"complete", "physical_passed":True,
                  "timing_passed":True, "metrics":{**self.baseline, "setup_tns_ns":-9.5}}
        selection = select_portfolio(self.baseline, [record], n=1)
        self.assertEqual(selection["best_eligible_candidate_id"], "small_gain")
        self.assertFalse(record["assessment"]["target_met"])

    def test_invalid_gain_never_claims_target(self):
        measured = {**self.baseline, "setup_tns_ns":-7}
        result = assess_candidate(self.baseline, measured, physical_passed=False)
        self.assertFalse(result["eligible"])
        self.assertFalse(result["target_met"])
        self.assertIsNone(result["target_metric"])

    def test_hold_violation_is_reported_but_does_not_reject_setup(self):
        result = assess_candidate(self.baseline, {"setup_tns_ns": -7.0, "setup_wns_ns": -0.7, "hold_tns_ns": -0.001, "hold_wns_ns": -0.001})
        self.assertTrue(result["eligible"])
        self.assertFalse(result["hold_nonregression"])
        self.assertEqual(result["reason"], "eligible")

    def test_exact_twenty_fails_and_strictly_greater_succeeds(self):
        self.assertFalse(assess_candidate(self.baseline, {**self.baseline, "setup_tns_ns": -8.})["target_met"])
        self.assertTrue(assess_candidate(self.baseline, {**self.baseline, "setup_tns_ns": -7.999999})["target_met"])

    def test_tiny_setup_regression_is_not_a_repeat_tolerance(self):
        self.assertFalse(assess_candidate(self.baseline, {**self.baseline, "setup_tns_ns": -7., "setup_wns_ns": -1.00000000001})["eligible"])

    def test_unknown_power_and_area_are_not_zero(self):
        records = [{"candidate_id": "a", "status": "complete", "physical_passed": True, "timing_passed": True, "metrics": {**self.baseline, "setup_tns_ns": -7.0, "setup_wns_ns": -0.7}}, {"candidate_id": "b", "status": "complete", "physical_passed": True, "timing_passed": True, "metrics": {**self.baseline, "setup_tns_ns": -7.0, "setup_wns_ns": -0.7, "power_total_w": 0.1, "design_area_um2": 1.0}}]
        result = select_portfolio(self.baseline, records, n=1)
        self.assertEqual(result["best_eligible_candidate_id"], "b")


class PhysicalContractTest(unittest.TestCase):
    def test_cross_tier_projection_is_allowed_and_same_row_overlap_is_not(self):
        suffixes = {"upper": "_upper", "bottom": "_bottom"}
        before = {"dbu": 1000, "core": [0, 0, 1000, 1000], "die": [0, 0, 1000, 1000], "rows": [{"name": "r0", "site": "s", "box": [0, 0, 1000, 100], "origin": [0, 0], "spacing": 100, "site_height": 100}], "instances": {"a": {"name": "a", "master": "X_bottom", "box": [0, 0, 100, 100], "xy": [0, 0], "orient": "R0"}, "b": {"name": "b", "master": "X_upper", "box": [0, 0, 100, 100], "xy": [0, 0], "orient": "R0"}}, "masters": {"X_bottom": {"width": 100, "height": 100, "site": "s"}, "X_upper": {"width": 100, "height": 100, "site": "s"}}}
        before['rows'].append({**before['rows'][0], 'name':'r2', 'box':[0,200,1000,300], 'origin':[0,200]})
        after = {**before, "instances": {"a": {**before["instances"]["a"], "master": "X_upper", "box": [500, 200, 600, 300], "xy": [500, 200]}, "b": before["instances"]["b"]}}
        result = physical_audit(before, after, suffixes=suffixes, targets={"a": "X_upper"}, displacement_cap_um=None, capacity_fraction={"upper": 0.8, "bottom": 0.8}, hbt_budget_um=10)
        self.assertTrue(result["passed"])
        after["instances"]["a"]["box"] = [0, 0, 100, 100]
        after["instances"]["a"]["xy"] = [0, 0]
        result = physical_audit(before, after, suffixes=suffixes, targets={"a": "X_upper"}, displacement_cap_um=None, capacity_fraction={"upper": 0.8, "bottom": 0.8}, hbt_budget_um=10)
        self.assertTrue(any("same-tier overlap" in error for error in result["errors"]))


class AuditContractTest(unittest.TestCase):
    def test_liberty_power_pins_are_library_level_supply_data(self):
        cells = []
        for drive in (1, 2, 4, 8, 16, 32):
            cells.append(f"cell (INV_X{drive}_upper) {{ pg_pin (VDD) {{ pg_type : primary_power; }} pg_pin (VSS) {{ pg_type : primary_ground; }} pin (A) {{ direction : input; }} pin (Y) {{ direction : output; }} }}")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.lib"
            path.write_text("\n".join(cells), encoding="utf-8")
            data = {"instances": {"u": {"master": "INV_X1_upper"}}, "masters": {"INV_X1_upper": {"pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}, "VDD": {"io": "INOUT"}, "VSS": {"io": "INOUT"}}}}}
            result = liberty_coverage([path], data)
        self.assertTrue(result["complete"])
        self.assertEqual(result["missing_actual_pin_coverage"], {})
        self.assertEqual(result["library_pg_pins"], ["VDD", "VSS"])

    def test_liberty_bus_covers_actual_bit_pins(self):
        cells = []
        for drive in (1, 2, 4, 8, 16, 32):
            cells.append(f"cell (INV_X{drive}_upper) {{ pin (A) {{ direction : input; }} pin (Y) {{ direction : output; }} }}")
        cells.append("cell (fakeram45_64x7_bottom) { pin (clk) { direction : input; } bus (addr_in) { direction : input; } bus (rd_out) { direction : output; } }")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.lib"
            path.write_text("\n".join(cells), encoding="utf-8")
            data = {"instances": {"u": {"master": "fakeram45_64x7_bottom"}}, "masters": {"fakeram45_64x7_bottom": {"pins": {"clk": {"io": "INPUT"}, "addr_in[0]": {"io": "INPUT"}, "rd_out[0]": {"io": "OUTPUT"}}}}}
            result = liberty_coverage([path], data)
        self.assertTrue(result["complete"])
        self.assertEqual(result["missing_actual_pin_coverage"], {})

    def test_route_coverage_and_repeat_tolerance(self):
        data = {"nets": {"a": {"sigtype": "SIGNAL", "pins": [{}, {}]}, "b": {"sigtype": "SIGNAL", "pins": [{}, {}]}, "dangling": {"sigtype": "SIGNAL", "pins": [{}]}, "v": {"sigtype": "POWER", "pins": [{}, {}]}}, "wire_status": {"a": True, "b": False}}
        self.assertFalse(route_coverage(data)["complete"])
        self.assertEqual(route_coverage(data)["ignored_single_pin_signal_net_count"], 1)
        primary = {key: -1.0 for key in ("setup_tns_ns", "setup_wns_ns", "setup_worst_slack_ns", "hold_tns_ns", "hold_wns_ns", "hold_worst_slack_ns")}
        repeat = dict(primary)
        repeat["setup_wns_ns"] = -0.9999995
        self.assertTrue(repeat_timing_difference(primary, repeat, 1e-6)["passed"])

    def test_routing_must_preserve_hbt_geometry_too(self):
        instance = {"name": "u", "master": "X_upper", "xy": [0, 0], "orient": "R0"}
        hbt = {"name": "h", "master": "HBT_BOTIN", "xy": [10, 10], "orient": "R0"}
        frozen = {"instances": {"u": instance, "h": hbt}, "nets": {}, "hbt_pins": {}}
        routed = {"instances": {"u": dict(instance), "h": {**hbt, "xy": [11, 10]}}, "nets": {}, "hbt_pins": {}}
        result = compare_routed_state(frozen, routed)
        self.assertFalse(result["passed"])
        self.assertFalse(result["all_master_geometry_orientation_equal"])

    def test_proposals_use_current_features_without_evaluator_fields(self):
        suffixes = {"upper": "_upper", "bottom": "_bottom"}
        data = {"instances": {"u": {"name": "u", "master": "INV_X1_upper", "xy": [0, 0], "box": [0, 0, 10, 10]}, "v": {"name": "v", "master": "INV_X1_bottom", "xy": [20, 0], "box": [20, 0, 30, 10]}}, "masters": {"INV_X1_upper": {"pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}}}, "INV_X1_bottom": {"pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}}}}, "nets": {"n": {"name": "n", "sigtype": "SIGNAL", "pins": [{"kind": "I", "io": "OUTPUT", "name": "u", "pin": "Y"}, {"kind": "I", "io": "INPUT", "name": "v", "pin": "A"}]}}, "hbt_pins": {}, "rows": [], "ports": {}}
        slacks = {"max": {"v/A": -0.2}, "min": {"v/A": 0.1}}
        first = generate_descriptors(data, slacks, suffixes=suffixes, clock_nets=set(), n=1, descriptor_cap=64)
        mutated_evaluator_only = {
            **data,
            "evaluator_metrics": {"historical_winner": "fabricated"},
            "routed_M_checkpoint": "/legacy/routed.odb",
            "historical_candidate_catalog": ["old-winner"],
            "research_knowledge": {"target_design_answer": "fabricated"},
        }
        second = generate_descriptors(mutated_evaluator_only, slacks, suffixes=suffixes, clock_nets=set(), n=1, descriptor_cap=64)
        self.assertEqual(first["descriptors"], second["descriptors"])

    def test_renamed_flat_instances_preserve_general_proposal_shape(self):
        suffixes = {"upper": "_upper", "bottom": "_bottom"}
        data = {"instances": {"src9": {"name": "src9", "master": "INV_X1_upper", "xy": [0, 0], "box": [0, 0, 10, 10]}, "dst21": {"name": "dst21", "master": "INV_X1_bottom", "xy": [20, 0], "box": [20, 0, 30, 10]}}, "masters": {"INV_X1_upper": {"pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}}}, "INV_X1_bottom": {"pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}}}}, "nets": {"net_alpha": {"name": "net_alpha", "sigtype": "SIGNAL", "pins": [{"kind": "I", "io": "OUTPUT", "name": "src9", "pin": "Y"}, {"kind": "I", "io": "INPUT", "name": "dst21", "pin": "A"}]}}, "hbt_pins": {}, "rows": [], "ports": {}}
        slacks = {"max": {"dst21/A": -0.2}, "min": {"dst21/A": 0.1}}
        result = generate_descriptors(data, slacks, suffixes=suffixes, clock_nets=set(), n=8, descriptor_cap=64)
        self.assertTrue(result["descriptors"])
        self.assertEqual(result["features"]["group_count"], 1)
        self.assertTrue(all(item["source"] == "fresh_B_inventory_and_early_STA" for item in result["descriptors"]))

    def test_port_pressure_ranks_its_ordinary_driver(self):
        suffixes = {"upper": "_upper", "bottom": "_bottom"}
        data = {
            "instances": {"drv": {"name": "drv", "master": "INV_X1_upper", "xy": [0, 0], "box": [0, 0, 10, 10]}},
            "masters": {
                "INV_X1_upper": {"pins": {"Y": {"io": "OUTPUT"}}},
                "INV_X1_bottom": {"pins": {"Y": {"io": "OUTPUT"}}},
            },
            "nets": {"out": {"name": "out", "sigtype": "SIGNAL", "pins": [
                {"kind": "I", "io": "OUTPUT", "name": "drv", "pin": "Y"},
                {"kind": "B", "io": "OUTPUT", "name": "out", "pin": "out"},
            ]}},
            "hbt_pins": {}, "rows": [], "ports": {},
        }
        result = generate_descriptors(data, {"max": {"out": -0.25}, "min": {"out": 0.1}}, suffixes=suffixes, clock_nets=set(), n=1, descriptor_cap=64)
        self.assertTrue(result["descriptors"])
        self.assertTrue(any(item["targets"] == {"drv": "INV_X1_bottom"} and item["lane_score"] > 0 for item in result["descriptors"]))


class NamingContractTest(unittest.TestCase):
    def test_paired_master_uses_manifest_suffixes(self):
        self.assertEqual(paired_master("INV_X1_upper", {"upper": "_upper", "bottom": "_bottom"}), "INV_X1_bottom")
        self.assertIsNone(paired_master("INV_X1", {"upper": "_upper", "bottom": "_bottom"}))


class SchedulingContractTest(unittest.TestCase):
    def test_cli_default_is_n8_with_auto_workers(self):
        parser = build_parser()
        args = parser.parse_args(["optimize", "--search-manifest", "s.json", "--evaluation-manifest", "e.json", "--config", "c.json", "--out", "run"])
        self.assertEqual(args.n, 8)
        self.assertEqual(args.max_workers, "auto")

    def test_ledger_consumes_one_final_attempt_and_resource_cleans_up(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ledger = InvocationLedger(root / "ledger.json")
            ledger.begin_final("candidate")
            with self.assertRaises(RuntimeError):
                ledger.begin_final("candidate")
            ledger.finish_final("candidate", status="failed")
            manager = ResourceManager(root / "resources", memory_gib=1, headroom_gib=0)
            with manager.reserve("stage", memory_gib=1):
                self.assertEqual(len(json.loads((root / "resources" / "reservations.json").read_text())["reservations"]), 1)
            self.assertEqual(json.loads((root / "resources" / "reservations.json").read_text())["reservations"], [])


if __name__ == "__main__":
    unittest.main()
