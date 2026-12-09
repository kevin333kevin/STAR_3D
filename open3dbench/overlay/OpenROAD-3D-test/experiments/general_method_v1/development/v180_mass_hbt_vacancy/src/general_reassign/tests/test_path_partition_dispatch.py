import unittest

from general_reassign.path_partition_dispatch import reserve_path_partitions


class PathPartitionDispatchTests(unittest.TestCase):
    def test_failed_attempts_count_and_feedback_does_not_consume_reservation(self):
        pending = []
        for length in (4, 8, 16):
            for phase in (0, 1):
                for variant in (0, 1):
                    pending.append({'candidate_id': f'{length}:{phase}:{variant}',
                        'family': 'path_partition', 'targets': {'a': 'CELL_upper'},
                        'path_partition_evidence': {'pattern': 'absolute_alternation', 'phase': phase,
                            'segment_size': length, 'segment_cells': [f'window{length}'],
                            'max_observed_ordinary_stage_exposure': length / 20}})
        residual = {'candidate_id': 'residual', 'family': 'residual_lns'}
        pending.insert(0, residual)
        records = []
        for i in range(6):
            row = reserve_path_partitions(pending, records, 8, .75)
            self.assertIsNotNone(row)
            self.assertNotIn(row, pending)
            records.append({'candidate_id': row['candidate_id'], 'descriptor': row,
                            'status': 'failed' if i == 0 else 'complete'})
        self.assertIsNone(reserve_path_partitions(pending, records, 8, .75))
        self.assertIn(residual, pending)
        self.assertEqual({r['descriptor']['path_partition_evidence']['segment_size'] for r in records}, {4, 8, 16})
        self.assertEqual({r['descriptor']['path_partition_evidence']['phase'] for r in records}, {0, 1})
        self.assertEqual(len({r['candidate_id'] for r in records}), 6)

    def test_empty_family_returns_to_normal_dispatch(self):
        self.assertIsNone(reserve_path_partitions([{'family': 'residual_lns'}], [], 8, .75))


if __name__ == '__main__':
    unittest.main()
