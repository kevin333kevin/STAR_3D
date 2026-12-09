"""New adapter -> preflight pool -> refresh -> real S1 dispatcher, zero native.

Fresh inventory/STA acquisition and unrelated preflight audits are fixtures;
paired normalization, search, admission and scheduling are the actual code.
"""
import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

from general_reassign import workflow as wm
from general_reassign.paired_closure_adapter import propose_paired_closures, admit_initial_paired, FAMILY
from general_reassign.search_policy import next_descriptor, admit_feedback

BASE={'setup_tns_ns':-6.,'setup_wns_ns':-3.,'hold_tns_ns':0.,'hold_wns_ns':0.}


def fixture():
    data={'dbu':1,'manufacturing_grid_dbu':1,'core':[0,0,100,1],'die':[0,0,100,1],'instances':{},'masters':{},
          'nets':{},'hbt_pins':{},'ports':{},'rows':[],'wire_status':{}}
    for m,w,pins in [('P',20,{'A':{'io':'INPUT'},'Z':{'io':'OUTPUT'}}),
                     ('D',25,{'A':{'io':'INPUT'},'Z':{'io':'OUTPUT'}}),
                     ('E',5,{'D':{'io':'INPUT'},'Q':{'io':'OUTPUT'}}),
                     ('L',1,{'A':{'io':'INPUT'},'Z':{'io':'OUTPUT'}})]:
        for t in ('bottom','upper'):
            data['masters'][m+'_'+t]={'width':w,'height':1,'pins':pins}
    for m in ('HBT_BOTIN','HBT_TOPIN'):
        data['masters'][m]={'width':1,'height':1,'pins':{}}
    def inst(n,m,**extra):
        data['instances'][n]={'name':n,'master':m,'box':[0,0,data['masters'][m]['width'],1],
             'xy':[0,0],'orient':'R0','status':'PLACED','sequential':False,'block':False,**extra}
    def bridge(key,driver,load,dt):
        lt='upper' if dt=='bottom' else 'bottom'
        h='h_'+key; hm='HBT_BOTIN' if dt=='bottom' else 'HBT_TOPIN';inst(h,hm)
        for t in ('bottom','upper'):
            n=key+'_'+t
            endpoint={'kind':'I','name':driver if t==dt else load,
                      'pin':'Z' if t==dt else ('D' if load.startswith('e') else 'A'),
                      'io':'OUTPUT' if t==dt else 'INPUT'}
            data['nets'][n]={'name':n,'sigtype':'SIGNAL','pins':[endpoint,
                {'kind':'I','name':h,'pin':'BOT' if t=='bottom' else 'TOP','io':'INPUT' if t==dt else 'OUTPUT'}]}
        data['hbt_pins'][h]={'BOT':{'net':key+'_bottom'},'TOP':{'net':key+'_upper'}}
    for i in range(3):
        inst('p'+str(i),'P_bottom');inst('e'+str(i),'E_upper',sequential=True)
        bridge('n'+str(i),'p'+str(i),'e'+str(i),'bottom')
    inst('d','D_upper');inst('fixed','L_bottom',dont_touch=True)
    bridge('donor','d','fixed','upper')
    entry={'tier_master_suffixes':{'bottom':'_bottom','upper':'_upper'},
           'constraints':{'tier_capacity':{'bottom':.8,'upper':.4},'ordinary_max_displacement_um':50,
                          'hbt':{'local_repair_budget_um':10}},
           'baseline_odb':{'sha256':'fixture_B'},'liberty_files':[],'sdc':{'sha256':'fixture_sdc'}}
    controls={'protected_incident_instances':[],'protected_nets':[],'protected_hbts':[]}
    endpoints={'max':{'e0/D':-3.,'e1/D':-2.,'e2/D':-1.},'min':{}}
    return data,entry,controls,endpoints,{'p0','p1','p2','d'}


