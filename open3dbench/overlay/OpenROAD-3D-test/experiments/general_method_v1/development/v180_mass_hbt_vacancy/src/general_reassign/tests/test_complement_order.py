import copy
import json
import unittest

from general_reassign.complement_order import existing_prefix_hints, next_with_complement
from general_reassign.search_policy import next_descriptor

BASE = {'setup_tns_ns':-10., 'setup_wns_ns':-1., 'hold_tns_ns':0., 'hold_wns_ns':0.}


def parent(cid='parent', tns=-7.):
    return {'candidate_id':cid, 'descriptor':{'candidate_id':cid, 'family':'path_boundary',
            'targets':{'seed':'M_upper'}, 'lane':'tns'}, 'status':'complete',
            'physical_passed':True, 'timing_passed':True,
            'metrics':{**BASE, 'setup_tns_ns':tns}}


def union(cid, cells, score=0, lane='tns', pid='parent', donors=()):
    return {'candidate_id':cid, 'family':'residual_lns', 'lane':lane, 'lane_score':score,
            'targets':{'seed':'M_upper', **{n:'M_upper' for n in cells}, **{n:'M_upper' for n in donors}},
            'path_evidence':{'current_seed_candidate_id':pid, 'partner_descriptor_id':'partner_'+cid},
            'capacity_compensation':{'donors':list(donors)}, 'capacity_variant':0}


def observation(pid='parent'):
    return {pid:{'observation_candidate_id':pid,
                 'endpoint_slacks':{'worst/D':-1., 'other/D':-.2},
                 'paths':[{'mode':'max','endpoint':'worst/D','cells':['fixed','a','b','c','d','end']},
                          {'mode':'max','endpoint':'other/D','cells':['x','y']}],
                 'tier_by_instance':{'fixed':'bottom','a':'upper','b':'upper','c':'upper','d':'upper','end':'upper','x':'bottom','y':'bottom'}}}


