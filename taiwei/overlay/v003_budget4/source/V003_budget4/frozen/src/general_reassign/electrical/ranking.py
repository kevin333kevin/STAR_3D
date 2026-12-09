"""Bounded current-invocation electrical scoring and within-lane ordering."""
import json
from pathlib import Path
import time

from ..common import write_json
from ..propose import read_endpoint_slacks
from .boundary_inputs import build_model, signal_rc
from .geometry_inputs import read_geometry, read_path_observations
from ..shared_libraries import libraries_for
from .boundary_delta import LibertyProvider, rank_boundary_delta
from .native_tree import NativeTree
from .local_rank import local_rank_features
from .model_window import compose_window


def mechanism(desc):
    if desc.get('family') == 'path_partition': return 'path_partition'
    if desc.get('family') == 'joint_partition': return 'joint_partition'
    if desc.get('family')=='paired_closure_exchange': return 'paired_closure'
    if desc.get('family')=='geometry_reduced_bundle': return 'geometry_reduction'
    if desc.get('bulk_evidence', {}).get('discovery_mode') == 'direct_pin_load': return 'partition_load_bulk'
    if desc.get('bulk_evidence'): return 'endpoint_bulk'
    evidence=desc.get('path_evidence',{})
    if evidence.get('current_seed_candidate_id'): return 'feedback_union'
    if evidence.get('endpoint_slacks'): return 'native_path'
    return 'endpoint_neighborhood'


def select_window(nominal,pending,score,*,window_size,records=(),baseline=None):
    """Nominal is already removed. Alternatives stay pending unless selected.

    Unknown support never removes a descriptor or turns into a zero score.
    The native dispatcher still selects the mechanism and objective lane.
    """
    group=(mechanism(nominal),nominal.get('lane','wns'))
    attempt=len(records)+1
    alternatives=[d for d in pending if (mechanism(d),d.get('lane','wns'))==group
        and d.get('paired_closure_evidence',{}).get('initial_attempt_slot',0)<=attempt]
    window=compose_window(nominal,alternatives,records,baseline,window_size)
    observations=[(d,score(d)) for d in window]
    keys={d['candidate_id']:r.get('local_priority_key_ascending') for d,r in observations}
    chosen=nominal
    if keys[nominal['candidate_id']] is not None:
        supported=[d for d,_ in observations if keys[d['candidate_id']] is not None]
        chosen=min(supported,key=lambda d:keys[d['candidate_id']])
    if chosen is not nominal:
        pending.remove(chosen)
        pending.append(nominal)
    return chosen,{'nominal_candidate_id':nominal['candidate_id'],
        'selected_candidate_id':chosen['candidate_id'],'mechanism':group[0],'lane':group[1],
        'window_candidate_ids':[d['candidate_id'] for d in window],
        'local_keys':keys,'priority_applied':chosen is not nominal,
        'predicted_positive_admission_gate':False,'native_budget_changed':False}


class ElectricalScorer:
    def __init__(self,preflight,entry,options,output):
        self.preflight=preflight
        self.entry=entry
        self.options=options
        self.output=Path(output)
        self.output.mkdir(parents=True,exist_ok=True)
        self.completed={p.stem:json.loads(p.read_text()) for p in self.output.glob('*.json')}
        self.ready=False
        self.tree_cache={}
        self.tree=None

    def prepare(self):
        if self.ready:return
        pre=self.preflight
        bundle=Path(pre['bundle'])
        self.geometry=read_geometry(pre['electrical_geometry'])
        self.paths=read_path_observations(Path(pre['placement_dir'])/'setup_paths.rpt')
        self.slacks=read_endpoint_slacks(Path(pre['placement_dir'])/'endpoints.tsv')['max']
        self.libraries=libraries_for(pre)
        self.provider=LibertyProvider(self.libraries)
        self.rc=signal_rc(bundle/'setRC.tcl')
        self.ready=True

    def open_window(self):
        self.prepare()
        self.tree=NativeTree(self.geometry['dbu'])
        self.tree.cache=self.tree_cache

    def close_window(self):
        if self.tree is not None:
            tree=self.tree
            self.tree=None
            tree.close()

    def score(self,descriptor):
        cid=descriptor['candidate_id']
        if cid in self.completed:return self.completed[cid]
        if len(self.completed)>=int(self.options['max_model_evaluations']):
            return {'status':'model_budget_exhausted','local_priority_key_ascending':None}
        started=time.monotonic()
        try:
            if len(descriptor['targets'])>int(self.options['max_targets']):
                raise ValueError('target count exceeds configured model-work bound')
            model=build_model(self.preflight['data'],self.geometry,descriptor['targets'],
                self.paths,self.slacks,self.libraries,suffixes=self.entry['tier_master_suffixes'],rc=self.rc,
                terminal_geometry=self.preflight.get('terminal_geometry'))
            result=rank_boundary_delta(model,self.provider,tree_builder=self.tree)
            features=local_rank_features(model,result,self.slacks)
            row={k:v for k,v in features.items() if k!='endpoint_features'}
            if self.options.get('partial_prefix_enabled'):
                from .prefix_policy import prefix_features
                row['partial_prefix_features']=prefix_features(result)
            row.update(status='modeled',supported_traces=len(result['supported_traces']),
                unsupported_traces=len(result['unsupported_traces']),assumptions=model['assumptions'])
        except (ValueError,KeyError,TypeError,IndexError,RuntimeError) as exc:
            row={'status':'unsupported_model','reason':str(exc),'local_priority_key_ascending':None}
        row.update(candidate_id=cid,model_elapsed_s=time.monotonic()-started,
            waveform_source='current invocation fresh B',geometry_source='B pin geometry and paired-master shapes before legalization',
            native_STA_calls=0,router_calls=0,model='native_STT_NLDM_local_rank_v1')
        self.completed[cid]=row
        write_json(self.output/(cid+'.json'),row)
        return row
