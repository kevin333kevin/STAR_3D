import unittest

from general_reassign.joint_dispatch import stage_lane_candidates


def descriptor(lane, component, variant=0):
    return {'candidate_id': f'{lane}:{component}:{variant}', 'family': 'joint_partition',
            'joint_partition_evidence': {'logical_component': component,
                                         'window_selection_lane': lane}}


class StageDispatchTests(unittest.TestCase):
    def test_native_slots_preserve_slow_lanes_despite_more_coverage_variants(self):
        pending = [descriptor(lane, f'{lane}{i}', v)
                   for lane, count in [('coverage', 4), ('wns', 2), ('weighted_stage', 2)]
                   for i in range(count) for v in range(8 if lane == 'coverage' else 2)]
        records = []
        for i in range(6):
            chosen = stage_lane_candidates(pending, records)[0]
            pending.remove(chosen)
            records.append({'descriptor': chosen, 'status': 'failed' if i == 0 else 'complete'})
        lanes = [r['descriptor']['joint_partition_evidence']['window_selection_lane'] for r in records]
        self.assertEqual(lanes.count('coverage'), 3)
        self.assertEqual(lanes.count('wns'), 2)
        self.assertEqual(lanes.count('weighted_stage'), 1)
        self.assertEqual(len({r['descriptor']['candidate_id'] for r in records}), 6)

    def test_exhausted_or_unsupported_lanes_do_not_block_existing_candidates(self):
        row = descriptor('coverage_fill', 'last')
        previous = {'descriptor': descriptor('wns', 'used'), 'status': 'complete'}
        self.assertEqual(stage_lane_candidates([row], [previous]), [row])


if __name__ == '__main__':
    unittest.main()
