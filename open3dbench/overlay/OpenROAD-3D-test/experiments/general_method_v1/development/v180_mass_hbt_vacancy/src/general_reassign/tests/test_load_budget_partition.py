import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from general_reassign.electrical.liberty_tables import Library
from general_reassign.load_budget_helper import (
    _arc_model, evaluate_context, solve)
from general_reassign.load_budget_partition import (
    HostBudgetExceeded, _checked_library_bytes, _convert_descriptor,
    _run_helper,
    propose_load_budget_maps)


def context():
    return {
        "context": 0,
        "outputs": [{
            "output_id": "d/Z", "driver_tier": "bottom",
            "native_output_load_ff": 10.0,
            "driver_hbt_input_cap_ff": 2.0,
            "requested_relief_ns": 3.0,
            "branches": [{"curve": [[0.0, 0.0], [10.0, 10.0]]}],
            "receivers": [
                {"name": "r1", "before_tier": "bottom",
                 "after_tier": "upper", "before_cap_ff": 3.0,
                 "after_cap_ff": 3.0},
                {"name": "r2", "before_tier": "bottom",
                 "after_tier": "upper", "before_cap_ff": 3.0,
                 "after_cap_ff": 3.0},
            ],
        }],
        "variables": [
            {"name": "r1", "coverage_debt_ns": 2.0,
             "unknown_incident_components": 0},
            {"name": "r2", "coverage_debt_ns": 1.0,
             "unknown_incident_components": 0},
        ],
        "retained_drivers": ["d"], "control_size": 1,
    }


