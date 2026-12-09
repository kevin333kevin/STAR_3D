"""Behavioral checks for independent near-critical cone selection."""

import unittest

from general_reassign.critical_cone_cover import (
    SLOTS, _cover_groups, _near_paths, propose_critical_cone_maps)


SUFFIXES = {"bottom": "_bottom", "upper": "_upper"}


def data_with_cells(*names):
    return {"instances": {name: {"master": "BUF_X1_bottom"}
                          for name in names},
            "masters": {"BUF_X1_bottom": {}, "BUF_X1_upper": {}}}


class ConeCoverTests(unittest.TestCase):
    def test_eight_registered_slots_have_stable_order(self):
        self.assertEqual(SLOTS, tuple(f"C{index}" for index in range(8)))

    def test_near_threshold_is_fixed_B_endpoint_based(self):
        paths = [
            {"endpoint": "e0", "cells": ["a"]},
            {"endpoint": "e0", "cells": ["b"]},
            {"endpoint": "e1", "cells": ["c"]},
            {"endpoint": "e2", "cells": ["d"]},
        ]
        by_endpoint, negative, threshold = _near_paths(
            paths, {"e0": -1.0, "e1": -0.8, "e2": -0.79}, 0.8)
        self.assertEqual(set(by_endpoint), {"e0", "e1"})
        self.assertEqual(len(by_endpoint["e0"]), 2)
        self.assertEqual(len(negative), 3)
        self.assertEqual(threshold, 0.8)

    def test_no_negative_endpoints_charge_all_eight_slots(self):
        by_endpoint, negative, threshold = _near_paths(
            [], {"e0": 0.0, "e1": 0.1}, 0.8)
        self.assertEqual((by_endpoint, negative, threshold), ({}, {}, 0.0))
        descriptors, diagnostics = propose_critical_cone_maps(
            {"dbu": 1000, "instances": {}, "masters": {}, "rows": []},
            [], [], {"e0": 0.0, "e1": 0.1},
            library_paths=[], suffixes=SUFFIXES, eligible=set(),
            protected=set(), capacity_fraction=0.5,
            displacement_cap_um=50, capacity_options={}, options={})
        self.assertEqual(len(descriptors), 8)
        self.assertTrue(all(row["host_failure"]["consumes_attempt"]
                            for row in descriptors))
        self.assertEqual(diagnostics["near_threshold_endpoint_count"], 0)
        self.assertEqual(diagnostics["native_calls"], 0)

    def test_alternative_paths_must_share_the_anchor(self):
        paths = {
            "e0": [
                {"endpoint": "e0", "cells": ["shared", "branch0"],
                 "slack_ns": -1.0, "path_rank": 0},
                {"endpoint": "e0", "cells": ["shared", "branch1"],
                 "slack_ns": -0.99, "path_rank": 1},
            ],
            "e1": [
                {"endpoint": "e1", "cells": ["shared", "branch2"],
                 "slack_ns": -0.9, "path_rank": 2},
            ],
            "e2": [
                {"endpoint": "e2", "cells": ["second", "branch3"],
                 "slack_ns": -0.85, "path_rank": 3},
            ],
        }
        names = {"shared", "second", "branch0", "branch1", "branch2",
                 "branch3"}
        groups, covered, available = _cover_groups(
            data_with_cells(*names), paths,
            {"e0": -1.0, "e1": -0.9, "e2": -0.85},
            eligible=names, protected=set(), suffixes=SUFFIXES,
            max_groups=2, max_trunk_cells=8)
        self.assertEqual([row["anchor"] for row in groups],
                         ["shared", "branch3"])
        self.assertEqual(groups[0]["new_endpoint_count"], 2)
        self.assertEqual(groups[0]["trunk"], ["shared"])
        self.assertEqual(covered, 3)
        self.assertGreaterEqual(available, 3)

    def test_protected_anchor_cannot_cover_endpoint(self):
        paths = {"e0": [{"endpoint": "e0", "cells": ["locked", "free"],
                         "slack_ns": -1.0, "path_rank": 0}]}
        names = {"locked", "free"}
        groups, covered, _ = _cover_groups(
            data_with_cells(*names), paths, {"e0": -1.0},
            eligible=names, protected={"locked"}, suffixes=SUFFIXES,
            max_groups=1, max_trunk_cells=8)
        self.assertEqual(groups[0]["anchor"], "free")
        self.assertEqual(groups[0]["trunk"], ["free"])
        self.assertEqual(covered, 1)

    def test_one_shared_root_can_use_multiple_distinct_group_slots(self):
        paths = {
            endpoint: [{"endpoint": endpoint,
                        "cells": ["a", "b", "c", "d"],
                        "slack_ns": slack, "path_rank": index}]
            for index, (endpoint, slack) in enumerate(
                (("e0", -1.0), ("e1", -0.9)))
        }
        names = {"a", "b", "c", "d"}
        groups, covered, _ = _cover_groups(
            data_with_cells(*names), paths, {"e0": -1.0, "e1": -0.9},
            eligible=names, protected=set(), suffixes=SUFFIXES,
            max_groups=3, max_trunk_cells=1)
        self.assertEqual([row["trunk"] for row in groups],
                         [["a"], ["b"], ["c"]])
        self.assertEqual([row["new_endpoint_count"] for row in groups],
                         [2, 0, 0])
        self.assertEqual(covered, 2)


if __name__ == "__main__":
    unittest.main()
