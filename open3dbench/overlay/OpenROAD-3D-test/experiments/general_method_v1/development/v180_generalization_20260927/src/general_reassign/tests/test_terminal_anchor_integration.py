import copy
import unittest

from general_reassign.tests.test_required_edges import SUFFIXES, _inventory
from general_reassign.topology import emit_transaction_tcl, plan_migration


def pin_geometry(data):
    masters = copy.deepcopy(data['masters'])
    for name, master in masters.items():
        master['origin'] = [0, 0]
        center = 1000 if name.startswith('HBT_') else 1500 if name.endswith('_upper') else 500
        for pin in master['pins'].values():
            pin['boxes'] = [[center - 50, center - 50, center + 50, center + 50]]
    return {'dbu': data['dbu'], 'masters': masters, 'pins': {}}


class TerminalAnchorIntegrationTests(unittest.TestCase):
    def test_new_target_pin_anchor_is_serialized_before_geometry_repair(self):
        data = _inventory()
        for inst in data['instances'].values():
            inst['orient'] = 'R0'
        original = copy.deepcopy(data)
        plan = plan_migration(data, {'rcv': 'INV_X1_upper'}, eligible_cells={'rcv'},
            suffixes=SUFFIXES, candidate_id='first-anchor', terminal_geometry=pin_geometry(data))
        hbt = plan['edits'][0]['hbt']
        # Driver pin (3500,3500), target receiver pin (8500,4500),
        # and HBT offsets (1000,1000) give origin midpoint (5000,3000).
        self.assertEqual(hbt['xy'], [5000, 3000])
        self.assertEqual(hbt['anchor']['xy'], hbt['xy'])
        self.assertEqual(hbt['anchor']['reference'], 'first_terminal_geometry_hpwl')
        self.assertIn('$h setLocation 5000 3000', emit_transaction_tcl(plan))
        self.assertEqual(data, original)

    def test_direction_replacement_keeps_B_reference_with_new_policy_enabled(self):
        data = _inventory(receiver_master='INV_X1_upper', hbt=True, third_receiver=True)
        plan = plan_migration(data, {'drv': 'INV_X1_upper'}, eligible_cells={'drv'},
            suffixes=SUFFIXES, candidate_id='retained-anchor', terminal_geometry={})
        hbt = plan['edits'][0]['hbt']
        self.assertEqual(hbt['master'], 'HBT_TOPIN')
        self.assertFalse(hbt['reuse'])
        self.assertEqual(hbt['xy'], [11000, 11000])
        self.assertEqual(hbt['anchor']['reference'], 'retained_B_origin')

    def test_missing_geometry_preserves_driver_center(self):
        for geometry in (None, {}):
            plan = plan_migration(_inventory(), {'rcv': 'INV_X1_upper'}, eligible_cells={'rcv'},
                suffixes=SUFFIXES, candidate_id='fallback-anchor', terminal_geometry=geometry)
            hbt = plan['edits'][0]['hbt']
            self.assertEqual(hbt['xy'], [3000, 3000])
            self.assertEqual(hbt['anchor']['reference'], 'current_driver_bbox_center')


if __name__ == '__main__':
    unittest.main()
