import copy
from pathlib import Path
import tempfile
import unittest

from general_reassign.geometry_contract import ordinary_ledger
from general_reassign.placement import physical_audit
from general_reassign.tests.test_local_row_pack import fixture
from general_reassign.tier_dpl import (audit_merged_ordinary,
                                       merge_legalized_poses, read_poses,
                                       retained_cells)
from general_reassign.workflow import GeneralReassignWorkflow


SUFFIXES = {"upper": "_upper", "bottom": "_bottom"}


def pose(instance, x):
    width = instance["box"][2] - instance["box"][0]
    height = instance["box"][3] - instance["box"][1]
    return {"name": instance["name"], "master": instance["master"],
            "xy": [x, 0], "orient": "R0", "box": [x, 0, x + width, height]}


class TierDplTest(unittest.TestCase):
    def test_fixed_macro_keeps_exact_pose_without_a_standard_cell_row(self):
        before, topology = fixture()
        before["masters"]["MEM_upper"] = {
            "width": 5, "height": 3, "site": "", "block": True}
        before["instances"]["macro"] = {
            "name": "macro", "master": "MEM_upper", "type": "BLOCK",
            "block": True, "xy": [0, 2], "box": [0, 2, 5, 5],
            "orient": "R0", "status": "FIRM"}
        topology = copy.deepcopy(before)
        topology["instances"]["t"]["master"] = "T_bottom"
        maps = {"bottom": {}, "upper": {"macro": {
            "name": "macro", "master": "MEM_upper", "xy": [0, 2],
            "box": [0, 2, 5, 5], "orient": "R0"}}}
        for name, x in (("a", 0), ("b", 3), ("c", 6), ("t", 9)):
            maps["bottom"][name] = pose(topology["instances"][name], x)
        placement = merge_legalized_poses(
            before, topology, {"t": "T_bottom"}, maps,
            suffixes=SUFFIXES, displacement_cap_um=5)
        self.assertEqual(placement["instances"]["macro"],
                         before["instances"]["macro"])
        self.assertTrue(audit_merged_ordinary(
            {**topology, "instances": placement["instances"]},
            suffixes=SUFFIXES)["passed"])
        moved = copy.deepcopy(maps)
        moved["upper"]["macro"].update(xy=[1, 2], box=[1, 2, 6, 5])
        with self.assertRaisesRegex(ValueError, "changed a fixed block"):
            merge_legalized_poses(
                before, topology, {"t": "T_bottom"}, moved,
                suffixes=SUFFIXES, displacement_cap_um=5)

    def test_tier_dpl_script_is_installed_in_search_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/general_reassign"
            source.mkdir(parents=True)
            search_names = ("inventory.tcl", "placement_sta.tcl",
                            "pin_geometry.tcl", "tier_dpl.tcl")
            evaluation_names = ("inventory.tcl", "route_global.tcl",
                "route_detail.tcl", "route_rcx.tcl", "sta_final.tcl",
                "spef_guard.tcl")
            for name in set(search_names) | set(evaluation_names):
                (source / name).write_text("# " + name + "\n")
            workflow = GeneralReassignWorkflow.__new__(
                GeneralReassignWorkflow)
            workflow.work_root = root
            workflow.search_program = root / "src/search_runtime"
            workflow.evaluation_program = root / "src/evaluation_runtime"
            workflow._prepare_programs()
            self.assertTrue((workflow.search_program /
                             "tier_dpl.tcl").is_file())
            self.assertEqual((workflow.search_program /
                "tier_dpl.tcl").read_text(), "# tier_dpl.tcl\n")

    def test_simultaneous_opposite_moves_may_overlap_on_both_dies_before_dpl(self):
        masters = {
            "BUF_bottom": {"width": 3, "height": 1, "site": "s"},
            "BUF_upper": {"width": 3, "height": 1, "site": "s"},
        }

        def instance(name, master, x):
            return {"name": name, "master": master, "xy": [x, 0],
                    "box": [x, 0, x + 3, 1], "orient": "R0",
                    "status": "PLACED"}

        before = {
            "dbu": 1, "die": [0, 0, 15, 5], "core": [0, 0, 15, 5],
            "masters": masters, "nets": {}, "hbt_pins": {},
            "rows": [{"name": "r", "site": "s", "box": [0, 0, 15, 1],
                      "origin": [0, 0], "spacing": 1, "orient": "R0",
                      "site_height": 1}],
            "instances": {
                "a": instance("a", "BUF_bottom", 0),
                "b": instance("b", "BUF_bottom", 4),
                "u": instance("u", "BUF_upper", 4),
                "v": instance("v", "BUF_upper", 0),
            },
        }
        topology = copy.deepcopy(before)
        topology["instances"]["a"]["master"] = "BUF_upper"
        topology["instances"]["u"]["master"] = "BUF_bottom"
        # a/v overlap on upper and u/b overlap on bottom at this point.
        targets = {"a": "BUF_upper", "u": "BUF_bottom"}
        maps = {
            "bottom": {
                "b": pose(topology["instances"]["b"], 4),
                "u": pose(topology["instances"]["u"], 0),
            },
            "upper": {
                "v": pose(topology["instances"]["v"], 0),
                "a": pose(topology["instances"]["a"], 4),
            },
        }
        placement = merge_legalized_poses(
            before, topology, targets, maps, suffixes=SUFFIXES,
            protected={"b", "v"}, displacement_cap_um=5)
        ledger = ordinary_ledger(before, topology, placement, targets, SUFFIXES)
        after = {**topology, "instances": placement["instances"]}
        audit = physical_audit(
            before, after, suffixes=SUFFIXES, targets=targets,
            displacement_cap_um=5,
            capacity_fraction={"upper": 1.0, "bottom": 1.0},
            hbt_budget_um=10, ordinary_records=ledger,
            protected_instances={"b", "v"})
        self.assertTrue(audit["passed"], audit)
        self.assertEqual(set(ledger), {"a", "u"})
        self.assertTrue(placement["ordinary_scope"][
            "both_dies_legalized_independently"])

    def test_both_dies_may_start_overlapped_then_merge_legal_dpl_poses(self):
        before, topology = fixture()
        # t keeps its B origin after changing die and overlaps b on bottom.
        self.assertEqual(topology["instances"]["t"]["box"], [4, 0, 8, 1])
        maps = {"bottom": {}, "upper": {}}
        for name, x in (("a", 0), ("b", 3), ("c", 6), ("t", 9)):
            maps["bottom"][name] = pose(topology["instances"][name], x)
        placement = merge_legalized_poses(
            before, topology, {"t": "T_bottom"}, maps,
            suffixes=SUFFIXES, protected={"a"}, displacement_cap_um=5)
        ledger = ordinary_ledger(
            before, topology, placement, {"t": "T_bottom"}, SUFFIXES)
        self.assertEqual(set(ledger), {"b", "c", "t"})
        self.assertTrue(placement["ordinary_scope"][
            "temporary_same_tier_overlap_allowed"])
        after = {**topology, "instances": placement["instances"]}
        audit = physical_audit(
            before, after, suffixes=SUFFIXES,
            targets={"t": "T_bottom"}, displacement_cap_um=5,
            capacity_fraction={"upper": 0.8, "bottom": 0.8},
            hbt_budget_um=10, ordinary_records=ledger,
            protected_instances={"a"})
        self.assertTrue(audit["passed"], audit)

    def test_pre_hbt_gate_rejects_overlap_on_either_die_and_ignores_hbts(self):
        before, topology = fixture()
        clean = copy.deepcopy(topology)
        clean["instances"]["t"].update(xy=[11, 0], box=[11, 0, 15, 1])
        clean["instances"]["u"] = {
            "name": "u", "master": "T_upper", "xy": [0, 0],
            "box": [0, 0, 4, 1], "orient": "R0", "status": "PLACED"}
        clean["instances"]["v"] = {
            "name": "v", "master": "T_upper", "xy": [5, 0],
            "box": [5, 0, 9, 1], "orient": "R0", "status": "PLACED"}
        # HBT geometry is intentionally unfinished and must not contaminate the
        # ordinary-only pre-repair gate.
        clean["masters"]["HBT_TOPIN"] = {
            "width": 1, "height": 1, "site": ""}
        clean["instances"]["h"] = {
            "name": "h", "master": "HBT_TOPIN", "xy": [3, 0],
            "box": [3, 0, 4, 1], "orient": "R0", "status": "PLACED"}
        self.assertTrue(audit_merged_ordinary(
            clean, suffixes=SUFFIXES)["passed"])

        bottom_overlap = copy.deepcopy(clean)
        bottom_overlap["instances"]["t"].update(
            xy=[4, 0], box=[4, 0, 8, 1])
        bottom_audit = audit_merged_ordinary(
            bottom_overlap, suffixes=SUFFIXES)
        self.assertFalse(bottom_audit["passed"])
        self.assertTrue(any("same-tier overlap" in error
                            for error in bottom_audit["errors"]))

        upper_overlap = copy.deepcopy(clean)
        upper_overlap["instances"]["v"].update(
            xy=[0, 0], box=[0, 0, 4, 1])
        upper_audit = audit_merged_ordinary(
            upper_overlap, suffixes=SUFFIXES)
        self.assertFalse(upper_audit["passed"])
        self.assertTrue(any("same-tier overlap" in error
                            for error in upper_audit["errors"]))

    def test_incomplete_partition_and_protected_motion_fail_closed(self):
        before, topology = fixture()
        maps = {"bottom": {}, "upper": {}}
        for name, x in (("a", 0), ("b", 3), ("c", 6), ("t", 9)):
            maps["bottom"][name] = pose(topology["instances"][name], x)
        missing = copy.deepcopy(maps)
        del missing["bottom"]["b"]
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            merge_legalized_poses(
                before, topology, {"t": "T_bottom"}, missing,
                suffixes=SUFFIXES, protected={"a"}, displacement_cap_um=5)
        moved = copy.deepcopy(maps)
        moved["bottom"]["a"] = pose(topology["instances"]["a"], 1)
        with self.assertRaisesRegex(ValueError, "protected/fixed"):
            merge_legalized_poses(
                before, topology, {"t": "T_bottom"}, moved,
                suffixes=SUFFIXES, protected={"a"}, displacement_cap_um=5)

    def test_pose_names_are_hex_and_all_retained_masks_are_collected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "poses.tsv"
            path.write_text(
                "# general_reassign_tier_dpl_poses_v1\n"
                "P\t752f31\t545f7570706572\t1\t2\tR0\t1\t2\t5\t3\n")
            parsed = read_poses(path)
        self.assertEqual(parsed["u/1"]["master"], "T_upper")
        descriptor = {
            "native_repair_evidence": {"hard_retained_B_cells": ["a"]},
            "endpoint_coloring_evidence": {
                "hard_retained_B_cells": ["b"],
                "hard_retained_context_cells": ["c"]},
            "response_union_evidence": {"builder_evidence": {
                "hard_retained_B_cells": ["d"]}},
        }
        self.assertEqual(retained_cells(descriptor), {"a", "b", "c", "d"})


if __name__ == "__main__":
    unittest.main()
