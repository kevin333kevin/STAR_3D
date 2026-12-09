"""Feature and failover checks for complete first-run path groups."""

import unittest

from general_reassign.prefix_component_cover import (
    _endpoint_completion_counts, _prefix_components,
    propose_featured_cone_maps)


SUFFIXES = {"bottom": "_bottom", "upper": "_upper"}


def data_with_tiers(bottom, upper):
    instances = {
        name: {"master": "BUF_X1_bottom"} for name in bottom}
    instances.update({
        name: {"master": "BUF_X1_upper"} for name in upper})
    return {"instances": instances,
            "masters": {"BUF_X1_bottom": {}, "BUF_X1_upper": {}}}


class PrefixComponentTests(unittest.TestCase):
    def test_shared_branch_closure_forms_disjoint_complete_groups(self):
        data = data_with_tiers(
            {"s0", "s1", "s2", "a", "b", "c", "d"},
            {"u0", "u1", "u2"})
        paths = {
            "e0": [{"cells": ["s0", "a", "b", "u0"]}],
            "e1": [{"cells": ["s1", "a", "c", "u1"]}],
            "e2": [{"cells": ["s2", "d", "u2"]}],
        }
        groups, reason = _prefix_components(
            data, paths, eligible={"a", "b", "c", "d"},
            protected=set(), suffixes=SUFFIXES,
            max_components=8, max_group_cells=16, max_intent=64)
        self.assertIsNone(reason)
        self.assertEqual([row["cells"] for row in groups],
                         [["a", "b", "c"], ["d"]])
        self.assertEqual([row["endpoint_count"] for row in groups],
                         [2, 1])

    def test_partial_prefix_fails_closed_before_capacity_search(self):
        data = data_with_tiers({"s0", "a", "b"}, {"u0"})
        groups, reason = _prefix_components(
            data, {"e0": [{"cells": ["s0", "a", "b", "u0"]}]},
            eligible={"a"}, protected=set(), suffixes=SUFFIXES,
            max_components=8, max_group_cells=16, max_intent=64)
        self.assertIsNone(groups)
        self.assertIn("not fully movable", reason)

    def test_endpoint_with_disjoint_alternatives_counts_only_when_complete(self):
        data = data_with_tiers(
            {"s0", "s1", "s2", "a", "b", "c", "d"},
            {"u0", "u1", "u2"})
        paths = {
            "e0": [
                {"cells": ["s0", "a", "b", "u0"]},
                {"cells": ["s1", "c", "d", "u1"]},
            ],
            "e1": [{"cells": ["s2", "a", "b", "u2"]}],
        }
        groups, reason = _prefix_components(
            data, paths, eligible={"a", "b", "c", "d"},
            protected=set(), suffixes=SUFFIXES,
            max_components=8, max_group_cells=16, max_intent=64)
        self.assertIsNone(reason)
        self.assertEqual([group["endpoints"] for group in groups],
                         [["e0", "e1"], ["e0"]])
        self.assertEqual(_endpoint_completion_counts(groups),
                         ([2, 2], [1, 2]))

    def test_missing_near_path_uses_charged_shared_cone_fallback(self):
        descriptors, diagnostics = propose_featured_cone_maps(
            {"dbu": 1000, "instances": {}, "masters": {}, "rows": []},
            [], [], {"e0": -1.0}, library_paths=[], suffixes=SUFFIXES,
            eligible=set(), protected=set(), capacity_fraction=0.5,
            displacement_cap_um=50, capacity_options={}, options={})
        self.assertEqual(len(descriptors), 8)
        self.assertTrue(all(row["host_failure"]["consumes_attempt"]
                            for row in descriptors))
        self.assertEqual(diagnostics["selected_mechanism"],
                         "critical_cone_cover")
        self.assertIn("incomplete", diagnostics["prefix_selector_reason"])


if __name__ == "__main__":
    unittest.main()
