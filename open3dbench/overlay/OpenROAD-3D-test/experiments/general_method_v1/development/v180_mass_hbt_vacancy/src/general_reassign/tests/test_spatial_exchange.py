import copy
import unittest
from unittest.mock import patch

from general_reassign.explicit_ordinary import apply
from general_reassign.spatial_exchange import (
    _electrical_regions, generate_spatial_exchange_descriptors, plan_identity)
from run_portfolio import policy_config
from general_reassign import workflow


SUFFIXES = {"upper": "_upper", "bottom": "_bottom"}


def fixture():
    masters = {}
    for stem, width in (("T", 4), ("D", 4), ("F", 4)):
        for side in ("upper", "bottom"):
            masters[f"{stem}_{side}"] = {
                "width": width, "height": 1, "site": "s",
                "symmetry_x": 1, "symmetry_y": 1,
                "pins": {"A": {"io": "INPUT"}, "Y": {"io": "OUTPUT"}},
            }

    def inst(name, master, x, *, locked=False):
        return {"name": name, "master": master, "xy": [x, 0],
                "box": [x, 0, x + masters[master]["width"], 1],
                "orient": "R0", "status": "LOCKED" if locked else "PLACED",
                "dont_touch": locked, "sequential": False, "block": False}

    data = {
        "dbu": 1, "die": [0, 0, 8, 2], "core": [0, 0, 8, 2],
        "masters": masters, "nets": {}, "hbt_pins": {},
        "rows": [{"name": "r", "site": "s", "box": [0, 0, 8, 1],
                  "origin": [0, 0], "spacing": 1, "orient": "R0",
                  "site_height": 1, "symmetry_x": 1, "symmetry_y": 1}],
        "instances": {
            "target": inst("target", "T_upper", 0),
            "donor": inst("donor", "D_bottom", 0),
            "fixed_bottom": inst("fixed_bottom", "F_bottom", 4, locked=True),
            "fixed_upper": inst("fixed_upper", "F_upper", 4, locked=True),
        },
    }
    descriptor = {
        "candidate_id": "electrical", "family": "joint_partition",
        "targets": {"target": "T_bottom"}, "lane": "wns", "lane_score": 1,
        "joint_partition_evidence": {
            "logical_component": "opaque_component",
            "window_selection_lane": "wns",
        },
    }
    return data, descriptor


def options(**overrides):
    result = {
        "max_regions": 8, "max_electrical_cells": 6,
        "max_exchange_cells": 6, "max_cells": 12,
        "state_cap": 32768, "descriptor_cap": 32,
        "variants_per_region": 4, "donor_radius_um": 50,
        "cpu_seconds": 30,
        "additional_memory_mib": 512,
    }
    result.update(overrides)
    return result


def pair_fixture():
    data, descriptor = fixture()
    for side in ("upper", "bottom"):
        data["masters"][f"T_{side}"]["width"] = 8
        data["masters"][f"E_{side}"] = copy.deepcopy(data["masters"][f"D_{side}"])
    data["instances"] = {
        "target": {**data["instances"]["target"], "box": [0, 0, 8, 1]},
        "donor_left": {**data["instances"]["donor"], "name": "donor_left"},
        "donor_right": {**data["instances"]["donor"], "name": "donor_right",
                        "master": "E_bottom", "xy": [4, 0], "box": [4, 0, 8, 1]},
    }
    return data, descriptor


