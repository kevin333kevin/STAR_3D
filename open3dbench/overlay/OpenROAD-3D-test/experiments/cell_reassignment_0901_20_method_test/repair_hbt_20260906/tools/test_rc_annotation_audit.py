from pathlib import Path
import tempfile
import unittest

import rc_annotation_audit as a


class RcAnnotationAuditTest(unittest.TestCase):
    def test_native_escape_roundtrip_is_bijective(self):
        name = r"top.block.data\[0\]"
        encoded = r"top\.block\.data\[0\]"
        self.assertEqual(a.spef_encode(name), encoded)
        self.assertEqual(a.inverse_names([name])[encoded], name)
        with self.assertRaises(ValueError):
            a.inverse_names(["top.block", r"top\.block"])

    def test_loaded_unannotated_driver_is_not_excused(self):
        pins = [{"kind": "B", "name": "in", "io": "INPUT"},
                {"kind": "I", "name": "u", "pin": "A", "io": "INPUT"}]
        data = {"nets": {"n": {"sigtype": "SIGNAL", "pins": pins}}}
        result = a.classify_unannotated(data, ["in"], [])
        self.assertEqual(result["counts"]["signal_with_loads"], 1)
        self.assertEqual(result["counts"]["no_load"], 0)
        clock = a.classify_unannotated(data, ["in"], ["n"])
        self.assertEqual(clock["counts"]["ideal_clock_with_loads"], 1)

    def test_zero_load_and_unresolved_are_separate(self):
        data = {"nets": {"n": {"sigtype": "SIGNAL", "pins": [
            {"kind": "I", "name": "u", "pin": "Q", "io": "OUTPUT"}]}}}
        result = a.classify_unannotated(data, ["u/Q", "missing"], [])
        self.assertEqual(result["counts"]["no_load"], 1)
        self.assertEqual(result["counts"]["unresolved"], 1)

    def test_missing_and_disconnected_loop_loads_fail(self):
        net = {"pins": [{"kind": "B", "name": "in", "io": "INPUT"},
                        {"kind": "I", "name": "u", "pin": "A", "io": "INPUT"}]}
        graph = {"connections": {("B", "in"): "in", ("I", "u", "A"): "*8:A"},
                 "resistors": [("in", "*1:2", 4), ("*1:2", "*8:A", 6)]}
        self.assertTrue(a.loop_load_coverage(net, graph)["passed"])
        graph["resistors"].pop()
        result = a.loop_load_coverage(net, graph)
        self.assertFalse(result["passed"])
        self.assertEqual(result["loads_not_resistively_connected_to_any_driver"], ["u/A"])
        del graph["connections"][("I", "u", "A")]
        self.assertEqual(a.loop_load_coverage(net, graph)["missing_spef_connections"], ["u/A"])

    def test_real_loaded_signal_gap_blocks_complete_audit(self):
        with tempfile.TemporaryDirectory(prefix="rc-load-gate-") as directory:
            root = Path(directory)
            spef, report = root / "x.spef", root / "x.rpt"
            spef.write_text("*NAME_MAP\n*1 n\n*D_NET *1 0.1\n*CONN\n*P in I\n*END\n")
            report.write_text("Found 1 unannotated drivers.\n in\nFound 0 partially unannotated drivers.\n")
            data = {"nets": {"n": {"sigtype": "SIGNAL", "pins": [
                {"kind": "B", "name": "in", "io": "INPUT"},
                {"kind": "I", "name": "u", "pin": "A", "io": "INPUT"}]}}}
            result = a.audit(data, spef, report, {"n"}, {"warnings": []})
            self.assertFalse(result["loaded_signal_coverage_complete"])
            report.write_text("Found 0 unannotated drivers.\nFound 0 partially unannotated drivers.\n")
            result = a.audit(data, spef, report, {"n", "missing_net"}, {"warnings": []})
            self.assertFalse(result["loaded_signal_coverage_complete"])


if __name__ == "__main__":
    unittest.main()
