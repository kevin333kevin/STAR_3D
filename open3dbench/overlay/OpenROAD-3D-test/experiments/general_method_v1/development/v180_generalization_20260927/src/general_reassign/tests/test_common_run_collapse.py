"""Ordered common-run extraction and fail-closed feature selection."""

import unittest

from general_reassign.common_run_collapse import (
    _complete_shared_runs, propose_featured_common_run_maps)


SUFFIXES = {"bottom": "_bottom", "upper": "_upper"}


def data_with_tiers(bottom, upper):
    instances = {name: {"master": "BUF_X1_bottom"} for name in bottom}
    instances.update({name: {"master": "BUF_X1_upper"} for name in upper})
    return {"instances": instances,
            "masters": {"BUF_X1_bottom": {}, "BUF_X1_upper": {}}}


class CommonRunCollapseTests(unittest.TestCase):
    def test_shared_prefix_discards_partial_last_run(self):
        data = data_with_tiers(
            {"s", "a", "b", "c", "x", "y"}, {"u", "v"})
        paths = {
            "e0": [{"cells": ["s", "a", "u", "b", "v", "c", "x"]}],
            "e1": [{"cells": ["s", "a", "u", "b", "v", "c", "y"]}],
        }
        runs, reason = _complete_shared_runs(
            data, paths, suffixes=SUFFIXES,
            eligible={"a", "u", "b", "v", "c"}, protected=set())
        self.assertIsNone(reason)
        self.assertEqual([(run["tier"], run["cells"]) for run in runs],
                         [("bottom", ["a"]), ("upper", ["u"]),
                          ("bottom", ["b"]), ("upper", ["v"])])

    def test_missing_path_evidence_falls_back_before_native(self):
        descriptors, diagnostics = propose_featured_common_run_maps(
            {"dbu": 1000, "instances": {}, "masters": {}, "rows": []},
            [], [], {"e0": -1.0}, library_paths=[], suffixes=SUFFIXES,
            eligible=set(), protected=set(), capacity_fraction=.5,
            displacement_cap_um=50, capacity_options={}, options={})
        self.assertEqual(len(descriptors), 8)
        self.assertTrue(all(row["host_failure"]["consumes_attempt"]
                            for row in descriptors))
        self.assertFalse(diagnostics["common_run_selector_selected"])
        self.assertIn("incomplete",
                      diagnostics["common_run_selector_reason"])


if __name__ == "__main__":
    unittest.main()
