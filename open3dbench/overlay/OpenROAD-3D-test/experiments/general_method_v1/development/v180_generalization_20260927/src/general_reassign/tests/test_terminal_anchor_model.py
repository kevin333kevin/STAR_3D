import unittest

from general_reassign.electrical.boundary_inputs import build_model
from general_reassign.electrical.geometry_inputs import placed_pin_xy
from general_reassign.tests.test_required_edges import SUFFIXES, _inventory
from general_reassign.tests.test_terminal_anchor_integration import pin_geometry
from general_reassign.topology import plan_migration


def scene(**kwargs):
    data = _inventory(**kwargs)
    for inst in data['instances'].values():
        inst['orient'] = 'R0'
    geometry = pin_geometry(data)
    for name, inst in data['instances'].items():
        model = geometry['masters'][inst['master']]
        for pin in model['pins']:
            geometry['pins'][name+'/'+pin] = {'valid': True,
                'xy_dbu': placed_pin_xy(model, pin, inst['xy'], inst['orient'])}
    return data, geometry


class TerminalAnchorModelTests(unittest.TestCase):
    def model(self, data, geometry, targets, **kwargs):
        return build_model(data, geometry, targets, [], {}, {}, suffixes=SUFFIXES,
                           rc={'resistance': 1, 'capacitance': 1}, **kwargs)

    def test_model_new_HBT_pins_match_first_serialized_topology(self):
        data, geometry = scene()
        targets = {'rcv': 'INV_X1_upper'}
        plan = plan_migration(data, targets, eligible_cells={'rcv'}, suffixes=SUFFIXES,
                              candidate_id='model-anchor', terminal_geometry=geometry)
        hbt = plan['edits'][0]['hbt']
        model = self.model(data, geometry, targets, terminal_geometry=geometry)
        self.assertEqual(model['unknown_input_components'], [])
        component = model['components']['n']
        self.assertEqual(component['new_anchor']['xy'], hbt['xy'])
        for pin in ('BOT', 'TOP'):
            expected = placed_pin_xy(geometry['masters'][hbt['master']], pin, hbt['xy'], hbt['orient'])
            self.assertEqual(component['hbt']['M'][pin], [x/data['dbu'] for x in expected])
        old = self.model(data, geometry, targets)
        self.assertNotEqual(component['hbt']['M'], old['components']['n']['hbt']['M'])

    def test_prospective_ordinary_pose_does_not_reset_first_anchor(self):
        data, geometry = scene()
        model = self.model(data, geometry, {'rcv': 'INV_X1_upper'}, terminal_geometry=geometry,
            prospective_poses={'rcv': {'xy': [11000, 3000], 'orient': 'R0'}})
        self.assertEqual(model['components']['n']['new_anchor']['xy'], [5000, 3000])
        self.assertEqual(model['pins']['rcv/A']['M']['xy_um'], [12.5, 4.5])

    def test_explicit_repaired_HBT_positions_take_precedence(self):
        data, geometry = scene()
        pins = {'BOT': [12.0, 12.0], 'TOP': [12.0, 12.0]}
        model = self.model(data, geometry, {'rcv': 'INV_X1_upper'}, terminal_geometry=geometry,
                           prospective_hbts={'n': pins})
        self.assertEqual(model['components']['n']['hbt']['M'], pins)
        self.assertNotIn('new_anchor', model['components']['n'])

    def test_direction_replacement_keeps_B_pose_in_model(self):
        data, geometry = scene(receiver_master='INV_X1_upper', hbt=True, third_receiver=True)
        model = self.model(data, geometry, {'drv': 'INV_X1_upper'}, terminal_geometry=geometry)
        self.assertEqual(model['unknown_input_components'], [])
        component = next(iter(model['components'].values()))
        self.assertEqual(component['hbt']['M'], {'BOT': [12.0, 12.0], 'TOP': [12.0, 12.0]})
        self.assertNotIn('new_anchor', component)


if __name__ == '__main__':
    unittest.main()