def old(i):
    return {'candidate_id':'old_'+str(i),'descriptor_digest':'old_'+str(i),
            'family':'path_boundary','targets':{'ordinary_'+str(i):'X_upper'},
            'lane':'tns','lane_score':1e6,
            'path_evidence':{'endpoint_slacks':{'endpoint':-1.}}}


class PairedClosureIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.data,self.entry,self.controls,self.endpoints,self.eligible=fixture()
        self.proposals=propose_paired_closures(self.data,self.endpoints,eligible=self.eligible,
                           control_scope=self.controls,entry=self.entry)
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.wf=wm.GeneralReassignWorkflow.__new__(wm.GeneralReassignWorkflow)
        self.wf.n=8;self.wf.config_hash='fixture_config'
        self.wf.search={'designs':{'fixture':self.entry}}
        self.wf.config={'search':{'descriptor_cap':4096,'paired_closure':{'enabled':True},
            'path_feedback':{},'endpoint_bulk':{'enabled':False},
            'capacity_compensation':{'variants_per_seed':4},'complement_order':{'enabled':True}}}
        self.pool={'eligible_cells':sorted(self.eligible),'families':['path_boundary'],
                   'descriptors':[old(i) for i in range(4096)]}
        native=patch.object(wm.NativeRunner,'run_tcl',side_effect=AssertionError('native forbidden'))
        native.start();self.addCleanup(native.stop)

    def preflight(self):
        bundle=self.root/'search/bundle';bundle.mkdir(parents=True,exist_ok=True)
        (bundle/'manifest.json').write_text('{}')
        (self.root/'search/placement_B/placement').mkdir(parents=True,exist_ok=True)
        self.wf._runner=MagicMock(return_value=MagicMock(run_tcl=MagicMock(side_effect=AssertionError('native forbidden'))))
        with ExitStack() as stack:
            values={'_run_ok':True,'parse':self.data,'read_metrics':BASE,
                    'read_endpoint_slacks':self.endpoints,'read_clock_nets':set(),
                    'sdc_role_nets':{'protected_nets':[]},'control_master_pins':{},
                    'discover_controls':self.controls,'physical_audit':{'passed':True},
                    'canonical_solution':'fixture_identity','digest':'fixture_token',
                    'graph_summary':{},'endpoint_audit':{},'generate_descriptors':copy.deepcopy(self.pool)}
            for name,value in values.items():stack.enter_context(patch.object(wm,name,return_value=value))
            def expansion(data,descriptors,*args,**kwargs):
                self.assertFalse(any(d.get('family')==FAMILY for d in descriptors['descriptors']))
                return descriptors
            expanded=stack.enter_context(patch.object(wm,'expand_capacity_descriptors',side_effect=expansion))
            out=self.wf._preflight('fixture',self.root)
            expanded.assert_called_once()
            return out

    def test_real_adapter_plain_ids_exact_maps_pressure_and_control(self):
        ds=self.proposals['descriptors']
        self.assertEqual([d['candidate_id'] for d in ds],['paired_closure_0','paired_closure_1','paired_closure_2'])
        self.assertEqual([d['targets'] for d in ds],[{'d':'D_bottom','p'+str(i):'P_upper'} for i in range(3)])
        self.assertTrue(all(d['descriptor_digest']==d['candidate_id'] for d in ds))
        self.assertTrue(all(d['paired_closure_evidence']['capacity_passed'] for d in ds))
        changed=copy.deepcopy(self.endpoints);changed['max']['e2/D']=-5.
        latest=propose_paired_closures(self.data,changed,eligible=self.eligible,control_scope=self.controls,entry=self.entry)
        self.assertIn('p2',latest['descriptors'][0]['targets'])
        controls={**self.controls,'protected_incident_instances':['d']}
        self.assertEqual(propose_paired_closures(self.data,self.endpoints,eligible=self.eligible,
                         control_scope=controls,entry=self.entry)['descriptors'],[])

    def test_preflight_after_expansion_reserves_three_in_full_pool(self):
        pre=self.preflight();ds=pre['descriptors']['descriptors']
        self.assertEqual(len(ds),4096)
        self.assertEqual([d['candidate_id'] for d in ds[:3]],['paired_closure_0','paired_closure_1','paired_closure_2'])
        self.assertIn(FAMILY,pre['descriptors']['families'])
        saved=json.loads((self.root/'search/descriptors.json').read_text())
        self.assertEqual(saved['paired_closure_admission']['admitted_ids'],[d['candidate_id'] for d in ds[:3]])

    def test_disabled_preflight_does_not_add_candidates(self):
        self.wf.config['search']['paired_closure']['enabled']=False
        pre=self.preflight()
        self.assertEqual(pre['descriptors']['descriptors'],self.pool['descriptors'])
        self.assertFalse((self.root/'search/paired_closure_features.json').exists())

    def test_duplicate_map_retains_lineage_and_restricted_pool_never_grows(self):
        duplicate={**old(0),'targets':self.proposals['descriptors'][0]['targets']}
        pool={**self.pool,'descriptors':[duplicate]+self.pool['descriptors']}
        r=admit_initial_paired(pool,self.proposals,cap=2)
        self.assertEqual(len(r['descriptors']),2)
        self.assertIn('old_0',[x['candidate_id'] for x in r['descriptors'][0]['proposal_lineage']])
        self.assertEqual(r['descriptors'][0]['targets'],duplicate['targets'])

    def test_actual_dispatch_refresh_s1_reaches_slots_1_5_9_within_16(self):
        pre=self.preflight();pending=list(pre['descriptors']['descriptors']);records=[];slots=[]
        self.wf.config['search']['path_feedback']={'feedback_beam':8,'max_segment_cells':4,
            'max_union_cells':16,'descriptor_cap':512}
        additions=[{**old(5000+i),'lane_score':1e12} for i in range(100)]
        with patch.object(wm,'feedback_unions',return_value=additions), \
             patch.object(wm,'expand_capacity_descriptors',return_value={'descriptors':additions}), \
             patch.object(wm,'read_endpoint_slacks',return_value=self.endpoints):
            for attempt in range(1,17):
                desc=self.wf._next_search_descriptor(self.root,pre,records,pending,16)
                records.append({'candidate_id':desc['candidate_id'],'descriptor':desc,'status':'failed'})
                if desc['family']==FAMILY:slots.append((attempt,desc['candidate_id']))
                if attempt in (4,8,12):
                    before={d['candidate_id'] for d in pending if d['family']==FAMILY}
                    self.wf._refresh_path_feedback('fixture',self.root,pre,records,pending)
                    after={d['candidate_id'] for d in pending if d['family']==FAMILY}
                    self.assertEqual(before,after)
                    self.assertLessEqual(len(pending),4096)
        self.assertEqual(slots,[(1,'paired_closure_0'),(5,'paired_closure_1'),(9,'paired_closure_2')])
        self.assertEqual(len(records),16)
        self.assertIsNone(self.wf._next_search_descriptor(self.root,pre,records,pending,16))

    def test_missing_slot_falls_back_and_admission_does_not_consume_slots(self):
        pool=[old(0),copy.deepcopy(self.proposals['descriptors'][1])]
        self.assertEqual(next_descriptor(list(pool),[],BASE)['candidate_id'],'old_0')
        admitted=admit_feedback(pool,[],BASE,2)
        self.assertEqual(len(admitted),2)
        records=[{'candidate_id':'x'+str(i),'descriptor':old(i),'status':'failed'} for i in range(4)]
        self.assertEqual(next_descriptor(pool,records,BASE)['candidate_id'],'paired_closure_1')

    def test_mechanism_class_is_distinct_without_slot_reservations(self):
        records=[{'candidate_id':'o','descriptor':old(0),'status':'failed'}]
        chosen=next_descriptor([old(1),self.proposals['descriptors'][0]],records,BASE,reserve_initial_paired=False)
        self.assertEqual(chosen['family'],FAMILY)


if __name__=='__main__':unittest.main()
