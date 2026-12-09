import copy
import unittest
import json
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from general_reassign.geometry_contract import ordinary_ledger, make_contract, audit_readback, validate_record_binding
from general_reassign.common import digest, artifact
from general_reassign.workflow import GeneralReassignWorkflow
from general_reassign.placement import physical_audit
from general_reassign.row_pack import legalize
from general_reassign.topology import audit_transaction, plan_migration
from general_reassign.tests.test_local_row_pack import fixture
from general_reassign.tests.test_required_edges import _inventory, SUFFIXES


class GeometryContractTest(unittest.TestCase):
    def bound_fixture(self):
        before, topology = fixture()
        targets = {'t': 'T_bottom'}
        placement = legalize(before, topology, targets, suffixes=SUFFIXES,
                             displacement_cap_um=5, search_radius_um=5, protected={'a'})
        ordinary = ordinary_ledger(before, topology, placement, targets, SUFFIXES)
        planned = {**topology, 'instances': placement['instances']}
        descriptor = {'targets': targets}
        contract = make_contract(topology, planned, ordinary, {}, targets=targets,
            descriptor=descriptor, repair_steps=placement['repair_steps'], collateral_summary=placement['ordinary_repair'])
        attestation = audit_readback(contract, planned)
        record = {'geometry_contract': contract, 'geometry_contract_sha256': digest(contract),
            'geometry_readback_audit': attestation, 'ordinary_placements': ordinary,
            'ordinary_repair': placement['ordinary_repair'], 'ordinary_repair_steps': placement['repair_steps'],
            'hbt_repair': {'hbts': {}}, 'descriptor': descriptor}
        return topology, planned, record

    def test_reloaded_contract_requires_matching_attestation_and_ledger_copies(self):
        _, planned, record = self.bound_fixture()
        validate_record_binding(record)
        bad = copy.deepcopy(record)
        del bad['geometry_contract']['ordinary_placements']['t']
        bad['geometry_contract_sha256'] = digest(bad['geometry_contract'])
        with self.assertRaisesRegex(ValueError, 'attestation differ'):
            validate_record_binding(bad)
        with self.assertRaisesRegex(ValueError, 'missing ordinary target'):
            audit_readback(bad['geometry_contract'], planned)
        bad = copy.deepcopy(record)
        bad['ordinary_repair_steps'].append({'target': 'unapproved'})
        with self.assertRaisesRegex(ValueError, 'ordinary_repair_steps'):
            validate_record_binding(bad)

    def test_contract_cannot_bless_geometry_metadata_drift(self):
        topology, planned, record = self.bound_fixture()
        planned = copy.deepcopy(planned)
        planned['instances']['t']['module'] = 'different_module'
        with self.assertRaisesRegex(ValueError, 'undeclared topology fields'):
            make_contract(topology, planned, record['ordinary_placements'], {})

    def test_changed_frozen_odb_fails_before_native_and_consumes_one_attempt(self):
        _, _, record = self.bound_fixture()
        # A discarded checkpoint must not receive a new slot or reach routing.
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[6]) as directory:
            root = Path(directory)
            candidate = root/'candidates/case'
            candidate.mkdir(parents=True)
            (candidate/'search_result.json').write_text(json.dumps(record))
            odb = root/'geometry.odb'
            odb.write_bytes(b'original immutable checkpoint')
            frozen = {k: record[k] for k in ('geometry_contract', 'geometry_contract_sha256', 'geometry_readback_audit', 'ordinary_repair_steps')}
            frozen.update(candidate_id='case', geometry_odb=artifact(odb))
            odb.write_bytes(b'changed checkpoint')
            workflow = GeneralReassignWorkflow.__new__(GeneralReassignWorkflow)
            workflow.resource_manager = SimpleNamespace(reserve=lambda *args, **kwargs: nullcontext())
            result = workflow._final_candidate('example', root, {}, frozen)
            self.assertEqual(result['status'], 'failed')
            self.assertIn('artifact hash changed', result['failure_reason'])
            ledger = json.loads((root/'ledger.json').read_text())
            self.assertEqual(ledger['final_attempts']['case']['attempt'], 1)
            self.assertEqual(ledger['final_attempts']['case']['status'], 'failed')
            self.assertFalse((root/'evaluation/case/native').exists())
            self.assertEqual(workflow._final_candidate('example', root, {}, frozen), result)

    def test_ledger_covers_all_targets_and_collateral_with_stage_travel(self):
        before, topology = fixture()
        targets = {'t': 'T_bottom'}
        placement = legalize(before, topology, targets, suffixes=SUFFIXES,
                             displacement_cap_um=5, search_radius_um=5, protected={'a'})
        ledger = ordinary_ledger(before, topology, placement, targets, SUFFIXES)
        self.assertEqual(set(ledger), {'t', 'b', 'c'})
        self.assertTrue(all(r['stage_travel_um']['B_to_topology'] == 0 for r in ledger.values()))
        self.assertGreater(ledger['b']['stage_travel_um']['topology_to_legalization'], 0)
        bad = copy.deepcopy(placement)
        del bad['placements']['t']
        with self.assertRaisesRegex(ValueError, 'missing legalized target'):
            ordinary_ledger(before, topology, bad, targets, SUFFIXES)
        bad = copy.deepcopy(placement)
        bad['placements']['b']['kind'] = 'reassignment'
        with self.assertRaisesRegex(ValueError, 'role mismatch'):
            ordinary_ledger(before, topology, bad, targets, SUFFIXES)
        plan = {'targets': targets, 'edits': []}
        self.assertTrue(audit_transaction(before, topology, plan, stage='topology')['passed'])
        with self.assertRaisesRegex(ValueError, 'complete ordinary target ledger'):
            audit_transaction(before, topology, plan, stage='geometry')

    def test_geometry_readback_binds_orientation_connections_and_zero_travel(self):
        topology = _inventory(receiver_master='INV_X1_upper', hbt=True)
        contract = make_contract(topology, topology, {}, {})
        self.assertEqual(audit_readback(contract, topology)['planned_to_readback_max_displacement_um'], 0)
        for mutation in ('orientation', 'side', 'net'):
            bad = copy.deepcopy(topology)
            if mutation == 'orientation':
                bad['instances']['x_hbt']['orient'] = 'MX'
            elif mutation == 'side':
                bad['hbt_pins']['x_hbt']['TOP']['net'] = 'n_bot'
            else:
                bad['nets']['n_bot']['pins'][0]['pin'] = 'A'
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                audit_readback(contract, bad)

    def test_new_hbt_must_match_planned_pose_and_both_incidence_views(self):
        before = _inventory()
        plan = plan_migration(before, {'rcv': 'INV_X1_upper'}, eligible_cells={'rcv'},
                              suffixes=SUFFIXES, candidate_id='new_hbt_contract')
        after = copy.deepcopy(before)
        after['instances']['rcv']['master'] = 'INV_X1_upper'
        edit = plan['edits'][0]
        hbt = edit['hbt']
        xy = hbt['xy']
        after['instances'][hbt['name']] = dict(name=hbt['name'], master=hbt['master'],
            xy=list(xy), box=[xy[0], xy[1], xy[0]+2000, xy[1]+2000], orient=hbt['orient'],
            status=hbt['status'], module=hbt['module'], dont_touch=hbt['dont_touch'])
        after['nets'] = {n: {'name': n, 'sigtype': 'SIGNAL', 'pins': []}
                         for n in edit['old_nets']+edit['create_nets']}
        for pin in edit['reconnect']:
            after['nets'][pin['target_net']]['pins'].append({k: pin[k] for k in ('kind', 'name', 'pin', 'io')})
        after['hbt_pins'][hbt['name']] = {}
        for pin, side, io in (('BOT', 'bottom', 'INPUT'), ('TOP', 'upper', 'OUTPUT')):
            after['hbt_pins'][hbt['name']][pin] = {'io': io, 'net': hbt[side]}
            after['nets'][hbt[side]]['pins'].append(dict(kind='I', name=hbt['name'], pin=pin, io=io))
        self.assertTrue(audit_transaction(before, after, plan)['passed'])
        after['instances'][hbt['name']]['module'] = 'native_top'
        self.assertTrue(audit_transaction(before, after, plan)['passed'])
        contract = make_contract(after, after, {}, {})
        bad_module = copy.deepcopy(after)
        bad_module['instances'][hbt['name']]['module'] = 'unplanned_later_module'
        with self.assertRaisesRegex(ValueError, 'geometry differs'):
            audit_readback(contract, bad_module)
        for mutation in ('orientation', 'side', 'net'):
            bad = copy.deepcopy(after)
            if mutation == 'orientation':
                bad['instances'][hbt['name']]['orient'] = 'MX'
            elif mutation == 'side':
                bad['hbt_pins'][hbt['name']]['TOP']['net'] = hbt['bottom']
            else:
                bad['nets'][hbt['upper']]['pins'].pop()
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                audit_transaction(before, bad, plan)

    def test_cross_row_macro_overlap_is_rejected(self):
        before = _inventory()
        before['masters']['M_bottom'] = {'width': 3000, 'height': 4000}
        before['instances']['macro'] = dict(name='macro', master='M_bottom', xy=[3000, 2000],
            box=[3000, 2000, 6000, 6000], orient='R0', block=True, status='FIRM')
        result = physical_audit(before, before, suffixes=SUFFIXES, targets={},
            displacement_cap_um=50, capacity_fraction={'bottom': .8, 'upper': .8}, hbt_budget_um=10)
        self.assertTrue(any('same-tier overlap' in error for error in result['errors']))


if __name__ == '__main__':
    unittest.main()
