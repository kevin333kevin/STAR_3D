"""Five synthetic-only integration checks; no actual Liberty/native models."""
import copy
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

from general_reassign.electrical import boundary_delta as core
from general_reassign.electrical import boundary_inputs as inputs
from general_reassign.electrical import local_rank as rank


class ToyLibrary:
    def __init__(self,side=2):self.calls=[];self.side=side
    def input_cap_ff(self,master,pin,transition):
        return {'FA_B':4,'FA_M':1,'SIDE_B':2,'SIDE_M':self.side}.get(master,1)
    def arc(self,master,ip,op,itr,otr,slew,load,**kwargs):
        self.calls.append((master,ip,op,itr,otr,slew,load))
        return {'delay_ns':load*.001+slew*.1,'output_slew_ns':load*.002+slew*.2,'extrapolated':False}


def fixture():
    model={'instances':{},'pins':{},'components':{},'affected_components':['nQ'],
        'all_affected_components':['nQ'],'unknown_input_components':[],'unsupported_input_traces':[],
        'wire_rc':{t:{'capacitance_ff_um':0,'resistance_kohm_um':0} for t in ['bottom','upper']},'hbt_models':{}}
    for name,b,m in [('q','REG','REG'),('g','FA_B','FA_M'),('s','SIDE_B','SIDE_M'),('r','REG','REG')]:
        model['instances'][name]={'B':{'master':b,'tier':'bottom'},'M':{'master':m,'tier':'bottom'}}
    for index,fullname in enumerate(['q/CK','q/Q','g/A','g/Z','s/A','r/D']):
        n,p=fullname.split('/');model['pins'][fullname]={'instance':n,'pin':p,'B':{'xy_um':[index,0]},'M':{'xy_um':[index,0]}}
    model['components']={'nQ':{'driver':'q/Q','receivers':['g/A','s/A'],'hbt':{'B':None,'M':None}},
        'ng':{'driver':'g/Z','receivers':['r/D'],'hbt':{'B':None,'M':None}}}
    stage={'input':'q/CK','output':'q/Q','input_transition':'rise','output_transition':'rise',
        'timing_type':'rising_edge','when':None,'when_policy':'unique_observed_arc',
        'B_input':{'arrival_ns':0,'slew_ns':0},'B_output':{'arrival_ns':.15,'slew_ns':.03,'load_ff':6}}
    tail={'input':'g/A','output':'g/Z','input_transition':'rise','output_transition':'rise',
        'timing_type':'combinational','when':None,'when_policy':'requires_selection_if_electrically_changed',
        'B_input':{'arrival_ns':.15,'slew_ns':.02},'B_output':{'arrival_ns':.25,'slew_ns':.03,'load_ff':1}}
    model['traces']=[{'id':'p0','endpoint':'r/D','entry_fixed':True,'B_slack_ns':-.2,'stages':[stage,tail],
        'terminal':{'pin':'r/D','transition':'rise','B':{'arrival_ns':.25,'slew_ns':.03}}}]
    model['launch_observations']=[{'id':'p0','endpoint':'r/D','stage':stage,'fixed_entry_verified':True,'tail_parse_status':'parsed'}]
    model['trace_incidence_manifest']=[{'id':'p0','endpoint':'r/D','affected':True,'incidence_complete':True}]
    return model


