#!/usr/bin/env python3
"""Execute V180_taiwei_V003 with physical split admission and native data launch intervals."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import traceback

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE/'ported/src'),str(HERE/'ported'),str(HERE)]
from general_reassign.common import artifact, digest, write_json
from run_portfolio import Study, policy_config, POLICIES, program_source_sha256
from adapter.workflow import TargetWorkflow
from adapter.features import load_environment, prepare
from adapter.baseline import evaluate, freeze_postcts
from adapter.timing import phase
from adapter.identity import execution_identity
from adapter.route_audit import route_calls,errors as route_errors,trace_path
sys.path.insert(0,str(HERE/'common'))
from memory_envelope import ensure_bound


class TargetStudy(Study):
    def __init__(self,out,common,features,resource_root):
        super().__init__(out,common);self.features=features;self.resource_root=resource_root

    def workflow(self,design,policy):
        root=self.out/design/'policies'/policy;root.mkdir(parents=True)
        config_path=root/'config.json';write_json(config_path,policy_config(self.common,policy))
        return TargetWorkflow(out_root=root,config_path=config_path,design=design,
                              features=self.features,resource_root=self.resource_root)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    origin=ap.add_mutually_exclusive_group(required=True)
    origin.add_argument('--baseline-run',type=Path)
    origin.add_argument('--flow-environment',type=Path)
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--final-n',type=int,default=8)
    ap.add_argument('--prepare-only',action='store_true')
    args=ap.parse_args()
    if not 1<=args.final_n<=32:ap.error('final-n must be between 1 and 32')
    ensure_bound()
    out=args.out.resolve();out.mkdir(parents=True,exist_ok=False)
    inherited=dict(os.environ)
    if args.flow_environment:
        capture=json.loads(args.flow_environment.read_text());env=capture['environment']
        baseline=out/'baseline';baseline.mkdir()
        write_json(baseline/'target_env.json',capture)
        freeze_postcts(baseline,env)
        for key,value in inherited.items():
            if key.startswith('CELL_REASSIGN_'):env[key]=value
        env.update(CELL_REASSIGN_CANDIDATE_ID='fixed_B',CELL_REASSIGN_DRT_PROFILE='v180_B',CELL_REASSIGN_EXPORT_METRICS='1')
    else:
        baseline=args.baseline_run.resolve();env=load_environment(baseline)
    design=json.loads((baseline/'B_postcts/identity.json').read_text())['design']
    env['CELL_REASSIGN_DESIGN']=design
    if env['PLATFORM']!='nangate45_3D' or design not in ('ibex','jpeg','aes'):
        raise ValueError('current authorized scope is homogeneous nangate45_3D ibex/jpeg/aes')
    env.update(CELL_REASSIGN_ALGORITHM='V180_taiwei_V003')
    for key,value in inherited.items():
        if key.startswith('CELL_REASSIGN_'):env[key]=value
    standalone=not inherited.get('CELL_REASSIGN_STAGE_RECORDS')
    if standalone:
        for key in list(env):
            if key.startswith('CELL_REASSIGN_'):del env[key]
        env.update(CELL_REASSIGN_RUN_ID=out.name+'_'+design+'_V180_taiwei_V003',CELL_REASSIGN_STAGE_RECORDS=str(out/'stage_times.jsonl'),
            CELL_REASSIGN_PARENT_ID='',CELL_REASSIGN_ALGORITHM='V180_taiwei_V003',CELL_REASSIGN_DESIGN=design)
    for key,value in env.items():
        if key.startswith('CELL_REASSIGN_'):os.environ[key]=value
    common=json.loads((HERE/'ported/config.json').read_text())
    common['algorithm_version']='V180_taiwei_V003'
    common['taiwei_split_policy']='physical_connectivity_v1'
    common['taiwei_primary_input_policy']='fixed_native_source_receivers_v1'
    common['taiwei_launch_interval_policy']='native_startpoint_data_interval_v1'
    common['active_designs']=[design];common['policy_portfolio']['workers']=1
    common['policy_portfolio']['final_n']=args.final_n
    common['resources'].update(max_parallel_design_workers=3,search_workers_per_design=1,final_workers_per_design=1,
        system_headroom_gib=8,worker_memory_gib=16,design_memory_limit_bytes=38000000000)
    common['runtime'].update(aggregate_memory_limit_bytes=128000000000,parallel_design_workers=3,max_workers=3,n=args.final_n)
    write_json(out/'config.json',common)
    identity=execution_identity(env,common)
    write_json(out/'execution_identity.json',identity)
    with phase(env,'V180_taiwei_V003_algorithm',kind='root' if standalone else 'parent') as timing_record:
        env['CELL_REASSIGN_PARENT_ID']=timing_record['record_id']
        for key,value in env.items():
            if key.startswith('CELL_REASSIGN_'):os.environ[key]=value
        if args.flow_environment:
            with phase(env,'fixed_baseline_evaluation',kind='parent'):
                baseline_env=dict(env,CELL_REASSIGN_CANDIDATE_ID='fixed_B',CELL_REASSIGN_DRT_PROFILE='v180_B',CELL_REASSIGN_EXPORT_METRICS='1')
                validation=evaluate(baseline,baseline_env)
            if not validation['passed']:raise ValueError('native baseline validation failed: '+repr(validation['errors']))
        validation=json.loads((baseline/'B_final/validation.json').read_text())
        if not validation['passed']:raise ValueError('baseline invalid; it cannot be used for fallback')
        algorithm_status='complete'
        try:
            features=prepare(baseline,out/'features',env)
            study=TargetStudy(out,common,features,HERE.parents[0]/'resource_manager')
            if args.prepare_only:
                for policy in POLICIES:
                    wf=study.workflow(design,policy);study.preflight(wf,design,policy)
                write_json(out/'prepare_result.json',dict(status='complete',policies=list(POLICIES),native_candidate_attempts=0))
                return 0
            with phase(env,'source_controller_search_and_frozen_final',kind='parent'):
                report=study.run_design(design)
            final_audits={}
            for path in sorted((out/design/'final_results').glob('*.json')):
                record=json.loads(path.read_text())
                calls=route_calls(env,record['candidate_id'])
                final_audits[record['candidate_id']]=dict(calls=calls,
                    errors=route_errors(calls,completed=record['status']=='complete'),status=record['status'])
            write_json(out/'final_route_call_audit.json',final_audits)
            if any(item['errors'] for item in final_audits.values()):raise ValueError('native final router call audit failed')
        except Exception as exc:
            if args.prepare_only:raise
            algorithm_status='failed'
            failure=dict(error=type(exc).__name__+': '+str(exc),traceback=traceback.format_exc(),
                baseline_valid=True,no_replacement_attempts=True)
            write_json(out/'algorithm_failure.json',failure)
            report=dict(selection=dict(best_eligible_candidate_id=None,
                fallback_reason='algorithm failure: '+failure['error']))
        best=report['selection']['best_eligible_candidate_id']
        if best is None:
            artifacts=json.loads((baseline/'B_final/validation.json').read_text())['artifacts']
            provenance=dict(source='fixed_B',status='fallback',reason=report['selection']['fallback_reason'])
        else:
            policy,cid=best.split(':',1)
            record=json.loads((out/design/'policies'/policy/'candidates'/cid/'final/final_result.json').read_text())
            calls=route_calls(env,best)
            if route_errors(calls,completed=True):raise ValueError('actual winner router call audit failed: '+repr(calls))
            artifacts=record['routed_artifacts'];provenance=dict(source=best,status='selected',route_calls=calls)
        with phase(env,'selection_commit'):
            committed=out/'selected_handoff';committed.mkdir()
            for name,record in artifacts.items():
                from general_reassign.common import verify_artifact
                shutil.copy2(verify_artifact(record),committed/name)
            provenance.update(artifacts={p.name:artifact(p,kind='selected_evaluated_handoff',key=p.name) for p in committed.iterdir()},
                algorithm_version='V180_taiwei_V003',
                split_admission_policy='physical_connectivity_v1',
                primary_input_policy='fixed_native_source_receivers_v1',
                launch_interval_policy='native_startpoint_data_interval_v1',
                original_controller_sha256=identity['frozen_source']['controller_sha256'],
                frozen_program_sha256=identity['frozen_source']['program_sha256'],
                ported_program_sha256=program_source_sha256(),
                execution_identity=artifact(out/'execution_identity.json',kind='run_execution_identity',key='execution_identity.json'),
                algorithm_status=algorithm_status,
                final_feedback_to_search=False,winner_rerouted=False)
            write_json(out/'commit.json',provenance)
            if args.flow_environment:
                for path in committed.iterdir():shutil.copy2(path,Path(env['RESULTS_DIR'])/path.name)
                write_json(Path(env['RESULTS_DIR'])/'cell_reassignment_commit.json',dict(out=str(out),**provenance))
        print(json.dumps(dict(status='complete',algorithm_status=algorithm_status,design=design,best=provenance['source'],out=str(out))))
    return 0


if __name__=='__main__':sys.exit(main())
