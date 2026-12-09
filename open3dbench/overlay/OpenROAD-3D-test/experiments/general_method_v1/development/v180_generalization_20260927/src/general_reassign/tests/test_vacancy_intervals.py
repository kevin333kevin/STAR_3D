import copy
import random
import unittest
from unittest.mock import patch

from general_reassign import placement
from general_reassign.tests.test_required_edges import _inventory, SUFFIXES


def exhaustive(row, width, height, origin_x, radius, obstacles):
    y = row['box'][1]
    return [x for x in placement._row_candidates(row, width, origin_x, radius)
            if not any(placement.rect_overlap([x, y, x+width, y+height], o['box']) for o in obstacles)]


class VacancyIntervalsTest(unittest.TestCase):
    def test_interval_minimum_matches_exhaustive_sites(self):
        rng = random.Random(721)
        for _ in range(2000):
            left = rng.randint(-50, 50)
            row = {'box': [left, 0, left+rng.randint(1, 100), 8],
                   'origin': [rng.randint(-60, 60), 0], 'spacing': rng.randint(1, 11)}
            width, height = rng.randint(1, 35), rng.randint(1, 8)
            anchor, source = rng.randint(-80, 100), rng.randint(-80, 100)
            radius = rng.choice([None, 0, 3, 20, 100])
            obstacles = []
            for i in range(rng.randint(0, 25)):
                x, y = rng.randint(-80, 100), rng.randint(-8, 10)
                obstacles.append({'box': [x, y, x+rng.randint(1, 30), y+rng.randint(1, 15)]})
            all_sites = exhaustive(row, width, height, anchor, radius, obstacles)
            reduced = placement._vacant_nearest_sites(row, width, height, anchor, radius, obstacles)
            key = lambda x: (abs(x-anchor), abs(x-source), x)
            self.assertTrue(set(reduced) <= set(all_sites))
            self.assertEqual(min(all_sites, key=key, default=None), min(reduced, key=key, default=None))

    def test_complete_position_and_orientation_match_exhaustive(self):
        rng = random.Random(522)
        for _ in range(250):
            data = _inventory()
            row = data['rows'][0]
            data['rows'] = [{**row, 'name': str(i), 'orient': rng.choice(['R0', 'MX']),
                            'box': [1000, i*2000, 19000, (i+1)*2000], 'origin': [1000, i*2000]}
                           for i in range(4)]
            occupied = []
            for i in range(20):
                inst = copy.deepcopy(data['instances']['rcv'])
                x, y = rng.randint(0, 19000), rng.randint(0, 8000)
                inst.update(name=str(i), master=rng.choice(['INV_X1_upper', 'INV_X1_bottom', 'HBT_BOTIN']),
                            box=[x, y, x+rng.randint(1, 5000), y+rng.randint(1, 4000)])
                occupied.append(inst)
            kwargs = dict(destination_master='INV_X1_upper', occupied=occupied,
                          anchor=[rng.randint(0, 21000), rng.randint(0, 9000)],
                          radius_dbu=rng.choice([None, 0, 3000, 7000]), suffixes=SUFFIXES,
                          allow_reorientation=rng.choice([True, False]))
            actual = placement.legal_position(data, 'rcv', **kwargs)
            with patch.object(placement, '_vacant_nearest_sites', exhaustive):
                expected = placement.legal_position(data, 'rcv', **kwargs)
            self.assertEqual(actual, expected)


if __name__ == '__main__':
    unittest.main()
