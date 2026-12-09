"""Regression tests for invalid routed results that previously looked valid."""
from pathlib import Path
import copy
import tempfile
import unittest

import evaluate as e
import ppa_helpers as p


class BackendGates(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name, content):
        path = self.directory / name
        path.write_text(content)
        return path

    def fixture(self, connected=True, stale=False):
        data = {"nets": {"n": {"sigtype": "SIGNAL", "pins": [
            {"kind": "I", "name": "driver", "pin": "Y", "io": "OUTPUT"},
            {"kind": "I", "name": "load", "pin": "A", "io": "INPUT"}]}}}
        spef = self.write("route.spef", "*DIVIDER /\n*NAME_MAP\n*1 n\n*2 driver\n*3 "
            + ("old_load" if stale else "load") + "\n*D_NET *1 0.1\n*CONN\n"
            "*I *2:Y O\n*I *3:A I\n*CAP\n1 *2:Y 0.1\n*RES\n"
            + ("1 *2:Y *3:A 1\n" if connected else "1 *2:Y *1:1 1\n") + "*END\n")
        wires = self.write("wires.tsv", "6e\tSIGNAL\t2\t1\n")
        return data, spef, wires

    def test_connected_wire_has_all_required_endpoints(self):
        self.assertTrue(e.connection_audit(*self.fixture(), [])["passed"])

    def test_spef_connections_alone_do_not_prove_connected_wire(self):
        result = e.connection_audit(*self.fixture(connected=False), [])
        self.assertFalse(result["passed"])
        self.assertEqual(result["failed_endpoint_graphs"][0][
            "loads_not_resistively_connected_to_any_driver"], ["load/A"])

    def test_old_netlist_spef_is_rejected(self):
        result = e.connection_audit(*self.fixture(stale=True), [])
        self.assertFalse(result["passed"])
        self.assertEqual(result["failed_endpoint_graphs"][0]["missing_spef_connections"], ["load/A"])

    def test_missing_wire_is_not_exempt_by_clock_like_name(self):
        data, spef, wires = self.fixture()
        data["nets"]["n"]["sigtype"] = "CLOCK"
        wires.write_text("6e\tCLOCK\t2\t0\n")
        self.assertFalse(e.connection_audit(data, spef, wires, ["other_clock"])["passed"])
        self.assertTrue(e.connection_audit(data, spef, wires, ["n"])["passed"])

    def test_shorts_and_spacing_are_recorded_as_diagnostics(self):
        path = self.write("drc.rpt", "violation type: Metal Spacing\n\tbbox = x\n")
        self.assertTrue(e.drc_audit(path)["shorts_clean"])
        path.write_text(path.read_text() + "violation type: Short\n\tsrcs: net:a net:b\n")
        result = e.drc_audit(path)
        self.assertFalse(result["shorts_clean"])
        self.assertEqual(result["short_marker_count"], 1)
        self.assertEqual(result["distinct_net_pair_count"], 1)
        self.assertEqual("measurement_only", result["policy"])

    def test_only_exact_live_clock_metadata_promotion_is_allowed(self):
        before = dict(instances={}, hbt_pins={}, port_shapes={},
                      nets={"n": dict(sigtype="SIGNAL", pins=[dict(kind="B", name="clk", io="INPUT")])})
        after = copy.deepcopy(before)
        after["nets"]["n"]["sigtype"] = "CLOCK"
        self.assertTrue(e.routing_invariants(before, after, ["n"])["passed"])
        self.assertFalse(e.routing_invariants(before, after, ["other"])["passed"])
        after["nets"]["n"]["pins"][0]["name"] = "changed"
        self.assertFalse(e.routing_invariants(before, after, ["n"])["passed"])

    def test_undriven_output_requires_exact_original_endpoints(self):
        self.write("unconstrained_endpoints.rpt", "There is 1 unconstrained endpoint.\n  out\n")
        self.write("port_constants.tsv", "6f7574\tX\tX\tX\n")
        data = dict(instances={}, nets={"n": dict(sigtype="SIGNAL", pins=[dict(kind="B", name="out", io="OUTPUT")])})
        self.assertFalse(e.unconstrained_audit(data, self.directory)["passed"])
        self.assertTrue(e.unconstrained_audit(data, self.directory, copy.deepcopy(data))["passed"])
        reference = copy.deepcopy(data)
        reference["nets"]["n"]["pins"].append(dict(kind="B", name="driver", io="INPUT"))
        self.assertFalse(e.unconstrained_audit(data, self.directory, reference)["passed"])

    def test_truncated_drc_report_is_explicit_lower_bound(self):
        path = self.write("drc.rpt", "violation type: Short\n\tsrcs: net:a net:b\n" * 10000)
        log = self.write("route.log", "Start 5th optimization iteration.\nShort 10001 0 0 0 0 0 0 0 0\n")
        result = e.drc_audit(path, log, 10001)
        self.assertTrue(result["report_truncated"])
        self.assertTrue(result["counts_are_lower_bounds"])
        self.assertEqual(result["omitted_native_report_markers"], 1)
        self.assertEqual(result["complete_short_marker_count_console"], 10001)
        with self.assertRaises(ValueError):
            e.drc_audit(path, log, 10002)

    def test_name_adapter_changes_only_divider_byte(self):
        _, source, _ = self.fixture()
        target = self.directory / "adapted.spef"
        self.assertEqual(p.derive_spef(source, target), 1)
        self.assertEqual(source.read_bytes().replace(b"*DIVIDER /", b"*DIVIDER |"), target.read_bytes())

    def test_numerical_sentinel_is_not_reported_as_zero(self):
        source = self.write("metrics.tsv", "\n".join(f"{key}\t0" for key in p.REQUIRED_METRICS))
        self.assertEqual(p.numeric_metrics(source)["max_wns_ns"], 0)
        source.write_text(source.read_text().replace("max_wns_ns\t0", "max_wns_ns\t1e30"))
        with self.assertRaises(ValueError):
            p.numeric_metrics(source)


if __name__ == "__main__":
    unittest.main()
