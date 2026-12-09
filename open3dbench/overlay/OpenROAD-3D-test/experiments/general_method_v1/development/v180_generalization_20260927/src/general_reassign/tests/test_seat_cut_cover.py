import unittest
from unittest.mock import patch

from general_reassign.seat_cut_cover import (
    _exact_atom, _paired_record, _row_index, build_seat_domains,
    certify_occupied_seat_map, propose_seat_cut_maps)
from general_reassign.seat_cut_helper import solve_case
from general_reassign.seat_cut_helper import whole_map_cut


SUFFIXES = {"bottom": "_bottom", "upper": "_upper"}


def fixture(pair_count=8):
    masters = {}
    for base in ("A", "R"):
        for side in ("upper", "bottom"):
            masters[f"{base}_{side}"] = {
                "name": f"{base}_{side}", "width": 10, "height": 10,
                "site": "S", "origin": [0, 0], "symmetry_x": 1,
                "symmetry_y": 1, "symmetry_r90": 0,
                "pins": {"A": {"io": "INPUT"}, "Z": {"io": "OUTPUT"}},
            }
    rows = [{"name": "row", "site": "S", "box": [0, 0, 10000, 10],
             "origin": [0, 0], "spacing": 10, "orient": "R0",
             "site_width": 10, "site_height": 10,
             "symmetry_x": 1, "symmetry_y": 1, "symmetry_r90": 0}]
    instances = {}
    for index in range(pair_count):
        for side, x in (("upper", index * 40), ("bottom", index * 40 + 20)):
            name = f"{side[0]}{index}"
            instances[name] = {
                "name": name, "master": f"A_{side}", "type": "CORE",
                "xy": [x, 0], "box": [x, 0, x + 10, 10],
                "orient": "R0", "status": "PLACED", "module": "",
                "dont_touch": False, "sequential": False, "block": False,
            }
    data = {"dbu": 1, "core": [0, 0, 10000, 10],
            "die": [0, 0, 10000, 10], "instances": instances,
            "masters": masters, "rows": rows, "nets": {}, "hbt_pins": {}}
    paths = [{"mode": "max", "endpoint": f"ep{index}",
              "startpoint": f"launch{index % 2}", "path_rank": index + 1,
              "cells": [f"u{index}"],
              "arcs": [{"instance": f"u{index}", "delay_ns": .1 + index / 100}]}
             for index in range(pair_count)]
    slacks = {f"ep{index}": -1.0 + index / 100 for index in range(pair_count)}
    return data, paths, slacks


