"""Host regression cases for the isolated v121 fallback orientation domain."""
import copy
import unittest

from general_reassign.placement import legal_position, rect_overlap
from general_reassign.row_geometry import audit, dimensions
from general_reassign.row_pack import legalize


SUFFIXES = {'upper': '_upper', 'bottom': '_bottom'}


def fixture(segment_width=3):
    # R0 target is 4x2; only R90 (2x4) fits the destination row.
    masters = {
        'T_upper': dict(width=4, height=2, site='s', symmetry_r90=1),
        'T_bottom': dict(width=4, height=2, site='s', symmetry_r90=1),
        'C_bottom': dict(width=4, height=1, site='s', symmetry_r90=1),
        'M_bottom': dict(width=8-segment_width, height=4, site=''),
        'F_bottom': dict(width=8, height=2, site=''),
    }

    def inst(name, master, xy, orient='R0', block=False):
        w, h = dimensions(masters[master], orient)
        return dict(name=name, master=master, xy=list(xy),
                    box=[xy[0], xy[1], xy[0]+w, xy[1]+h], orient=orient,
                    status='LOCKED' if block else 'PLACED', block=block,
                    sequential=False, dont_touch=False)

    before = dict(
        dbu=1, die=[0, 0, 8, 8], core=[0, 0, 8, 8], masters=masters,
        nets={}, hbt_pins={},
        rows=[dict(name='destination', site='s', box=[0, 0, 8, 4],
                   origin=[0, 0], spacing=1, site_height=4, orient='R90'),
              dict(name='source', site='s', box=[0, 6, 8, 8],
                   origin=[0, 6], spacing=1, site_height=2, orient='R0')],
        instances={
            'target': inst('target', 'T_upper', [0, 6]),
            'neighbor': inst('neighbor', 'C_bottom', [1, 0], 'R90'),
            'edge_macro': inst('edge_macro', 'M_bottom', [segment_width, 0], block=True),
            'source_macro': inst('source_macro', 'F_bottom', [0, 6], block=True),
        })
    after = copy.deepcopy(before)
    after['instances']['target']['master'] = 'T_bottom'
    return before, after


class OrientationDomainTest(unittest.TestCase):
    def solve(self, before, after, allow_reorientation=True):
        return legalize(before, after, {'target': 'T_bottom'}, suffixes=SUFFIXES,
                        displacement_cap_um=10, search_radius_um=10,
                        allow_reorientation=allow_reorientation)

    def test_rotated_fallback_uses_trial_width_for_segment_and_bbox(self):
        before, after = fixture()
        originals = copy.deepcopy((before, after))
        self.assertTrue(audit(before)['passed'])
        occupied = [i for n, i in after['instances'].items() if n != 'target']
        # Real fragmentation forces the fallback; no mocked vacancy or packer.
        self.assertIsNone(legal_position(
            before, 'target', destination_master='T_bottom', occupied=occupied,
            anchor=[0, 6], radius_dbu=10, suffixes=SUFFIXES,
            allow_reorientation=True))
        result = self.solve(before, after)
        target = result['instances']['target']
        self.assertEqual(result['repair_steps'][0]['method'], 'bounded_local_row_pack')
        self.assertEqual(target['orient'], 'R90')
        self.assertEqual(target['box'], [0, 0, 2, 4])
        self.assertEqual(result['instances']['neighbor']['xy'], [2, 0])
        self.assertEqual(set(result['ordinary_repair']), {'neighbor'})
        self.assertTrue(result['row_audit']['passed'])
        self.assertEqual(result['placements']['target']['before_orient'], 'R0')
        # The stale 4x2 bbox would falsely overlap this fixed segment boundary.
        macro = result['instances']['edge_macro']['box']
        self.assertTrue(rect_overlap([0, 0, 4, 2], macro))
        self.assertFalse(rect_overlap(target['box'], macro))
        for name in ('edge_macro', 'source_macro'):
            self.assertEqual(result['instances'][name], before['instances'][name])
        self.assertEqual((before, after), originals)

    def test_original_pose_cannot_fit_without_reorientation(self):
        before, after = fixture()
        self.assertEqual(dimensions(before['masters']['T_bottom'], 'R0'), (4, 2))
        with self.assertRaisesRegex(ValueError, 'no bounded legal vacancy or row packing'):
            self.solve(before, after, allow_reorientation=False)

    def test_rotation_does_not_create_space_in_too_narrow_segment(self):
        # Target width 2 plus neighbor width 1 cannot fit a width-2 segment.
        before, after = fixture(segment_width=2)
        with self.assertRaisesRegex(ValueError, 'no bounded legal vacancy or row packing'):
            self.solve(before, after)


if __name__ == '__main__':
    unittest.main()
