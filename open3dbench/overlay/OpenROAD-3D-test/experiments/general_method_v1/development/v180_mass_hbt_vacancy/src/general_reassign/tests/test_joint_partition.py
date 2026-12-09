import unittest

from general_reassign.joint_partition import generate_joint_partition_descriptors
from general_reassign.direct_partition import DirectPinPartitions
from general_reassign.inventory import component_groups, tier

SUFFIXES = {'bottom': '_bottom', 'upper': '_upper'}


def fixture():
    masters = {m: {'pins': {'A': {'io': 'INPUT'}, 'Y': {'io': 'OUTPUT'}}}
               for m in ('BUF_bottom', 'BUF_upper')}
    masters.update({'HBT_BOTIN': {'pins': {'BOT': {'io': 'INPUT'}, 'TOP': {'io': 'OUTPUT'}}},
                    'HBT_TOPIN': {'pins': {'TOP': {'io': 'INPUT'}, 'BOT': {'io': 'OUTPUT'}}}})
    instances = {n: {'master': 'BUF_'+t} for n, t in
                 [('d','bottom'), ('r1','upper'), ('r2','upper'), ('fixed','upper'), ('tail','upper')]}
    instances['bridge'] = {'master': 'HBT_BOTIN'}
    def pin(n, p, io): return {'kind': 'I', 'name': n, 'pin': p, 'io': io}
    nets = {
        'near': {'sigtype': 'SIGNAL', 'pins': [pin('d','Y','OUTPUT'), pin('bridge','BOT','INPUT')]},
        'far': {'sigtype': 'SIGNAL', 'pins': [pin('bridge','TOP','OUTPUT')]+[
            pin(n,'A','INPUT') for n in ('r1','r2','fixed')]},
        'downstream': {'sigtype': 'SIGNAL', 'pins': [pin('r1','Y','OUTPUT'), pin('tail','A','INPUT')]},
    }
    data = {'instances': instances, 'masters': masters, 'nets': nets,
            'hbt_pins': {'bridge': {'BOT': {'net':'near'}, 'TOP': {'net':'far'}}}}
    paths = [{'mode':'max', 'endpoint':'e/D', 'cells':['d'],
              'arcs':[{'instance':'d','delay_ns':0.2}]}]
    return data, paths


class Library:
    def input_cap_ff(self, master, pin, edge):
        return 1.0 if master.startswith('HBT_') else 2.0


class JointPartitionTests(unittest.TestCase):
    def emit(self, load=False):
        data, paths = fixture()
        index = None
        if load:
            index = DirectPinPartitions(data, component_groups(data),
                {m: Library() for m in data['masters']}, lambda m: tier(m, SUFFIXES),
                {'bottom': {'master':'HBT_BOTIN','input_pin':'BOT'},
                 'upper': {'master':'HBT_TOPIN','input_pin':'TOP'}})
        rows = generate_joint_partition_descriptors(data, paths, {'e/D':-0.3},
            {'d','r1','r2','tail'}, SUFFIXES,
            {'max_window_cells':3,'variants_per_window':32,'descriptor_cap':32}, index)
        return data, rows, index

    def test_mixed_receiver_subset_retains_crossing_and_protection(self):
        _, rows, _ = self.emit()
        row = next(r for r in rows if set(r['targets']) == {'r1'})
        self.assertEqual(row['targets'], {'r1':'BUF_bottom'})
        part = row['joint_partition_evidence']['after_partition']
        self.assertEqual((part['near_receiver_pins'], part['remote_receiver_pins']), (1, 2))
        self.assertEqual(part['crossing'], 'retained')
        self.assertTrue(all('fixed' not in r['targets'] and 'bridge' not in r['targets'] for r in rows))
        self.assertTrue(all('tail' not in r['targets'] for r in rows))  # real buffer boundary
        self.assertEqual(set(row['joint_partition_evidence']['physical_nets']), {'near','far'})

    def test_complete_shared_net_score_is_not_sum_of_single_moves(self):
        _, rows, index = self.emit(load=True)
        combined = next(r for r in rows if set(r['targets']) == {'d','r1'})
        singles = [next(r for r in rows if set(r['targets']) == {name}) for name in ('d','r1')]
        measured = combined['joint_partition_evidence']['direct_pin_load']['signed_delta_ff']
        summed = sum(r['joint_partition_evidence']['direct_pin_load']['signed_delta_ff'] for r in singles)
        self.assertNotEqual(measured, summed)
        from general_reassign.bulk_load_order import summary
        self.assertEqual(measured, summary(index.score(combined['targets'], {}))['signed_delta_ff'])
        self.assertTrue(combined['joint_partition_evidence']['complete_native_transaction_required'])

    def test_noop_excluded_exhaustive_small_window_and_deterministic(self):
        data, rows, _ = self.emit()
        _, again, _ = self.emit()
        self.assertEqual(rows, again)
        self.assertEqual(len(rows), 7)  # all nonempty subsets of d/r1/r2
        self.assertEqual(len({tuple(sorted(r['targets'].items())) for r in rows}), 7)
        for row in rows:
            self.assertTrue(row['targets'])
            self.assertTrue(all(m != data['instances'][n]['master'] for n,m in row['targets'].items()))
        result = generate_joint_partition_descriptors(data, [], {'e/D':-0.3}, {'d','r1'}, SUFFIXES, {})
        self.assertEqual(result, [])


if __name__ == '__main__':
    unittest.main()