class SeatCutCoverTest(unittest.TestCase):
    def test_host_budget_exhaustion_binds_and_charges_all_eight_slots(self):
        data, paths, slacks = fixture(2)
        descriptors, diagnostics = propose_seat_cut_maps(
            data, paths, slacks, suffixes=SUFFIXES,
            eligible=set(data["instances"]), protected=set(),
            displacement_cap_um=50,
            options={"max_inventory_instances": 1})
        self.assertEqual([row["seat_cut_evidence"]["slot"]
                          for row in descriptors],
                         ["C0", "J0", "C1", "J1", "C2", "J2", "C3", "J3"])
        self.assertTrue(all(row["host_failure"]["reason"].startswith(
            "host_budget_exceeded:") for row in descriptors))
        self.assertTrue(diagnostics["host_budget_exceeded"])
        self.assertEqual(diagnostics["resource"], "inventory_instances")
        self.assertEqual(diagnostics["observed"], 4)
        self.assertEqual(diagnostics["cap"], 1)

    def test_whole_map_cut_includes_independent_donor_component(self):
        data, paths, slacks = fixture(2)
        data["nets"] = {
            "path_net": {"name": "path_net", "sigtype": "SIGNAL", "pins": [
                {"kind": "I", "name": "u0", "pin": "Z", "io": "OUTPUT"},
                {"kind": "I", "name": "u1", "pin": "A", "io": "INPUT"}]},
            "donor_net": {"name": "donor_net", "sigtype": "SIGNAL", "pins": [
                {"kind": "I", "name": "b0", "pin": "Z", "io": "OUTPUT"},
                {"kind": "I", "name": "b1", "pin": "A", "io": "INPUT"}]},
        }
        domain = build_seat_domains(
            data, paths[:1], slacks, suffixes=SUFFIXES,
            eligible=set(data["instances"]), protected=set(),
            displacement_cap_um=50, options={})
        atom = next(row for row in domain["atoms"]
                    if set(row["members"]) == {"u0", "b0"})
        self.assertEqual(set(atom["groups"]), {"path_net", "donor_net"})
        cut = whole_map_cut([atom], domain["groups"])
        self.assertEqual(cut["affected_complete_components"], 2)
        self.assertEqual(cut["changed_cut_components"], 2)
        self.assertEqual(cut["unknown_components"], 0)
        self.assertEqual({row["component"] for row in cut["rows"]},
                         {"path_net", "donor_net"})

    def test_helper_never_overshoots_state_cap_before_replacement(self):
        atoms = [{"atom_id": f"a{index}", "members": [f"l{index}", f"r{index}"],
                  "supported_endpoints": {"ep": 1.0}, "groups": [],
                  "distance_dbu": index, "unknown_donor_path_count": 0}
                 for index in range(8)]
        endpoints = {"ep": {"debt_ns": 1.0, "slack_ns": -1.0,
                             "launch_group": "launch"}}
        result = solve_case(
            atoms, endpoints, {}, "wns_geometry", 8,
            {"beam_width": 4, "children_per_state": 4,
             "states_per_case": 5, "control_atoms": 2}, 0, set(), set())
        self.assertLessEqual(result["states_charged"], 5)

    def test_reciprocal_certificate_preserves_rectangles_and_both_members(self):
        data, _, _ = fixture(1)
        rows = _row_index(data)
        eligible = set(data["instances"])
        left = _paired_record(data, "u0", SUFFIXES, eligible, set(), rows)
        right = _paired_record(data, "b0", SUFFIXES, eligible, set(), rows)
        atom = _exact_atom(left, right, data, SUFFIXES, 50)
        self.assertIsNotNone(atom)
        targets, certificate, _ = certify_occupied_seat_map(
            data, [atom], slot="C0", case="wns_geometry", role="control")
        self.assertEqual(set(targets), {"u0", "b0"})
        self.assertEqual(certificate["placements"]["u0"]["xy"], [20, 0])
        self.assertEqual(certificate["placements"]["b0"]["xy"], [0, 0])
        self.assertTrue(certificate["solver"]["ordinary_occupancy_rectangles_exact"])

    def test_origin_mismatch_and_protection_remove_atom(self):
        data, paths, slacks = fixture(1)
        data["masters"]["A_bottom"]["origin"] = [1, 0]
        domain = build_seat_domains(
            data, paths, slacks, suffixes=SUFFIXES,
            eligible=set(data["instances"]), protected=set(),
            displacement_cap_um=50, options={})
        self.assertEqual(domain["atoms"], [])
        data["masters"]["A_bottom"]["origin"] = [0, 0]
        domain = build_seat_domains(
            data, paths, slacks, suffixes=SUFFIXES,
            eligible=set(data["instances"]), protected={"b0"},
            displacement_cap_um=50, options={})
        self.assertEqual(domain["atoms"], [])

    def test_shared_seat_conflict_is_rejected(self):
        data, _, _ = fixture(2)
        rows = _row_index(data); eligible = set(data["instances"])
        records = {name: _paired_record(data, name, SUFFIXES, eligible, set(), rows)
                   for name in data["instances"]}
        one = _exact_atom(records["u0"], records["b0"], data, SUFFIXES, 50)
        two = _exact_atom(records["u0"], records["b1"], data, SUFFIXES, 100)
        with self.assertRaisesRegex(ValueError, "shared member"):
            certify_occupied_seat_map(data, [one, two], slot="J0",
                                      case="wns_geometry", role="joint")

    def test_fixed_eight_slots_are_bound_and_helper_failure_is_charged(self):
        data, paths, slacks = fixture(8)
        options = {"max_representative_paths": 256, "max_path_stages": 16384,
                   "max_variables": 256, "partners_per_variable": 16,
                   "max_atoms": 4096, "component_terminal_cap": 4096,
                   "beam_width": 16, "children_per_state": 16,
                   "states_per_case": 16384, "control_atoms": 4,
                   "helper_memory_mib": 1024, "helper_cpu_seconds": 60,
                   "helper_wall_seconds": 80,
                   "max_helper_io_bytes": 67108864}
        descriptors, _ = propose_seat_cut_maps(
            data, paths, slacks, suffixes=SUFFIXES,
            eligible=set(data["instances"]), protected=set(),
            displacement_cap_um=50, options=options)
        self.assertEqual([row["seat_cut_evidence"]["slot"] for row in descriptors],
                         ["C0", "J0", "C1", "J1", "C2", "J2", "C3", "J3"])
        self.assertEqual(len(descriptors), 8)
        self.assertTrue(all(row.get("host_failure") or
                            row["seat_cut_evidence"]["predicted_relief_ns"] is None
                            for row in descriptors))
        with patch("general_reassign.seat_cut_cover._run_helper",
                   return_value={"status": "helper_timeout", "cases": []}):
            failed, _ = propose_seat_cut_maps(
                data, paths, slacks, suffixes=SUFFIXES,
                eligible=set(data["instances"]), protected=set(),
                displacement_cap_um=50, options=options)
        self.assertEqual(len(failed), 8)
        self.assertTrue(all(row["host_failure"]["reason"] == "helper_timeout"
                            for row in failed))


if __name__ == "__main__":
    unittest.main()
