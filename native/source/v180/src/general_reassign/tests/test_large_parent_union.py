"""Necessary synthetic checks against isolated modules; no native or hashes."""
import copy
import itertools
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from general_reassign import path_feedback as pf, search_policy as sp
from general_reassign.large_parent_union import capacity_limit_failure
from general_reassign.resources import ResourceManager

BASE={'setup_tns_ns':-10.,'setup_wns_ns':-1.,'hold_tns_ns':0.,'hold_wns_ns':0.}
SUFFIX={'bottom':'_bottom','upper':'_upper'}


def descriptor(names,cid='segment',source=None):
    return {'candidate_id':cid,'family':'path_boundary','targets':{n:'X_upper' for n in names},
            'lane':'wns','lane_score':.1,'rationale':'synthetic',
            'path_evidence':{'observation_candidate_id':source}}


def parent(size=256,cid='parent',prefix='p'):
    return {'candidate_id':cid,'status':'complete','physical_passed':True,'timing_passed':True,
            'descriptor':descriptor([prefix+str(i) for i in range(size)],cid),
            'metrics':{**BASE,'setup_tns_ns':-8.}}


def emit(data,names,suffixes,family,reason,*,score=0,lane='wns',evidence=None):
    d=descriptor(names,'synthetic_'+str(next(emit.ids)))
    d.update(family=family,lane_score=score,lane=lane,rationale=reason,path_evidence=evidence)
    return d
emit.ids=itertools.count()


def generate(records,segments,eligible=None,**kw):
    if eligible is None:
        eligible=set().union(*(set(r['descriptor']['targets']) for r in records),*(set(s['targets']) for s in segments))
    with patch.object(pf,'_descriptor',side_effect=emit):
        return pf.feedback_unions({},records,segments,baseline=BASE,suffixes=SUFFIX,eligible=eligible,**kw)


