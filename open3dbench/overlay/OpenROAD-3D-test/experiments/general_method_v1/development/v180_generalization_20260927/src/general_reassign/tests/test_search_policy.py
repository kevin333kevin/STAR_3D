import copy
import unittest

from general_reassign.capacity import CapacityCompensator
from general_reassign.search_policy import (merge_equivalent_descriptors, unique_complete,
                                           choose_placement_portfolio, next_descriptor)


BASE = {'setup_tns_ns':-10., 'setup_wns_ns':-1., 'hold_tns_ns':0., 'hold_wns_ns':0.}


def record(name, tns, wns, fingerprint=None, **extra):
    return {'candidate_id':name, 'descriptor':{'capacity_seed_id':name}, 'status':'complete',
            'physical_passed':True, 'timing_passed':True,
            'canonical_solution_fingerprint':fingerprint or name,
            'metrics':{**BASE, 'setup_tns_ns':tns, 'setup_wns_ns':wns}, **extra}


class SearchPolicyTest(unittest.TestCase):
    def test_duplicate_and_noop_cannot_fill_requested_slots(self):
        rows = [record('a',-9.,-1.), record('renamed',-9.,-1.,'a'),
                record('noop',-10.,-1.,'fixed_B'), record('invalid',-8.,-.8, timing_passed=False)]
        self.assertEqual(len(unique_complete(rows, 'fixed_B')), 1)
        selected = choose_placement_portfolio(rows, BASE, 8, 'fixed_B')
        self.assertEqual([r['candidate_id'] for r in selected], ['a'])

    def test_two_slots_keep_actual_tns_and_wns_opportunities(self):
        rows = [record('tns',-6.,-1.), record('wns',-9.,-.6), record('middle',-8.,-.8),
                record('hold_bad',-3.,-.3, metrics={**BASE,'setup_tns_ns':-3.,'setup_wns_ns':-.3,'hold_wns_ns':-1e-9})]
        self.assertEqual([r['candidate_id'] for r in choose_placement_portfolio(rows, BASE, 2)], ['hold_bad','wns'])
        self.assertEqual(len(choose_placement_portfolio(rows, BASE, 8)), 4)

    def test_family_duplicates_merge_without_mutating_input(self):
        rows = [{'candidate_id':'a','targets':{'x':'X_upper'},'family':'path_boundary'},
                {'candidate_id':'b','targets':{'x':'X_upper'},'family':'endpoint_fm'}]
        before = copy.deepcopy(rows)
        result = merge_equivalent_descriptors(rows)
        self.assertEqual(len(result),1)
        self.assertEqual({r['family'] for r in result[0]['proposal_lineage']}, {'path_boundary','endpoint_fm'})
        self.assertEqual(rows,before)

    def test_measured_native_feedback_prioritizes_donor_alternatives(self):
        pending = [{'candidate_id':x+'2','capacity_seed_id':x,'capacity_variant':1} for x in ('a','b')]
        records = [record('a',-7.,-1.),record('b',-11.,-.9)]
        self.assertEqual(next_descriptor(pending,records,BASE)['candidate_id'],'a2')
        pending = [{'candidate_id':x+'2','capacity_seed_id':x,'capacity_variant':1} for x in ('a','b')]
        records[0]['metrics']['setup_tns_ns']=-12.
        records[1]['metrics']['setup_tns_ns']=-7.
        self.assertEqual(next_descriptor(pending,records,BASE)['candidate_id'],'b2')

    def test_multiple_donors_preserve_seed_and_exact_capacity(self):
        data={'dbu':1,'core':[0,0,100,100], 'instances':{}, 'masters':{}}
        for name,master,x,width in [('seed','L_bottom',0,30),('d1','S_upper',1,10),
                                    ('d2','S_upper',2,10),('d3','S_upper',3,10),('protected','L_upper',4,30)]:
            data['instances'][name]={'master':master,'xy':[x,0],'box':[x,0,x+width,1]}
        for size,width in [('L',30),('S',10)]:
            for tier in ('upper','bottom'):
                data['masters'][size+'_'+tier]={'width':width,'height':1}
        solver=CapacityCompensator(data,suffixes={'upper':'_upper','bottom':'_bottom'},
            capacity={'upper':.006,'bottom':.003},eligible={'d1','d2','d3'},pressure={},radius_um=50)
        seed={'seed':'L_upper'}
        result=solver.propose(seed)
        self.assertEqual(result['status'],'capacity_compensated')
        self.assertEqual(set(result['proposals'][0]['donors']),{'d1','d2','d3'})
        self.assertEqual(seed,{'seed':'L_upper'})
        self.assertEqual(solver.excess(result['proposals'][0]['areas_dbu2']),0)


if __name__=='__main__':
    unittest.main()