class ComplementOrderTest(unittest.TestCase):
    def setUp(self):
        self.records = [parent()]
        self.obs = observation()
        self.targets = {n:'M_upper' for n in ('seed','a','b','c','d','x','y','donor')}
        self.state = {}

    def dispatch(self, pool, **kwargs):
        return next_with_complement(pool, self.records, BASE, self.obs, self.targets,
                                    self.state, remaining_native_attempts=kwargs.pop('remaining',16), **kwargs)

    def test_actual_prefix_only_not_incidence_or_unordered_segment(self):
        pool = [union('prefix',['a','b']), union('gap',['a','c']), union('tail',['b','c']), union('other',['x'])]
        pool[-1]['path_evidence']['endpoint_slacks']={'worst/D':-1.}
        hints = existing_prefix_hints(pool,self.records,BASE,self.obs,self.targets)
        self.assertEqual(set(hints), {'prefix'})
        self.assertEqual(hints['prefix']['prefix_cells'], ['a','b'])

    def test_existing_donor_preserved_and_not_mistaken_for_prefix(self):
        d=union('prefix',['a','b'],donors=['donor']); before=copy.deepcopy(d)
        chosen,event=self.dispatch([union('s0',['x'],100),d])
        self.assertIs(chosen,d)
        self.assertEqual(d,before)
        self.assertTrue(event['priority_applied'])

    def test_missing_worst_report_does_not_use_reported_second_worst(self):
        self.obs['parent']['paths']=self.obs['parent']['paths'][1:]
        pool=[union('s0',['x'],100),union('low',['a'])]
        self.assertEqual(self.dispatch(pool)[0]['candidate_id'],'s0')
        self.assertEqual(self.state,{})

    def test_no_compatible_prefix_fallback(self):
        pool=[union('low',['x']),union('high',['y'],100)]
        chosen,event=self.dispatch(pool)
        self.assertEqual(chosen['candidate_id'],'high')
        self.assertEqual(event['reason'],'no_compatible_prefix_in_s0_lane')
        self.assertNotIn('priority_used',self.state)

    def test_stale_observation_rejected(self):
        self.obs['parent']['observation_candidate_id']='old_parent'
        self.assertEqual(self.dispatch([union('s0',['x'],100),union('prefix',['a'])])[0]['candidate_id'],'s0')

    def test_new_tns_leader_requires_own_observation(self):
        self.records.append(parent('new',-5.))
        self.assertEqual(self.dispatch([union('s0',['x'],100),union('prefix',['a'])])[0]['candidate_id'],'s0')
        self.obs.update(observation('new'))
        chosen,_=self.dispatch([union('s0',['x'],100),union('prefix',['a'],pid='new')])
        self.assertEqual(chosen['candidate_id'],'prefix')

    def test_hold_ignored_but_positive_tns_still_required(self):
        self.records[0]['metrics']['hold_wns_ns']=-.01
        pool=[union('s0',['x'],100),union('prefix',['a'])]
        self.assertEqual(self.dispatch(list(pool))[0]['candidate_id'],'prefix')
        self.records[0]['metrics']={**BASE}
        self.assertEqual(self.dispatch(list(pool))[0]['candidate_id'],'s0')

    def test_current_tier_boundary_receiver_is_a_prefix_start(self):
        self.obs['parent']['tier_by_instance']['b']='bottom'
        # This is a current-parent tier crossing, independent of B master suffix.
        hints=existing_prefix_hints([union('cross',['b','c'])],self.records,BASE,self.obs,self.targets)
        self.assertIn('cross',hints)

    def test_ineligible_ordinary_breaks_prefix(self):
        del self.targets['b']
        hints=existing_prefix_hints([union('illegal',['a','b','c']),union('restart',['c'])],
                                    self.records,BASE,self.obs,self.targets)
        self.assertEqual(set(hints),{'restart'})

    def test_union_slot_and_lane_preserved(self):
        # Keep an actual eligible parent; its native_path count is already one.
        self.records[0]['descriptor']['path_evidence']={'endpoint_slacks':{'other/D':-.2}}
        ordinary={'candidate_id':'ordinary','targets':{'x':'M_upper'},'family':'endpoint_fm','lane':'tns','lane_score':200}
        self.assertEqual(self.dispatch([ordinary,union('prefix',['a'])])[0]['candidate_id'],'ordinary')
        self.records=[parent()]
        chosen,event=self.dispatch([union('wns',['x'],100,lane='wns'),union('prefix',['a'])])
        self.assertEqual(chosen['candidate_id'],'wns')
        self.assertFalse(event['priority_applied'])

    def test_two_overrides_survive_failed_attempt_and_state_reload(self):
        pool=[union('s0',['x'],100),union('p1',['a']),union('p2',['a','b']),union('p3',['a','b','c'])]
        for expected in ('p1','p2'):
            chosen,event=self.dispatch(pool)
            self.assertEqual(chosen['candidate_id'],expected)
            self.assertTrue(event['priority_applied'])
            self.records.append({'candidate_id':expected,'descriptor':chosen,'status':'failed'})
            self.state=json.loads(json.dumps(self.state))
        chosen,event=self.dispatch(pool)
        self.assertEqual(chosen['candidate_id'],'s0')
        self.assertEqual(event['reason'],'priority_budget_exhausted')
        self.assertEqual(self.state['priority_used'],2)

    def test_donor_variants_do_not_receive_duplicate_priority(self):
        pool=[union('s0',['x'],100),union('a0',['a']),union('a1',['a'],donors=['donor']),union('ab',['a','b'])]
        self.assertEqual(self.dispatch(pool)[0]['candidate_id'],'a0')
        self.assertEqual(self.dispatch(pool)[0]['candidate_id'],'ab')

    def test_native_budget_exhaustion_no_pool_or_state_mutation(self):
        pool=[union('prefix',['a'])]; before=copy.deepcopy(pool)
        chosen,event=self.dispatch(pool,remaining=0)
        self.assertIsNone(chosen)
        self.assertEqual(pool,before)
        self.assertEqual(self.state,{})
        self.assertEqual(event['reason'],'budget_exhausted')

    def test_empty_pool_and_disabled_s0(self):
        self.assertIsNone(self.dispatch([])[0])
        pool=[union('s0',['x'],100),union('prefix',['a'])]
        chosen,event=self.dispatch(pool,enabled=False)
        self.assertEqual(chosen['candidate_id'],'s0')
        self.assertEqual(self.state,{})

    def test_same_pool_fixed_budget_different_order_no_descriptor_mutation(self):
        initial=[union('high',['x'],100),union('p1',['a']),union('p2',['a','b']),union('medium',['y'],10)]
        original=copy.deepcopy(initial)
        traces=[]
        for enabled in (False,True):
            pool=list(initial); records=[parent()]; state={}; trace=[]
            for attempt in range(4):
                chosen,event=next_with_complement(pool,records,BASE,self.obs,self.targets,state,
                                                  remaining_native_attempts=4-attempt,enabled=enabled)
                trace.append(chosen['candidate_id'])
                records.append({'candidate_id':chosen['candidate_id'],'descriptor':chosen,'status':'failed'})
            self.assertEqual(pool,[])
            self.assertLessEqual(state.get('priority_used',0),2)
            traces.append(trace)
        self.assertEqual(traces,[['high','medium','p1','p2'],['p1','p2','high','medium']])
        self.assertEqual(set(traces[0]),set(traces[1]))
        self.assertEqual(initial,original)

    def test_already_s0_prefix_does_not_spend_override_or_repeat_it(self):
        chosen,event=self.dispatch([union('prefix',['a'],100),union('other',['x'])])
        self.assertEqual(chosen['candidate_id'],'prefix')
        self.assertFalse(event['priority_applied'])
        self.assertEqual(self.state.get('priority_used',0),0)
        chosen,event=self.dispatch([union('variant',['a'],donors=['donor']),union('other',['x'],100)])
        self.assertEqual(chosen['candidate_id'],'other')


if __name__=='__main__':
    unittest.main()
