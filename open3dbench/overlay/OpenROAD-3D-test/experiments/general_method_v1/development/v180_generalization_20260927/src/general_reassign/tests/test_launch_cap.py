import copy
import unittest

from general_reassign.launch_cap import LaunchBoundaries, boundary_signature, nominate, input_load


def row(receiver="r/A", delta=-2.0):
    b = dict(near_receivers=[receiver, "stay/A"], remote_receivers=["far/A"],
             hbt_input_master="bridge", hbt_input_pin="in", hbt_present=True,
             hbt_input_cap_ff=1.7)
    m = dict(b, near_receivers=["stay/A"], remote_receivers=["far/A", receiver])
    return dict(CK_pin="reg/CK", Q_pin="reg/Q", input_transition="rise",
                output_transition="rise", B=b, M=m, delta_direct_input_cap_ff=delta)


def feature(*rows, unknown=None):
    return dict(changed_boundaries=list(rows), unknown_launch_boundaries=unknown or [],
                increased=sum(r["delta_direct_input_cap_ff"] > 0 for r in rows))


def desc(cid, size=3):
    return dict(candidate_id=cid, targets={f"cell{i}": "paired" for i in range(size)})


class NominationTests(unittest.TestCase):
    def test_actual_hbt_cap_sets_cut_direction(self):
        # Bringing a receiver near while removing a cut can increase or
        # decrease direct input cap, depending on the actual HBT input cap.
        self.assertEqual(input_load([2], 0, 0) - input_load([], 1, 0), 2)
        self.assertEqual(input_load([2], 0, 3) - input_load([], 1, 3), -1)

    def test_signature_full_partition_order_polarity_and_hbt(self):
        a = row(); b = copy.deepcopy(a)
        b["B"]["near_receivers"].reverse()
        b["component"] = "generated_renamed_net"
        b["endpoint_incidence"] = ["another_endpoint"]
        self.assertEqual(boundary_signature(a), boundary_signature(b))
        self.assertNotEqual(boundary_signature(a), boundary_signature(row("other/A")))
        for side in ("B", "M"):
            for key, value in (("hbt_input_master", "other"), ("hbt_input_pin", "other"),
                               ("hbt_present", False), ("hbt_input_cap_ff", 0)):
                b = copy.deepcopy(a); b[side][key] = value
                self.assertNotEqual(boundary_signature(a), boundary_signature(b))
        for key in ("CK_pin", "Q_pin", "input_transition", "output_transition"):
            b = copy.deepcopy(a); b[key] = "different"
            self.assertNotEqual(boundary_signature(a), boundary_signature(b))

    def test_only_complete_and_explicit_timing_passed_retires_partition(self):
        nominal, candidate = desc("nominal"), desc("new")
        features = {"old": feature(row()), "new": feature(row())}
        for record in ({"status": "complete"}, {"status": "failed", "timing_passed": True},
                       {"status": "complete", "timing_passed": False}):
            _, event = nominate(features, [candidate], [dict(record, candidate_id="old")], nominal)
            self.assertTrue(event["override"])
        chosen, event = nominate(features, [candidate], [dict(candidate_id="old", status="complete", timing_passed=True)], nominal)
        self.assertIs(chosen, nominal); self.assertFalse(event["override"])

    def test_same_Q_different_receiver_partition_is_new(self):
        n, c = desc("n"), desc("c")
        features = {"old": feature(row()), "c": feature(row("different/A"))}
        _, event = nominate(features, [c], [dict(candidate_id="old", status="complete", timing_passed=True)], n)
        self.assertTrue(event["override"])

    def test_unknown_positive_or_missing_features_fall_back_not_hard_gate(self):
        n, c = desc("n"), desc("c")
        for f in (None, feature(row(), unknown=["missing"]), feature(row(), row("cost/A", 1.0))):
            chosen, event = nominate({"c": f}, [c], [], n)
            self.assertIs(chosen, n); self.assertFalse(event["override"])

    def test_priority_magnitude_size_original_order_and_nominal_tie(self):
        n, a, b = desc("n", 4), desc("a", 3), desc("b", 3)
        fs = {x["candidate_id"]: feature(row()) for x in (n, a, b)}
        chosen, _ = nominate(fs, [b, a, n], [], n)
        self.assertIs(chosen, b)
        n["targets"].pop("cell3")
        chosen, event = nominate(fs, [b, a, n], [], n)
        self.assertIs(chosen, n); self.assertFalse(event["override"])
        fs["a"] = feature(row(delta=-3))
        chosen, _ = nominate(fs, [b, a, n], [], n)
        self.assertIs(chosen, a)

    def test_maximum_is_new_partition_not_already_measured_larger_delta(self):
        n, a, b = desc("n"), desc("a"), desc("b")
        old = row(delta=-10)
        fs = {"old": feature(old), "a": feature(old, row("new/A", -1)),
              "b": feature(row("newer/A", -2))}
        chosen, event = nominate(fs, [a, b], [dict(candidate_id="old", status="complete", timing_passed=True)], n)
        self.assertIs(chosen, b); self.assertEqual(event["priority"][0], -2)

    def test_v35_index_unknown_preserved_by_measure_and_signed_sidecar(self):
        index = LaunchBoundaries.__new__(LaunchBoundaries)
        index.unknown = [{"reason": "unparsed launch"}]
        key = ("reg/CK", "reg/Q", "rise", "rise")
        index.boundaries = {key: {"component": {"key": "logical_net"}, "endpoints": {"end/D"}}}
        base = dict(row()["B"], direct_input_cap_ff=4)
        after = dict(row()["M"], direct_input_cap_ff=2)
        index.base = {key: base}
        index.partition = lambda boundary, targets, transition: after
        measured = index.measure({})
        self.assertEqual(measured["unknown_launch_boundaries"], index.unknown)
        self.assertEqual(measured["changed_boundaries"][0]["delta_direct_input_cap_ff"], -2)
        self.assertIsNone(measured["timing_gain_prediction"])
        n = desc("n"); chosen, event = nominate({"n": measured}, [n], [], n)
        self.assertIs(chosen, n); self.assertFalse(event["override"])

    def test_inputs_unchanged_and_duplicate_tags_do_not_add_gain(self):
        n, c = desc("n"), desc("c")
        fs = {"c": feature(row(), row())}; before = copy.deepcopy(fs)
        _, event = nominate(fs, [c], [], n)
        self.assertEqual(fs, before)
        self.assertEqual(len(event["new_boundary_signatures"]), 1)
        self.assertEqual(event["priority"], (-2.0, 3))
        self.assertIsNone(event["timing_gain_prediction"])


if __name__ == "__main__":
    unittest.main()
