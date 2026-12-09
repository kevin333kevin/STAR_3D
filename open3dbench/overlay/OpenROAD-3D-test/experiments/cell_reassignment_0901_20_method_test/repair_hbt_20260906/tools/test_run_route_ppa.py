"""Small data-contract tests; the dynamic_node pilot tests the real toolchain."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

import run_route_ppa as r


class RoutePpaContractTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="fresh-route-test-")
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_zero_is_not_missing_and_units_are_not_rescaled(self):
        path = self.root / "metrics.tsv"
        path.write_text("".join(f"{key}\t0\n" for key in r.REQUIRED_METRICS
                                if key != "power_total_w") + "power_total_w\t0.012345\n")
        metrics = r.numeric_metrics(path)
        self.assertEqual(metrics["max_tns_ns"], 0)
        self.assertEqual(metrics["power_total_w"], 0.012345)
        self.assertIsInstance(metrics["hbt_count"], int)

    def test_missing_and_sentinel_metrics_fail_closed(self):
        path = self.root / "metrics.tsv"
        path.write_text("max_tns_ns\t0\n")
        with self.assertRaises(ValueError):
            r.numeric_metrics(path)
        for bad in ("nan", "inf", "1e30"):
            path.write_text("".join(f"{key}\t0\n" for key in r.REQUIRED_METRICS
                                    if key != "min_worst_slack_ns") + f"min_worst_slack_ns\t{bad}\n")
            with self.assertRaises(ValueError):
                r.numeric_metrics(path)

    def test_spef_network_count_and_units(self):
        path = self.root / "test.spef"
        path.write_text('*T_UNIT 1 NS\n*C_UNIT 1 PF\n*R_UNIT 1 OHM\n*NAME_MAP\n'
                        '*1 data\n*2 clk\n*D_NET *1 0.25\n*CONN\n*P in I\n'
                        '*I cell:A I\n*CAP\n1 in 0.25\n*RES\n1 in cell:A 12\n'
                        '*END\n*D_NET *2 0.1\n*CONN\n*P clk I\n*CAP\n1 clk 0.1\n*END\n')
        data = r.spef_summary(path)
        self.assertEqual(data["names"], ["data", "clk"])
        self.assertEqual(data["dnet_count"], 2)
        self.assertEqual(data["resistor_count"], 1)
        self.assertEqual(data["capacitor_count"], 2)
        self.assertEqual(data["connection_count"], 3)
        self.assertEqual(data["units"]["C_UNIT"], "1 PF")

    def test_annotation_incomplete_not_mislabeled_zero(self):
        (self.root / "parasitic_annotation.rpt").write_text(
            "Found 2 unannotated drivers.\n a\n b\nFound 1 partially unannotated drivers.\n c\n")
        (self.root / "fixed_iter1.spef").write_text(
            "*D_NET data 0.1\n*CAP\n1 data:1 0.1\n*RES\n1 data:1 data:2 5\n*END\n")
        (self.root / "wire_inventory.tsv").write_text(
            "64617461\tSIGNAL\t2\t1\n636c6b\tCLOCK\t3\t0\n")
        result = r.annotation_summary(self.root, {"rc_or_lookup_warning_count": 0})
        self.assertEqual(result["status"], "requires_review")
        self.assertFalse(result["complete_annotation_confirmed"])
        self.assertEqual(result["partially_unannotated_drivers"], 1)
        self.assertEqual(result["multiterm_nets_without_detailed_wire"], ["clk"])

    def test_warning_categories_keep_raw_evidence(self):
        path = self.root / "sta.log"
        path.write_text("[WARNING STA-0352] SPEF net missing not found\n"
                        "[WARNING RCX-0001] unrelated annotation warning\n"
                        "[ERROR STA-0999] extraction failed\n")
        data = r.warnings_from_logs([path])
        self.assertEqual(data["warning_counts"], {"RCX-0001": 1, "STA-0352": 1})
        self.assertEqual(data["rc_or_lookup_warning_count"], 1)
        self.assertEqual(len(data["errors"]), 1)

    def test_tcl_actual_environment_contract(self):
        source = str(r.TOOLS / "fresh_route_contract.tcl")
        script = ("proc thread_count {} { return $::env(TEST_ACTUAL_THREADS) }\n"
                  "source [lindex $argv 0]\nfresh_record_environment unit\n")
        test_script = self.root / "environment.tcl"
        test_script.write_text(script)
        base = {**os.environ, "FRESH_ARTIFACT_DIR": str(self.root),
                "LIB_FILES": "", "PLATFORM_DIR": str(self.root), "NUM_CORES": "1",
                "FRESH_NUM_THREADS": "1", "TEST_ACTUAL_THREADS": "1",
                "DETAILED_ROUTE_ARGS": r.DRT_ARGS, "DRT_CHECKPOINT_GATE": "0",
                "MIN_ROUTING_LAYER": "metal2", "MAX_ROUTING_LAYER": "metal20"}
        for index, overrides in enumerate(({}, {"NUM_CORES": "224"},
                {"TEST_ACTUAL_THREADS": "8"},
                {"DRT_CHECKPOINT_GATE": "1"}, {"MIN_ROUTING_LAYER": "metal1"},
                {"MAX_ROUTING_LAYER": "metal19"}, {"DETAILED_ROUTE_ARGS": "-droute_end_iter 5"})):
            output = self.root / str(index)
            output.mkdir()
            result = subprocess.run(["tclsh", str(test_script), source],
                                    env={**base, **overrides, "FRESH_ARTIFACT_DIR": str(output)},
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode == 0, not overrides, result.stderr)

        output = self.root / "threads8"
        output.mkdir()
        result = subprocess.run(["tclsh", str(test_script), source],
                                env={**base, "FRESH_ARTIFACT_DIR": str(output),
                                     "NUM_CORES": "8", "FRESH_NUM_THREADS": "8", "TEST_ACTUAL_THREADS": "8"},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ideal_clock_policy_actually_clears_propagation(self):
        script = self.root / "clock.tcl"
        script.write_text("""source [lindex $argv 0]
set ::env(IDEAL_CLOCK) 1
set propagated 1
proc all_clocks {} { return clk }
proc clk {method} { return $::propagated }
proc unset_propagated_clock {clocks} { set ::propagated 0 }
proc get_ports {args} { return {} }
fresh_timing_policy
if {$propagated} { error "propagation remained enabled" }
""")
        result = subprocess.run(["tclsh", str(script), str(r.TOOLS / "fresh_route_contract.tcl")],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
