"""Eight-slot packing and fail-closed broad-prefix selection."""

import unittest

from general_reassign.extended_prefix_cover import (
    _group_bundles, propose_featured_extended_prefix_maps)


SUFFIXES = {"bottom": "_bottom", "upper": "_upper"}


class ExtendedPrefixCoverTests(unittest.TestCase):
    def test_tail_groups_pack_into_exactly_eight_ordered_slots(self):
        self.assertEqual(_group_bundles(9),
                         [[0], [1], [2], [3], [4], [5], [6], [7, 8]])
        self.assertEqual(_group_bundles(10),
                         [[0], [1], [2], [3], [4], [5], [6, 7], [8, 9]])
        self.assertEqual(_group_bundles(12),
                         [[0], [1], [2], [3], [4, 5], [6, 7],
                          [8, 9], [10, 11]])
        for count in (9, 10, 11, 12):
            bundles = _group_bundles(count)
            self.assertEqual(len(bundles), 8)
            self.assertEqual([index for bundle in bundles for index in bundle],
                             list(range(count)))

    def test_unsupported_component_count_fails_closed(self):
        for count in (8, 13):
            with self.assertRaises(ValueError):
                _group_bundles(count)

    def test_missing_reported_paths_fall_back_before_native(self):
        descriptors, diagnostics = propose_featured_extended_prefix_maps(
            {"dbu": 1000, "instances": {}, "masters": {}, "rows": []},
            [], [], {"e0": -1.0}, library_paths=[], suffixes=SUFFIXES,
            eligible=set(), protected=set(), capacity_fraction=.5,
            displacement_cap_um=50, capacity_options={}, options={})
        self.assertEqual(len(descriptors), 8)
        self.assertTrue(all(row["host_failure"]["consumes_attempt"]
                            for row in descriptors))
        self.assertFalse(diagnostics["extended_prefix_selector_selected"])
        self.assertIn("incomplete",
                      diagnostics["extended_prefix_selector_reason"])


if __name__ == "__main__":
    unittest.main()