class SpatialExchangeTests(unittest.TestCase):
    def generate(self, protected=(), **bounds):
        data, descriptor = fixture()
        return data, generate_spatial_exchange_descriptors(
            data, [descriptor], eligible={"target", "donor"},
            protected=set(protected), suffixes=SUFFIXES,
            capacity_fraction={"upper": 1.0, "bottom": 1.0},
            displacement_cap_um=5, options=options(**bounds),
            # With no movable same-tier neighbors, the electrical-only map is
            # locally blocked; the simultaneous tier exchange is feasible.
            ordinary_options={"search_radius_um": 5, "max_neighbor_cells": 0,
                              "max_rows": 8, "allow_reorientation": True})

    def test_global_area_legal_local_block_uses_explicit_two_tier_exchange(self):
        data, result = self.generate()
        self.assertEqual(len(result["descriptors"]), 1)
        descriptor = result["descriptors"][0]
        self.assertEqual(set(descriptor["targets"]), {"target", "donor"})
        evidence = descriptor["joint_partition_evidence"]
        self.assertEqual(evidence["spatial_donors"], ["donor"])
        self.assertTrue(evidence["spatial_donor_selected_without_capacity_excess"])
        certificate = descriptor["explicit_ordinary_plan"]
        self.assertEqual(certificate["identity"],
                         plan_identity(descriptor["targets"], certificate["placements"]))
        topology = copy.deepcopy(data)
        for name, master in descriptor["targets"].items():
            topology["instances"][name]["master"] = master
        placement = apply(data, topology, descriptor["targets"], certificate,
                          suffixes=SUFFIXES, displacement_cap_um=5)
        self.assertTrue(placement["row_audit"]["passed"])
        self.assertFalse(placement["ordinary_scope"]["repacked"])
        self.assertEqual(placement["instances"]["target"]["xy"], [0, 0])
        self.assertEqual(placement["instances"]["donor"]["xy"], [0, 0])

    def test_protected_donor_cannot_be_used(self):
        _, result = self.generate(protected={"donor"})
        self.assertEqual(result["descriptors"], [])
        self.assertGreater(result["failures"]["placement"], 0)

    def test_two_donor_cardinality_gets_a_real_attempt(self):
        data, descriptor = pair_fixture()
        result = generate_spatial_exchange_descriptors(
            data, [descriptor], eligible={"target", "donor_left", "donor_right"},
            protected=set(), suffixes=SUFFIXES,
            capacity_fraction={"upper": 1.0, "bottom": 1.0},
            displacement_cap_um=5, options=options(),
            ordinary_options={"search_radius_um": 5, "max_neighbor_cells": 0,
                              "max_rows": 8, "allow_reorientation": True})
        pair = next(row for row in result["descriptors"]
                    if len(row["joint_partition_evidence"]["spatial_donors"]) == 2)
        self.assertEqual(set(pair["joint_partition_evidence"]["spatial_donors"]),
                         {"donor_left", "donor_right"})
        self.assertEqual(set(pair["targets"]), {"target", "donor_left", "donor_right"})

    def test_state_bound_and_geometry_are_part_of_identity(self):
        _, result = self.generate(state_cap=1)
        self.assertLessEqual(result["states_expanded"], 1)
        placements = {"x": {"master": "T_bottom", "xy": [0, 0], "orient": "R0"}}
        shifted = copy.deepcopy(placements)
        shifted["x"]["xy"] = [1, 0]
        self.assertNotEqual(plan_identity({"x": "T_bottom"}, placements),
                            plan_identity({"x": "T_bottom"}, shifted))

    def test_plan_tampering_and_undeclared_repacking_are_rejected(self):
        data, result = self.generate()
        descriptor = result["descriptors"][0]
        topology = copy.deepcopy(data)
        for name, master in descriptor["targets"].items():
            topology["instances"][name]["master"] = master
        bad = copy.deepcopy(descriptor["explicit_ordinary_plan"])
        bad["placements"]["target"]["xy"] = [1, 0]
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            apply(data, topology, descriptor["targets"], bad,
                  suffixes=SUFFIXES, displacement_cap_um=5)

    def test_regions_are_distinct_and_lane_balanced_before_variants(self):
        data, base = fixture()
        descriptors = []
        lanes = ("coverage", "wns", "weighted_stage")
        for component in range(10):
            for variant in range(3):
                row = copy.deepcopy(base)
                row["candidate_id"] = f"c{component}v{variant}"
                row["joint_partition_evidence"].update(
                    logical_component=f"component{component}",
                    window_selection_lane=lanes[component % len(lanes)],
                    driver_moved=bool(variant % 2),
                    receiver_subset=("none", "some", "all")[variant])
                descriptors.append(row)
        regions = _electrical_regions(data, descriptors, 8, 6, 4)
        self.assertEqual(len(regions), 8)
        self.assertEqual(len({row["component"] for row in regions}), 8)
        self.assertEqual({row["lane"] for row in regions}, set(lanes))
        self.assertTrue(all(len(row["alternatives"]) >= 3 for row in regions))

    def test_endpoint_coloring_policy_retains_capacity_and_binds_helper_limits(self):
        common = {"search": {
            "capacity_compensation": {"beam_width": 8, "branch_width": 16,
                                      "max_donors": 16, "variants_per_seed": 4},
            "paired_closure": {"enabled": True}, "endpoint_bulk": {"enabled": True},
            "direct_launch_exploration": {"enabled": True},
            "electrical_rank": {"enabled": True}}}
        config = policy_config(common, "grt_endpoint_coloring")
        self.assertIsInstance(config["search"]["capacity_compensation"], dict)
        load = config["search"]["endpoint_coloring"]
        self.assertEqual(load["helper_cpu_seconds"], 60)
        self.assertEqual(load["helper_memory_mib"], 1024)
        self.assertEqual(load["states_per_role"], 2048)
        self.assertEqual(load["beam_width"], 16)
        self.assertEqual(load["children_per_state"], 16)
        self.assertEqual(load["arcs_per_context"], 192)
        self.assertEqual(load["variables_per_context"], 160)
        self.assertEqual(load["delay_driver_reserve"], 40)

    def test_initial_capacity_expansion_cannot_rewrite_or_merge_explicit_plans(self):
        explicit = {"candidate_id": "physical_a", "targets": {"x": "X_upper"},
                    "explicit_ordinary_plan": {"identity": "pose_a"}}
        ordinary = {"candidate_id": "ordinary", "targets": {"y": "Y_upper"}}
        pool = {"eligible_cells": ["x", "y"], "descriptors": [explicit, ordinary]}
        replacement = {"candidate_id": "expanded", "targets": {"y": "Y_upper", "z": "Z_bottom"}}
        with patch.object(workflow, "expand_capacity_descriptors",
                          return_value={**pool, "descriptors": [replacement]}) as expand:
            result = workflow._expand_initial_capacity_preserving_explicit(
                {}, pool, {}, entry={}, options={"beam_width": 1}, cap=8)
        self.assertEqual(result["descriptors"], [explicit, replacement])
        self.assertEqual(expand.call_args.args[1]["descriptors"], [ordinary])
        self.assertEqual(result["explicit_plan_capacity_bypass_count"], 1)
        self.assertEqual(result["timing_geometry_host_failure_bypass_count"], 0)
        self.assertFalse(result["explicit_plan_targets_mutated"])

    def test_initial_capacity_expansion_preserves_timing_geometry_failure_slots(self):
        failures = [{"candidate_id": f"host_{member}",
                     "family": "timing_geometry",
                     "targets": {"x": "X_upper"},
                     "host_failure": {"reason": "injected"},
                     "timing_geometry_evidence": {"pair_index": 0,
                                                    "member_index": member}}
                    for member in range(2)]
        pool = {"eligible_cells": ["x"], "descriptors": failures}
        with patch.object(workflow, "expand_capacity_descriptors") as expand:
            result = workflow._expand_initial_capacity_preserving_explicit(
                {}, pool, {}, entry={}, options={"beam_width": 1}, cap=8)
        expand.assert_not_called()
        self.assertEqual(result["descriptors"], failures)
        self.assertEqual(result["timing_geometry_host_failure_bypass_count"], 2)


if __name__ == "__main__":
    unittest.main()