class PartialTests(unittest.TestCase):
    def test_adapter_preserves_first_stage_when_tail_parse_fails(self):
        class Arc:
            attrs={'related_pin':'CK','timing_type':'rising_edge','timing_sense':'non_unate'}
            def children(self,k):return [object()] if k=='cell_rise' else []
        class Pin:
            def __init__(self,arcs):self.arcs=arcs
            def children(self,k):return self.arcs if k=='timing' else []
        class Lib:
            time_ns=cap_ff=1
            def pin(self,m,p):return Pin([Arc()] if p=='Q' else [])
        data={'dbu':1000,'instances':{},'nets':{}}
        geom={'dbu':1000,'pins':{},'masters':{}}
        for n,m,seq in [('q','REG_bottom',True),('g','FA_bottom',False),('r','REG_bottom',True)]:
            data['instances'][n]={'master':m,'sequential':seq,'xy':[0,0],'orient':'R0','box':[0,0,1000,1000]}
        def p(n,pin,io):return {'kind':'I','name':n,'pin':pin,'io':io}
        groups=[{'key':'nQ','hbts':[],'nets':['nQ'],'endpoints':[p('q','Q','OUTPUT'),p('g','A','INPUT')]},
            {'key':'ng','hbts':[],'nets':['ng'],'endpoints':[p('g','Z','OUTPUT'),p('r','D','INPUT')]}]
        for g in groups:data['nets'][g['key']]={'pins':g['endpoints']}
        points=[]
        for full in ['q/CK','q/Q','g/A','g/Z','r/D']:
            n,pin=full.split('/');geom['pins'][full]={'valid':True,'xy_dbu':[0,0]}
            points.append({'pin':full,'master':data['instances'][n]['master'],'polarity':'rise',
                'arrival_ns':0 if pin=='CK' else .1,'slew_ns':0 if pin=='CK' else .01,'load_ff':1,'delay_ns':.01})
        path={'endpoint':'r/D','mode':'max','slack_ns':-.2,'points':points}
        with patch.object(inputs,'component_groups',return_value=groups):
            model=inputs.build_model(data,geom,{},[path],{'r/D':-.2},{m:Lib() for m in ['REG_bottom','FA_bottom']},
                suffixes={'bottom':'_bottom','upper':'_upper'},rc={'capacitance_ff_um':0,'resistance_kohm_um':0})
        self.assertEqual(model['traces'],[])
        self.assertEqual(model['launch_observations'][0]['tail_parse_status'],'unsupported')
        result=core.rank_boundary_delta(model,ToyLibrary())
        self.assertEqual(result['supported_traces'],[])
        self.assertEqual(result['partial_launch_estimates'][0]['status'],'estimated')
        self.assertTrue(result['partial_launch_estimates'][0]['unsupported_successors'])

    def test_propagation_failure_retains_signed_Q_and_reuses_stage(self):
        model=fixture();lib=ToyLibrary();result=core.rank_boundary_delta(model,lib)
        p=result['partial_launch_estimates'][0]
        self.assertEqual(p['status'],'estimated');self.assertEqual(p['delta_load_ff'],-3)
        self.assertLess(p['delta_CKQ_delay_ns'],0);self.assertLess(p['delta_Q_slew_ns'],0)
        self.assertEqual(len([c for c in lib.calls if c[2]=='Q']),2) # B/M once, not twice for sidecar+trace
        self.assertIn('conditional',p['unsupported_successors'][0]['reason'])
        f=rank.local_rank_features(model,result,{'r/D':-.2})
        self.assertIsNone(f['local_priority_key_ascending']);self.assertEqual(f['supported_endpoints'],0)
        self.assertIsNone(f['global_TNS_prediction'])

    def test_launch_unsupported_is_load_only_or_unknown_never_zero_delay(self):
        model=fixture();model['traces'][0]['stages'][0]['when_policy']='requires_selection_if_electrically_changed'
        result=core.rank_boundary_delta(model,ToyLibrary());p=result['partial_launch_estimates'][0]
        self.assertEqual(p['status'],'load_only');self.assertIsNone(p['delta_CKQ_delay_ns']);self.assertEqual(p['delta_load_ff'],-3)
        model=fixture();model['launch_observations'][0]['fixed_entry_verified']=False
        p=core.rank_boundary_delta(model,ToyLibrary())['partial_launch_estimates'][0]
        self.assertEqual(p['status'],'unsupported');self.assertNotIn('delta_load_ff',p)

    def test_dedup_tags_but_preserve_polarity_and_workpoint(self):
        model=fixture();o=model['launch_observations'][0]
        for tag,end,change in [('p1','other/D',None),('p2','third/D','polarity'),('p3','fourth/D','load')]:
            x=copy.deepcopy(o);x.update(id=tag,endpoint=end)
            if change=='polarity':x['stage']['output_transition']='fall'
            if change=='load':x['stage']['B_output']['load_ff']=7
            model['launch_observations'].append(x)
        model['launch_observations'].append(copy.deepcopy(o))
        rows=core.rank_boundary_delta(model,ToyLibrary())['partial_launch_estimates']
        self.assertEqual(len(rows),3)
        both=next(x for x in rows if 'other/D' in x['endpoint_incidence'])
        self.assertEqual(len(both['trace_incidences']),2);self.assertEqual(both['delta_load_ff'],-3)

    def test_offpath_load_cost_and_full_key_unchanged_no_dispatch(self):
        model=fixture();result=core.rank_boundary_delta(model,ToyLibrary(side=9))
        p=result['partial_launch_estimates'][0]
        self.assertEqual(p['delta_load_ff'],4);self.assertGreater(p['delta_CKQ_delay_ns'],0)
        self.assertIn('s/A',p['unknown_receiver_incidences'])
        model['traces'][0]['stages'][1]['when_policy']='unique_observed_arc'
        result=core.rank_boundary_delta(model,ToyLibrary());a=rank.local_rank_features(model,result,{'r/D':-.2})
        old=copy.deepcopy(model);old.pop('launch_observations')
        baseline=core.rank_boundary_delta(old,ToyLibrary());b=rank.local_rank_features(old,baseline,{'r/D':-.2})
        self.assertEqual(result['supported_traces'],baseline['supported_traces'])
        self.assertEqual(a['local_priority_key_ascending'],b['local_priority_key_ascending'])
        self.assertFalse(a['partial_launch_features']['dispatch_connected'])


if __name__=='__main__':unittest.main()
