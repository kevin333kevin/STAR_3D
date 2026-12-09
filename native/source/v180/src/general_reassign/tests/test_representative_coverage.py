import unittest
from copy import deepcopy
from general_reassign.path_partition import select_representative_segments, generate_path_partition_descriptors
from general_reassign.path_partition_dispatch import reserve_path_partitions
from general_reassign.tests.test_path_partition import fixture, SUFFIX


def segment(name, size, exposures):
    return {'stages': [{'input_pin': '%s_%d/A' % (name, i),
                        'output_pin': '%s_%d/Z' % (name, i)} for i in range(size)],
            'size': size, 'max_exposure': max(exposures.values()),
            'endpoint_debts': {'e%d' % rank: 1. for rank in exposures},
            'representatives': {rank: {'endpoint': 'e%d' % rank, 'exposure': score}
                                for rank, score in exposures.items()}}


def descriptor(name, rank, exposure, phase=0, size=4, sources=None):
    return {'candidate_id': name, 'family': 'path_partition', 'targets': {name: 'X_upper'},
            'path_partition_evidence': {'pattern': 'absolute_alternation', 'phase': phase,
                'segment_cells': [name], 'segment_size': size,
                'max_observed_ordinary_stage_exposure': exposure,
                'representative_coverage': [{'rank': r} for r in (sources if sources is not None else [rank])]}}


class RepresentativeCoverageTests(unittest.TestCase):
    def test_global_exposure_cannot_erase_worst_representative(self):
        pool = [segment('worst', 4, {0: .2})]
        pool += [segment('other%d' % i, 4, {1: .95-i*.01}) for i in range(12)]
        picked = select_representative_segments(pool, [4], 2, 2)
        self.assertEqual({rank for r in picked for rank in r['representatives']}, {0, 1})
        self.assertEqual(len(picked), 2)

    def test_shared_sources_use_own_exposure_and_fill_unique_slots(self):
        shared = segment('shared', 4, {0: .1, 1: .9})
        own = segment('own', 4, {0: .5})
        filler = segment('filler', 4, {1: .7})
        picked = select_representative_segments([shared, own, filler], [4], 2, 3)
        self.assertIs(picked[0], own)  # Other path's .9 must not defeat own .5.
        self.assertIs(picked[1], shared)
        self.assertIs(picked[2], filler)
        for limit in (1, 2, 3):
            rows = select_representative_segments([shared, own, filler], [4], 2, limit)
            self.assertLessEqual(len(rows), limit)
            self.assertEqual(len(rows), len({id(r) for r in rows}))

    def test_generator_merges_overlapping_path_sources(self):
        data, paths = fixture(['bottom']*8)
        second = deepcopy(paths[0]); second['endpoint'] = 'out2'; second['slack_ns'] = -.4
        second['arcs'][-1]['pin_name'] = 'out2'
        data['nets']['output']['pins'].append({'name': 'out2', 'pin': 'out2', 'kind': 'B', 'io': 'OUTPUT'})
        rows = generate_path_partition_descriptors(data, paths+[second], {'out': -.5, 'out2': -.4},
            {f'c{i}' for i in range(8)}, SUFFIX, {'segment_lengths': [8], 'segment_cap': 1})
        self.assertEqual(len(rows), 2)  # Shared segment, two distinct phases.
        for row in rows:
            sources = row['path_partition_evidence']['representative_coverage']
            self.assertEqual({r['rank'] for r in sources}, {0, 1})
            self.assertEqual({r['endpoint'] for r in sources}, {'out', 'out2'})

    def test_all_available_representative_length_slots_survive(self):
        pool = [segment('p%d_%d' % (rank, size), size, {rank: .1+rank*.1})
                for rank in range(8) for size in (4, 8, 16)]
        picked = select_representative_segments(pool, [4, 8, 16], 8, 24)
        self.assertEqual({(rank, row['size']) for row in picked for rank in row['representatives']},
                         {(rank, size) for rank in range(8) for size in (4, 8, 16)})

    def test_dispatch_preserves_worst_then_other_paths_despite_variant_bias(self):
        worst = descriptor('worst_low_exposure', 0, .1)
        pending = [descriptor('high%d' % i, 1, .99, phase=i%2) for i in range(20)] + [worst]
        residual = {'candidate_id': 'residual', 'family': 'residual_lns'}
        pending.insert(0, residual)
        records = []
        first = reserve_path_partitions(pending, records, 4, .75)
        self.assertIs(first, worst)
        records.append({'descriptor': first, 'status': 'failed'})
        second = reserve_path_partitions(pending, records, 4, .75)
        self.assertEqual(second['path_partition_evidence']['representative_coverage'][0]['rank'], 1)
        records.append({'descriptor': second, 'status': 'complete'})
        third = reserve_path_partitions(pending, records, 4, .75)
        records.append({'descriptor': third, 'status': 'failed'})
        self.assertIsNone(reserve_path_partitions(pending, records, 4, .75))
        self.assertIn(residual, pending)

    def test_shared_attempt_credits_all_sources_without_repeating_native_map(self):
        shared = descriptor('shared', 0, .2, sources=[0, 1])
        pending = [descriptor('again0', 0, .9), descriptor('again1', 1, .9), descriptor('new2', 2, .1)]
        chosen = reserve_path_partitions(pending, [{'descriptor': shared, 'status': 'failed'}], 4, .75)
        self.assertEqual(chosen['candidate_id'], 'new2')


if __name__ == '__main__':
    unittest.main()