class Checks(unittest.TestCase):
    def test_small16_unchanged_large_novel16_total272_and_leader_pair(self):
        for size,extra,wanted in ((15,1,1),(15,2,0),(16,1,0),(240,4,1),(256,16,1),(256,17,0),(272,1,0)):
            with self.subTest(size=size,extra=extra):
                ds=generate([parent(size)],[descriptor(['n'+str(i) for i in range(extra)])])
                self.assertEqual(len(ds),wanted)
                if wanted:self.assertEqual(len(ds[0]['targets']),size+extra)
        p=parent(240);q=copy.deepcopy(p);q['candidate_id']='second'
        q['descriptor']=descriptor(list(p['descriptor']['targets'])[4:]+['q0','q1','q2','q3'],'second')
        ds=generate([p,q],[])
        self.assertEqual([len(d['targets']) for d in ds],[244])

    def test_positive_hold_and_parent_binding_are_existing_policy(self):
        p=parent();s=descriptor(['new'],source='parent')
        for change in ({'status':'failed'},{'physical_passed':False},{'timing_passed':False},
                       {'metrics':BASE}):
            self.assertEqual(generate([{**p,**change}],[s]),[])
        # Hold is outside this experiment's acceptance objective.
        self.assertEqual(len(generate([{**p,'metrics':{**p['metrics'],'hold_wns_ns':-1e-12}}],[s])),1)
        # Preserve existing any-setup-positive policy, not an extra both-positive gate.
        p['metrics']={**BASE,'setup_tns_ns':-11.,'setup_wns_ns':-.8}
        ds=generate([p],[s,descriptor(['wrong'],source='other_parent')])
        self.assertEqual(len(ds),1)
        self.assertEqual(ds[0]['lane_score'],.1)  # no parent/partner gain addition
        self.assertNotIn('wrong',ds[0]['targets'])

    def test_filter_novel_seen_eligibility_and_limit_before_residual32(self):
        p=parent();names=list(p['descriptor']['targets'])
        known=descriptor(names+['known'],'already')
        records=[p,{'candidate_id':'already','status':'failed','descriptor':known}]
        invalid=[descriptor([names[i%len(names)]],str(i)) for i in range(32)]
        invalid += [descriptor(['known']),descriptor(['bad']),descriptor(['too'+str(i) for i in range(17)])]
        segments=invalid+[descriptor(['n'+str(i)],'valid'+str(i)) for i in range(40)]
        eligible=set(names)|{'known'}|{'too'+str(i) for i in range(17)}|{'n'+str(i) for i in range(40)}
        ds=generate(records,segments,eligible)
        self.assertEqual(len(ds),32)
        self.assertEqual([d['path_evidence']['partner_descriptor_id'] for d in ds],['valid'+str(i) for i in range(32)])

    def test_existing_parent_beam_and_caller_union_cap_and_zero_budget(self):
        records=[parent(17,'r'+str(i),'r'+str(i)+'_') for i in range(9)]
        segments=[descriptor(['n'+str(i)],str(i)) for i in range(32)]
        ds=generate(records,segments,cap=512)
        self.assertEqual(len(ds),256)
        self.assertEqual(len(generate(records,segments,cap=128)),128)
        self.assertTrue(all(d['path_evidence']['current_seed_candidate_id']!='r8' for d in ds))
        self.assertEqual(generate(records,segments,cap=0),[])
        self.assertEqual(generate(records,segments,beam=0),[])

    def expand(self,extra,limit):
        p=parent(256);seed=generate([p],[descriptor(['n'+str(i) for i in range(extra)])])[0]
        names=list(seed['targets'])
        instances={n:{'name':n,'master':'X_bottom','xy':[0,0],'box':[0,0,1,1]} for n in names}
        instances.update({f'd{i}':{'name':f'd{i}','master':'X_upper','xy':[0,0],'box':[0,0,1,1]} for i in range(4)})
        data={'dbu':1,'core':[0,0,1000,1],'instances':instances,'masters':{m:{'width':1,'height':1} for m in ('X_bottom','X_upper')},
              'nets':{},'hbt_pins':{}}
        entry={'tier_master_suffixes':SUFFIX,'constraints':{'tier_capacity':{'bottom':.5,'upper':limit/1000},'ordinary_max_displacement_um':50}}
        with patch.object(sp,'digest',side_effect=lambda _: 'synthetic_capacity_'+str(next(emit.ids))):
            out=sp.expand_capacity_descriptors(data,{'descriptors':[seed],'eligible_cells':list(instances)},
                {'max':{},'min':{}},entry=entry,options={'beam_width':8,'branch_width':16,'max_donors':4,'variants_per_seed':4},
                cap=128,feedback_records=[p],baseline=BASE)
        return seed,out

    def test_actual_indexed_capacity_donors_inside_limits_pass_admission(self):
        seed,out=self.expand(extra=12,limit=268)
        self.assertTrue(out['descriptors'])
        for d in out['descriptors']:
            self.assertEqual(len(d['targets']),272)
            self.assertEqual(len(d['capacity_compensation']['donors']),4)
            self.assertEqual(d['capacity_compensation']['areas_dbu2']['upper'],268)
            self.assertIsNone(capacity_limit_failure(seed,d['targets']))
        selected=sp.admit_feedback(out['descriptors'],[],BASE,1)
        self.assertEqual(len(selected),1)
        self.assertEqual(sp.next_descriptor(list(selected),[],BASE)['targets'],selected[0]['targets'])

    def test_actual_capacity_donors_over272_not_admitted_or_replaced_by_raw_seed(self):
        seed,out=self.expand(extra=16,limit=272)
        self.assertEqual(out['descriptors'],[])
        reason=out['capacity_expansion']['seeds'][0]['union_limit_rejections'][0]
        self.assertEqual(reason['reason'],'total_targets_exceeded')
        self.assertEqual(reason['target_count'],276)

    def test_parent_and_union_preserved_and_donors_consume_novel_budget(self):
        seed=generate([parent(240)],[descriptor(['n'+str(i) for i in range(16)])])[0]
        self.assertEqual(capacity_limit_failure(seed,{**seed['targets'],'donor':'X_bottom'}),'added_targets_exceeded')
        missing=dict(seed['targets']);missing.pop('p0')
        self.assertEqual(capacity_limit_failure(seed,missing),'union_targets_changed')
        flipped={**seed['targets'],'p0':'X_bottom'}
        self.assertEqual(capacity_limit_failure(seed,flipped),'union_targets_changed')
        self.assertIsNone(capacity_limit_failure(descriptor(['small']),{'small':'X_upper',**{f'd{i}':'X_bottom' for i in range(20)}}))


if __name__=='__main__':
    unittest.main()