class LoadBudgetTests(unittest.TestCase):
    def test_library_byte_limit_is_an_expected_charged_cap(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.lib"
            path.write_bytes(b"12345")
            with self.assertRaises(HostBudgetExceeded) as caught:
                _checked_library_bytes([path], 4)
            self.assertEqual(caught.exception.resource, "model_library_bytes")

    def test_helper_programming_error_is_hard(self):
        completed = SimpleNamespace(returncode=1, stderr="Traceback: bug")
        with patch("general_reassign.load_budget_partition.subprocess.run",
                   return_value=completed):
            with self.assertRaisesRegex(RuntimeError, "Traceback: bug"):
                _run_helper({}, memory_mib=64, cpu_seconds=1,
                            wall_seconds=1, max_io_bytes=4096)

    def test_helper_memory_exit_is_an_expected_charged_cap(self):
        completed = SimpleNamespace(returncode=73, stderr="")
        with patch("general_reassign.load_budget_partition.subprocess.run",
                   return_value=completed):
            with self.assertRaises(HostBudgetExceeded) as caught:
                _run_helper({}, memory_mib=64, cpu_seconds=1,
                            wall_seconds=1, max_io_bytes=4096)
            self.assertEqual(caught.exception.resource,
                             "helper_address_space_bytes")

    def test_geometry_resource_provenance_survives_load_conversion(self):
        descriptor = {
            "family": "native_repair", "targets": {"r1": "R_upper"},
            "lane": "wns", "lane_score": 0.0, "source": "x",
            "rationale": "x", "candidate_id": "old",
            "descriptor_digest": "old",
            "host_failure": {"reason": "memory_limit",
                             "consumes_attempt": True},
            "native_repair_evidence": {
                "capacity_donors": [],
                "bounded_geometry_failure": {
                    "status": "memory_limit",
                    "helper_attempts": [{"returncode": 73}]},
            },
        }
        converted = _convert_descriptor(
            descriptor, slot="L0",
            context={"context": 0, "outputs": [], "variables": [],
                     "retained_drivers": []}, role="inverse_load",
            intent={"r1": "R_upper"}, groups_by_name={}, solution={})
        failure = converted["load_budget_evidence"][
            "bounded_geometry_failure"]
        self.assertEqual(failure["helper_attempts"][0]["returncode"], 73)

    def test_complete_receiver_partition_counts_one_hbt_input(self):
        one = evaluate_context(context(), {"r1"})["outputs"][0]
        both = evaluate_context(context(), {"r1", "r2"})["outputs"][0]
        self.assertEqual(one["direct_pin_load_before_ff"], 6.0)
        self.assertEqual(one["direct_pin_load_after_ff"], 5.0)
        self.assertEqual(both["direct_pin_load_after_ff"], 2.0)
        self.assertEqual(both["conditional_envelope_achieved_ns"], 4.0)

    def test_inverse_member_meets_budget_and_control_is_matched(self):
        result = solve({
            "schema": "general_reassign_load_budget_solve_request_v1",
            "contexts": [context()],
            "limits": {"states_per_context": 32, "beam_width": 4,
                       "children_per_state": 4},
        })["contexts"][0]
        self.assertEqual(result["control_map"], ["r1"])
        self.assertEqual(result["load_map"], ["r1", "r2"])
        self.assertLessEqual(result["states_charged"], 32)
        self.assertGreaterEqual(
            result["load_evaluation"]["total_achieved_ns"], 3.0)

    def test_conditional_catalogue_and_nonmonotone_rejection(self):
        template = '''
library (x) {
 time_unit : "1ns";
 capacitive_load_unit (1,ff);
 lu_table_template (t) {
  variable_1 : input_net_transition;
  variable_2 : total_output_net_capacitance;
  index_1 ("0.1, 0.2");
  index_2 ("1, 2");
 }
 cell (X) {
  pin (A) { direction : input; capacitance : 1; }
  pin (Z) { direction : output;
   timing () { related_pin : A; when : "a";
    cell_rise (t) { values ("1, 2, 2, 3"); }
   }
   timing () { related_pin : A; when : "!a";
    cell_rise (t) { values ("2, 3, 3, 4"); }
   }
  }
 }
}
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "x.lib"
            path.write_text(template)
            lib = Library(path)
            query = {"master": "X", "input_pin": "A", "output_pin": "Z",
                     "output_transition": "rise", "input_slew_ns": 0.15,
                     "native_output_load_ff": 1.5}
            model = _arc_model(lib, query)
            self.assertTrue(model["supported"])
            self.assertEqual(len(model["branches"]), 2)
            bad = template.replace('"1, 2, 2, 3"', '"2, 1, 3, 2"')
            path.write_text(bad)
            self.assertFalse(_arc_model(Library(path), query)["supported"])

    def test_actual_host_cap_exhaustion_charges_all_eight_slots(self):
        data = {"dbu": 1, "instances": {
            "a": {"name": "a", "master": "X_bottom"},
            "b": {"name": "b", "master": "X_upper"}},
            "rows": [], "nets": {}, "hbt_pins": {}, "masters": {}}
        descriptors, diagnostics = propose_load_budget_maps(
            data, [], [], {}, library_paths=[],
            suffixes={"bottom": "_bottom", "upper": "_upper"},
            eligible={"a", "b"}, protected=set(),
            capacity_fraction={"bottom": 1.0, "upper": 1.0},
            displacement_cap_um=50,
            capacity_options={"beam_width": 1, "branch_width": 1,
                              "max_donors": 1},
            options={"max_inventory_instances": 1})
        self.assertEqual(len(descriptors), 8)
        self.assertEqual([row["load_budget_evidence"]["slot"]
                          for row in descriptors],
                         ["C0", "L0", "C1", "L1",
                          "C2", "L2", "C3", "L3"])
        self.assertTrue(all(row["host_failure"]["consumes_attempt"]
                            for row in descriptors))
        self.assertEqual(diagnostics["status"], "host_cap_exhausted")

    def test_invalid_limit_is_a_hard_configuration_error(self):
        data = {"dbu": 1, "instances": {}, "rows": [], "nets": {},
                "hbt_pins": {}, "masters": {}}
        with self.assertRaises(ValueError):
            propose_load_budget_maps(
                data, [], [], {}, library_paths=[], suffixes={},
                eligible=set(), protected=set(), capacity_fraction={},
                displacement_cap_um=50,
                capacity_options={"beam_width": 1, "branch_width": 1,
                                  "max_donors": 1},
                options={"max_inventory_instances": 0})


if __name__ == "__main__":
    unittest.main()
