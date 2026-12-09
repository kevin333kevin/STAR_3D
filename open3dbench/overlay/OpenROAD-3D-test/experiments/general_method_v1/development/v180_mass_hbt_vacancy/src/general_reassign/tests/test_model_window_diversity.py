import copy
import unittest

from general_reassign.electrical.model_window import compose_window


def descriptor(name, seed, score):
    return {'candidate_id': name, 'capacity_seed_id': seed, 'family': 'endpoint_fm',
            'lane': 'wns', 'lane_score': score, 'bulk_evidence': {'enabled': True},
            'targets': {name: 'cell_upper'}}


class WindowTests(unittest.TestCase):
    def test_untried_primary_shapes_precede_repeated_donor_variants(self):
        nominal = descriptor('large', 'A', 100)
        pending = [descriptor('large2', 'A', 100), descriptor('mid1', 'B', 90),
                   descriptor('mid2', 'B', 90), descriptor('small', 'C', 80),
                   descriptor('tiny', 'D', 70)]
        original = copy.deepcopy(pending)
        window = compose_window(nominal, pending, [], {}, 4)
        self.assertEqual([d['capacity_seed_id'] for d in window], ['A', 'B', 'C', 'D'])
        self.assertEqual(pending, original)

    def test_real_history_remains_more_important_than_forcing_all_seeds(self):
        old = descriptor('old', 'C', 1000)
        records = [{'candidate_id': str(i), 'descriptor': old, 'status': 'failed'} for i in range(3)]
        nominal = descriptor('a', 'A', 100)
        pending = [descriptor('a2', 'A', 100), descriptor('b', 'B', 90), old]
        original = copy.deepcopy(records)
        window = compose_window(nominal, pending, records, {}, 3)
        self.assertEqual([d['capacity_seed_id'] for d in window], ['A', 'B', 'A'])
        self.assertEqual(records, original)

    def test_no_padding_or_extra_model_opportunities(self):
        nominal = descriptor('a', 'A', 100)
        alternative = descriptor('a2', 'A', 100)
        self.assertEqual(compose_window(nominal, [alternative], [], {}, 1), [nominal])
        self.assertEqual(compose_window(nominal, [alternative], [], {}, 4), [nominal, alternative])


if __name__ == '__main__':
    unittest.main()
