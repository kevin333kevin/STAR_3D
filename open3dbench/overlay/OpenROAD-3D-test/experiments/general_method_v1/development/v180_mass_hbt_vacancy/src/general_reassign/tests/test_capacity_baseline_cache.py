import unittest
from general_reassign.capacity_boundaries import CapacityBoundaries


def scene():
    def pin(n, io):
        return {'kind': 'I', 'name': n, 'pin': io, 'io': io}
    return {'instances': {n: {'master': n + '_hi'} for n in 'abcd'},
            'nets': {'ab': {'sigtype': 'SIGNAL', 'pins': [pin('a', 'OUTPUT'), pin('b', 'INPUT')]},
                     'cd': {'sigtype': 'SIGNAL', 'pins': [pin('c', 'OUTPUT'), pin('d', 'INPUT')]}},
            'hbt_pins': {}}


class CacheTests(unittest.TestCase):
    def test_baseline_cache_cannot_override_neighbor_interaction(self):
        index = CapacityBoundaries(scene(), {'upper': '_hi', 'bottom': '_lo'})
        baseline = index.marginal('a', index.context({}))
        self.assertEqual(baseline['delta'], 1)
        baseline['delta'] = 999  # Returned observations do not mutate cache.
        self.assertEqual(index.marginal('a', index.context({'c': 'c_lo'}))['delta'], 1)
        self.assertEqual(index.marginal('a', index.context({'b': 'b_lo'}))['delta'], -1)
        self.assertEqual(index.marginal('a', index.context({}))['delta'], 1)

    def test_target_master_and_unknown_context_are_not_cached_as_baseline(self):
        index = CapacityBoundaries(scene(), {'upper': '_hi', 'bottom': '_lo'})
        self.assertEqual(index.marginal('a', index.context({}), 'a_lo')['delta'], 1)
        self.assertEqual(index.marginal('a', index.context({}), 'a_hi')['delta'], 0)
        self.assertIsNone(index.marginal('a', index.context({'missing': 'x_lo'})))


if __name__ == '__main__':
    unittest.main()
