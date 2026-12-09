"""Full V180 host/controller mechanisms with TaiWei native stage adapters."""
from copy import deepcopy
import json
import math
from pathlib import Path
import shlex
import shutil

from general_reassign.workflow import GeneralReassignWorkflow
from general_reassign.common import artifact, append_jsonl, digest, sha256, verify_artifact, write_json
from general_reassign.control import control_master_pins, discover_controls
from general_reassign.inventory import canonical_solution, logical_signature, tier
from general_reassign.propose import read_clock_nets, read_endpoint_slacks, sdc_role_nets
from general_reassign.resources import ResourceManager
from general_reassign.runner import read_metrics
from general_reassign.topology import plan_migration
from general_reassign.ordinary_scope import legalize as host_legalize
from general_reassign.explicit_ordinary import apply as explicit_legalize
from general_reassign.geometry_contract import ordinary_ledger, make_contract, audit_readback
from general_reassign.placement import physical_audit
from general_reassign.tier_dpl import merge_legalized_poses, read_poses, retained_cells, write_protected
from general_reassign.audit import (spef_annotation_audit, route_coverage,
    compare_routed_state, repeat_timing_difference, parse_drc_count)
from general_reassign.electrical.geometry_inputs import read_geometry

from .audit import connectivity, endpoint_audit, liberty_coverage, design_summary
from .features import load_environment
from .model import SUFFIXES
from .native import TargetRunner, read_inventory
from .timing import phase
from .names import normalize_measurement
from .route_audit import route_calls, errors as route_errors
from .grt_cache import evaluate_grt
from .candidate_cache import evaluate_candidate


class TargetWorkflow(GeneralReassignWorkflow):
    def __init__(self, *, out_root, config_path, design, features, resource_root):
        self.out_root=Path(out_root).resolve()
        self.out_root.mkdir(parents=True,exist_ok=True)
        self.work_root=Path(__file__).resolve().parents[1]/'ported'
        self.report_root=self.out_root/'reports'
        self.config_path=Path(config_path)
        self.config=json.loads(self.config_path.read_text())
        self.config_hash=digest(self.config)
        self.features=deepcopy(features)
        self.baseline_run=Path(features['run'])
        self.target_environment=load_environment(self.baseline_run)
        self.target_environment['CELL_REASSIGN_ALGORITHM']='V180_taiwei_V003'
        self.flow=Path(self.target_environment['FLOW_HOME'])
        self.common=Path(__file__).resolve().parents[1]/'common'
        self.designs=[design]
        self.n=int(self.config['policy_portfolio']['final_n'])
        self.requested_workers=self.effective_workers=1
        entry=deepcopy(features['entry'])
        # Accept only the current homogeneous target schema.
        entry['constraints']['tier_capacity']=dict(bottom=0.8,upper=0.8)
        self.search=dict(designs={design:entry})
        self.evaluation=dict(designs={design:dict(target_run=str(self.baseline_run))})
        self.resource_manager=ResourceManager(Path(resource_root),memory_gib=16,headroom_gib=8)
        self.search_program=self.work_root/'src/general_reassign'
        self.evaluation_program=self.common

    def _environment(self, candidate=''):
        env=dict(self.target_environment)
        env['CELL_REASSIGN_CANDIDATE_ID']=(self.config['policy_id']+':'+candidate) if candidate else ''
        # Controller invocation supplies its own identity; a reused baseline's
        # original none timing files must never receive algorithm records.
        import os
        for key,value in os.environ.items():
            if key.startswith('CELL_REASSIGN_'): env[key]=value
        env['CELL_REASSIGN_ALGORITHM']='V180_taiwei_V003'
        env['CELL_REASSIGN_CANDIDATE_ID']=(self.config['policy_id']+':'+candidate) if candidate else ''
        env['CELL_REASSIGN_DRT_PROFILE']='v180_B'
        env['CELL_REASSIGN_EXPORT_METRICS']='1'
        return env

    def _runner(self, design, bundle=None, **kwargs):
        return TargetRunner(self._environment(),self.flow,
                            timeout_s=int(self.config.get('target_native_timeout_s',7200)))

    def _preflight(self, design, design_root):
        env=self._environment()
        with phase(env,'pure_search_feature_preflight',kind='parent'):
            f=self.features
            data=read_inventory(f['inventory'])
            data['interconnect_model']='taiwei_signal_nets'
            data['master_compatibility']=json.loads(Path(f['compatibility']).read_text())
            entry=self.search['designs'][design]
            bundle=Path(f['bundle'])
            placement_output=Path(f['placement_dir'])
            endpoint_slacks=read_endpoint_slacks(placement_output/'endpoints.tsv')
            clock_nets=read_clock_nets(placement_output/'clock_nets.hex')
            libs=sorted(bundle.glob('lib_*.lib'))
            roles=sdc_role_nets(bundle/'approved.sdc',data)
            controls=discover_controls(data,control_master_pins(data,libs),clock_nets)
            protected=set(controls['protected_incident_instances'])
            protected.update(n for n,i in data['instances'].items() if i.get('target_protected')
                or i.get('dont_touch') or i.get('sequential') or i.get('block')
                or i.get('status') in {'FIRM','LOCKED','COVER'})
            protected.update(p['name'] for n in roles['protected_nets']
                for p in data['nets'].get(n,{}).get('pins',[]) if p['kind']=='I')
            controls['protected_incident_instances']=sorted(protected)
            controls['fixed_B_sha256']=entry['baseline_odb']['sha256']
            controls['library_sha256']={p.name:sha256(p) for p in libs}
            roles['protected_nets']=sorted(set(roles['protected_nets'])|set(controls['protected_nets']))
            search_root=Path(design_root)/'search';search_root.mkdir(parents=True,exist_ok=True)
            canonical_baseline=search_root/'placement_B/placement'
            canonical_baseline.parent.mkdir(parents=True,exist_ok=True)
            if not canonical_baseline.exists():canonical_baseline.symlink_to(placement_output,target_is_directory=True)
            write_json(search_root/'control_scope.json',controls)
            write_protected(search_root/'protected.hex',protected)
            physical=self._physical(data,data,{},protected=protected)
            write_json(search_root/'baseline_physical_noop.json',physical)
            if not physical['passed']:
                raise ValueError('target B no-op physical audit failed: '+repr(physical['errors'][:8]))
            ep=endpoint_audit(placement_output)
            if not ep['complete']:raise ValueError('target B endpoint coverage is incomplete')
            pre=self._prepare_descriptors(design,search_root,entry,bundle,f['bundle_manifest'],
                data,placement_output,f['early_reference'],endpoint_slacks,clock_nets,controls,roles,
                Path(f['electrical_geometry']),read_geometry(f['electrical_geometry']))
            pre['target_endpoint_audit']=ep
            pre['target_protected_file']=str(search_root/'protected.hex')
            write_json(search_root/'target_applicability.json',dict(
                platform='nangate45_3D',homogeneous_only=True,
                verified_master_pairs=len(data['master_compatibility']['pairs']),
                excluded_masters=data['master_compatibility']['excluded'],
                eligible_instances=len(pre['descriptors']['eligible_cells']),
                protected_instances=len(protected),
                hbt_geometry=dict(status='not_applicable',reason='TaiWei HBTs are routing vias; explicit HBT-cell placement is not applicable'),
                algorithm_version='V180_taiwei_V003',
                split_admission_policy='physical_connectivity_v1',
                policies={name:dict(entry='retained source controller policy_config',
                    core='source generation, feedback, bounded dispatch and response selection retained') for name in
                    ('grt_joint_partition','grt_paired_interaction','grt_native_repair','grt_endpoint_coloring')}))
            return pre

    def _physical(self, before, after, targets, *, protected, ordinary=None):
        result=physical_audit(before,after,suffixes=SUFFIXES,targets=targets,
            displacement_cap_um=45.0,capacity_fraction=dict(bottom=0.8,upper=0.8),
            hbt_budget_um=0.0,hbt_records={},ordinary_records=ordinary or {},
            protected_instances=set(protected),protected_hbts=set())
        result['hbt_geometry']=dict(status='not_applicable',reason='HBT routing vias are handled by the original native router')
        return result

    def _directories(self, root, env):
        env=dict(env)
        for variable,name in (('RESULTS_DIR','results'),('REPORTS_DIR','reports'),('LOG_DIR','logs'),('OBJECTS_DIR','objects')):
            path=Path(root)/name;path.mkdir(parents=True,exist_ok=True);env[variable]=str(path)
        return env

    def _native_legalize(self, before, topology, descriptor, root, runner, env, protected):
        root.mkdir(parents=True,exist_ok=True)
        write_protected(root/'protected.hex',protected|retained_cells(descriptor))
        poses={}
        for side in ('bottom','upper'):
            runner.run(self.common/'tier_dpl.tcl',root/side,label='tier_legalize_'+side,environment={
                'TIER_DPL_SCRIPT':str(self.search_program/'tier_dpl.tcl'),
                **env,'TIER_DPL_INPUT':str(root.parent/'topology/topology.odb'),
                'TIER_DPL_SUFFIX':SUFFIXES[side],'TIER_DPL_PROTECTED':str(root/'protected.hex'),
                'TIER_DPL_POSES':str(root/(side+'_poses.tsv')),
                'TIER_DPL_REPORT':str(root/(side+'_dpl.rpt')),
                'TIER_DPL_MAX_DISPLACEMENT_UM':'45'})
            poses[side]=read_poses(root/(side+'_poses.tsv'))
        return merge_legalized_poses(before,topology,descriptor['targets'],poses,
            suffixes=SUFFIXES,protected=protected|retained_cells(descriptor),displacement_cap_um=45)

    def _search_candidate(self, design, design_root, preflight, descriptor):
        return evaluate_candidate(self, design, design_root, preflight, descriptor)

    def _search_candidate_impl(self, design, design_root, preflight, descriptor):
        cid=descriptor['candidate_id'];root=Path(design_root)/'candidates'/cid
        result_path=root/'search_result.json'
        if result_path.exists():return json.loads(result_path.read_text())
        root.mkdir(parents=True,exist_ok=True)
        write_json(root/'descriptor.json',descriptor)
        result=dict(schema='general_reassign_search_candidate_v1',design=design,
            candidate_id=cid,descriptor=descriptor,status='started',evaluator_metrics_visible=False,
            algorithm_version='V180_taiwei_V003',split_admission_policy='physical_connectivity_v1')
        env=self._environment(cid);runner=TargetRunner(env,self.flow,timeout_s=7200)
        before=preflight['data'];targets=descriptor['targets']
        protected=set(preflight['control_scope']['protected_incident_instances'])
        bundle=Path(preflight['bundle'])
        try:
            with self.resource_manager.reserve(design+':'+cid+':search'),phase(env,'candidate_apply_legalize_early',candidate=cid,kind='parent'):
                plan=plan_migration(before,targets,eligible_cells=set(preflight['descriptors']['eligible_cells']),
                    suffixes=SUFFIXES,clock_nets=set(preflight['clock_nets'])|set(preflight['protected_nets']),candidate_id=cid,
                    terminal_geometry=preflight.get('terminal_geometry'))
                write_json(root/'topology_plan.json',plan)
                topology_dir=root/'native/topology';topology_dir.mkdir(parents=True)
                changes=''.join('\t'.join(s.encode().hex() for s in (n,before['instances'][n]['master'],m))+'\n' for n,m in sorted(targets.items()))
                (topology_dir/'changes.tsv').write_text(changes)
                runner.run(self.common/'apply.tcl',topology_dir,label='candidate_master_mapping',environment={
                    'TARGET_DB':str(bundle/'B.odb'),'TARGET_SDC':str(bundle/'approved.sdc'),
                    'TARGET_CHANGES':str(topology_dir/'changes.tsv'),'TARGET_OUTPUT_DB':str(topology_dir/'topology.odb'),
                    'TARGET_PROTECTED':preflight['target_protected_file'],
                    'TARGET_INVENTORY':str(topology_dir/'inventory.log')})
                topology=read_inventory(topology_dir/'inventory.log')
                conn=connectivity(before,topology,targets)
                if not conn['passed'] or logical_signature(before)!=logical_signature(topology):
                    raise ValueError('native topology/PG transaction audit failed: '+repr(conn['errors'][:8]))
                with phase(env,'candidate_host_geometry',candidate=cid,kind='parent' if descriptor.get('defer_geometry_to_native_tier_dpl') else 'leaf'):
                    if descriptor.get('defer_geometry_to_native_tier_dpl'):
                        if not self.config['search']['ordinary_repair']['native_tier_dpl']['enabled']:
                            raise ValueError('native tier DPL is disabled in source policy')
                        placement=self._native_legalize(before,topology,descriptor,root/'native/tier_dpl',runner,env,protected)
                    elif descriptor.get('explicit_ordinary_plan'):
                        placement=explicit_legalize(before,topology,targets,descriptor['explicit_ordinary_plan'],
                            suffixes=SUFFIXES,displacement_cap_um=45,protected=protected)
                    else:
                        placement=host_legalize(before,topology,targets,suffixes=SUFFIXES,displacement_cap_um=45,
                            protected=protected,config=self.config['search']['ordinary_repair'])
                    placement['placements']=ordinary_ledger(before,topology,placement,targets,SUFFIXES)
                    planned=dict(topology,instances=placement['instances'])
                    physical=self._physical(before,planned,targets,protected=protected,ordinary=placement['placements'])
                    if not physical['passed']:raise ValueError('planned target physical audit failed: '+repr(physical['errors'][:8]))
                    hbt_summary=dict(hbts={},status='not_applicable',reason='Real TaiWei split buffers retained with native Liberty timing')
                    contract=make_contract(topology,planned,placement['placements'],{},targets=targets,descriptor=descriptor,
                        repair_steps=placement['repair_steps'],collateral_summary=placement['ordinary_repair'],hbt_summary=hbt_summary)
                    write_json(root/'geometry_contract.json',contract)
                geometry_dir=root/'native/geometry';geometry_dir.mkdir(parents=True)
                (geometry_dir/'poses.tsv').write_text(''.join('\t'.join([n.encode().hex(),str(p['xy'][0]),str(p['xy'][1]),p['orient']])+'\n' for n,p in sorted(placement['placements'].items())))
                runner.run(self.common/'geometry.tcl',geometry_dir,label='candidate_geometry_commit_readback',environment={
                    'TARGET_DB':str(topology_dir/'topology.odb'),'TARGET_SDC':str(bundle/'approved.sdc'),
                    'TARGET_POSES':str(geometry_dir/'poses.tsv'),
                    'TARGET_PROTECTED':preflight['target_protected_file'],
                    'TARGET_SPLIT_MANIFEST':str(self.baseline_run/'B_postcts/pin3d_split_manifest.list'),
                    'TARGET_BASELINE_SPLIT_AUDIT':self.features['split_state'],
                    'TARGET_SPLIT_AUDIT':str(geometry_dir/'split_audit.list'),
                    'TARGET_APPROVED_CHANGES':str(topology_dir/'changes.tsv'),
                    'TARGET_SPLIT_COMPARISON':str(geometry_dir/'split_comparison.tsv'),
                    'TARGET_INVENTORY':str(geometry_dir/'inventory.log'),'TARGET_OUTPUT_DB':str(geometry_dir/'geometry.odb'),
                    'TARGET_OUTPUT_DEF':str(geometry_dir/'4_cts.def'),'TARGET_OUTPUT_VERILOG':str(geometry_dir/'4_cts.v')})
                result['split_strategy_diagnostics']=dict(line.split('\t',1) for line in
                    (geometry_dir/'split_comparison.tsv').read_text().splitlines())
                observed=read_inventory(geometry_dir/'inventory.log')
                readback=audit_readback(contract,observed)
                conn=connectivity(before,observed,targets)
                physical=self._physical(before,observed,targets,protected=protected,ordinary=placement['placements'])
                if not conn['passed'] or not physical['passed']:raise ValueError('native physical/connectivity audit failed: '+repr((conn['errors']+physical['errors'])[:8]))
                early_root=root/'native/early';early_env=self._directories(early_root,env)
                results=Path(early_env['RESULTS_DIR'])
                for name in ('4_cts.def','4_cts.v'):shutil.copy2(geometry_dir/name,results/name)
                shutil.copy2(bundle/'approved.sdc',results/'4_cts.sdc')
                shutil.copy2(self.baseline_run/'B_postcts/pin3d_split_manifest.list',results/'pin3d_split_manifest.list')
                grt_inventory=early_root/'grt_inventory.log'
                early_env['TARGET_INVENTORY']=str(grt_inventory)
                grt_cache=evaluate_grt(self,runner,early_root,early_env)
                measurement=Path(early_env['REPORTS_DIR'])/'cell_reassignment/grt'
                normalize_measurement(measurement,before)
                metrics=read_metrics(measurement/'metrics.tsv');ep=endpoint_audit(measurement,preflight['target_endpoint_audit'])
                if not ep['complete'] or any(not isinstance(metrics.get(k),(float,int)) or not math.isfinite(metrics[k]) for k in ('setup_wns_ns','setup_tns_ns')):
                    raise ValueError('candidate fresh GRT endpoint response invalid: '+repr(ep['errors']))
                # All legal feedback readers use this source-native location.
                feedback=root/'native/placement_sta/placement';feedback.parent.mkdir(parents=True,exist_ok=True)
                shutil.copytree(measurement,feedback)
                grt_data=read_inventory(grt_inventory)
                libaudit=liberty_coverage(grt_data,sorted(bundle.glob('lib_*.lib')))
                if not libaudit['complete']:raise ValueError('candidate GRT target Liberty coverage incomplete')
                model_sha=digest([r['sha256'] for r in self.search['designs'][design]['liberty_files']])
                result.update(status='complete',failure_terminal=False,metrics=metrics,early_rc_stage='global_route',
                    timing_passed=True,physical_passed=True,physical_audit=physical,transaction_audit=conn,
                    ordinary_scope=placement['ordinary_scope'],ordinary_placements=placement['placements'],
                    ordinary_repair=placement['ordinary_repair'],ordinary_repair_steps=placement['repair_steps'],
                    hbt_repair=hbt_summary,geometry_contract=contract,geometry_contract_sha256=digest(contract),
                    geometry_readback_audit=readback,fresh_endpoint_audit=ep,liberty_audit=libaudit,
                    geometry_odb=artifact(geometry_dir/'geometry.odb',kind='search_candidate_odb',key='geometry.odb'),
                    geometry_inventory=artifact(geometry_dir/'inventory.log',kind='search_candidate_inventory',key='geometry.inventory.log'),
                    grt_odb=artifact(results/'5_1_grt.odb',kind='candidate_grt_continuation',key='5_1_grt.odb'),
                    grt_sdc=artifact(results/'5_1_grt.sdc',kind='original_grt_sdc',key='5_1_grt.sdc'),
                    grt_inventory=artifact(grt_inventory,kind='fresh_grt_inventory',key='grt_inventory.log'),
                    grt_work=str(early_root),
                    design_summary=design_summary(grt_data,before),
                    canonical_solution_fingerprint=canonical_solution(grt_data,self.search['designs'][design]['baseline_odb']['sha256'],model_sha),
                    lineage_fingerprint=digest(dict(parent=self.search['designs'][design]['baseline_odb']['sha256'],execution_config=self.config_hash,descriptor=descriptor['descriptor_digest'])),
                    grt_cache=grt_cache,
                    native_calls=dict(global_route=0 if grt_cache['cache_hit'] else 1,detailed_route=0,rcx=0,tier_dpl=2 if descriptor.get('defer_geometry_to_native_tier_dpl') else 0),
                    rollback=dict(strategy='discard isolated candidate DB; next attempt loads immutable B',B_sha256=sha256(bundle/'B.odb')))
        except Exception as exc:
            result.update(status='failed',failure_terminal=True,physical_passed=False,timing_passed=False,
                          failure_reason=type(exc).__name__+': '+str(exc))
            if hasattr(exc,'target'):
                from general_reassign.failure_reduction import failure_evidence
                result['failure_evidence']=failure_evidence(targets,exc.target)
        write_json(result_path,result)
        append_jsonl(Path(design_root)/'search/candidate_measurements.jsonl',result)
        return result

    def _freeze(self, design, design_root, preflight, records):
        with phase(self._environment(),'freeze'):
            portfolio=super()._freeze(design,design_root,preflight,records)
            by_id={r['candidate_id']:r for r in records}
            for frozen in portfolio['candidates']:
                source=by_id[frozen['candidate_id']]
                # The source bundle had a positional file order.  TaiWei's
                # approved SDC is bound by name, never by that old index.
                frozen['constraints_sha256']=preflight['preflight']['approved_sdc_sha256']
                for key in ('grt_odb','grt_sdc','grt_inventory','grt_work'):
                    frozen[key]=source[key]
                for key in ('grt_odb','grt_sdc','grt_inventory'):verify_artifact(frozen[key])
            portfolio['final_continuation']='saved candidate GRT; no repeated GRT or winner routing'
            write_json(Path(design_root)/'portfolio.json',portfolio)
            return portfolio

    def _final_candidate(self, design, design_root, preflight, frozen):
        # The retained portfolio controller releases search-only context and
        # passes only data/control_scope/preflight into final evaluation.
        # Rebind the target's immutable early input context without rerunning
        # feature extraction or exposing routed results to search.
        preflight=dict(preflight,
            bundle=Path(self.features['bundle']),
            target_endpoint_audit=endpoint_audit(Path(self.features['placement_dir'])))
        cid=frozen['candidate_id'];root=Path(design_root)/'candidates'/cid/'final'
        result_path=root/'final_result.json'
        if result_path.exists():return json.loads(result_path.read_text())
        root.mkdir(parents=True,exist_ok=True)
        env=self._directories(root,self._environment(cid))
        runner=TargetRunner(env,self.flow,timeout_s=7200)
        result=dict(candidate_id=cid,status='started',physical_passed=False,timing_passed=False)
        results=Path(env['RESULTS_DIR'])
        try:
            # Durable dispatch marker prevents a second DRT after interruption.
            marker=root/'drt_attempt.json'
            if marker.exists():raise ValueError('final already dispatched; no repeated DRT permitted')
            for record,name in ((frozen['grt_odb'],'5_1_grt.odb'),(frozen['grt_sdc'],'5_1_grt.sdc')):
                shutil.copy2(verify_artifact(record),results/name)
            shutil.copy2(self.baseline_run/'B_postcts/pin3d_split_manifest.list',results/'pin3d_split_manifest.list')
            write_json(marker,dict(candidate_id=cid,checkpoint=frozen['grt_odb'],allowed_detailed_route_calls=1,step_dr_calls=0))
            with self.resource_manager.reserve(design+':'+cid+':final'),phase(env,'candidate_final',candidate=cid,kind='parent'):
                runner.run(self.flow/'scripts_openroad/detail_route.tcl',root/'drt',label='candidate_single_drt',environment=env)
                runner.run(self.flow/'scripts_openroad/final_report.tcl',root/'final_report',label='candidate_original_rcx_sta_report',environment=env)
                runner.run_command([env['PYTHON_EXE'],env['EXTRACT_EVAL_METRICS_PY'],
                    '--openroad-log-dir',env['LOG_DIR'],'--openroad-report-dir',env['REPORTS_DIR'],
                    '--openroad-result-dir',env['RESULTS_DIR'],'--openroad-output',str(Path(env['REPORTS_DIR'])/'openroad_eval.json')],
                    root/'python_metrics',label='candidate_final_python_metrics',environment=env)
                verify_dir=root/'verification'
                runner.run(self.common/'final_verify.tcl',verify_dir,label='candidate_same_routed_readonly_sta_audit',environment={
                    **env,'TARGET_DB':str(results/'6_final.odb'),'TARGET_SDC':str(results/'6_final.sdc'),
                    'TARGET_SPEF':str(results/'6_final.spef'),'TARGET_INVENTORY':str(verify_dir/'inventory.log'),
                    'OUTPUT_DIR':str(verify_dir/'measurement'),
                    'SPEF_MAX_PARTIAL_NETS':str(self.config['evaluation']['spef_max_partial_nets']),
                    'SPEF_MAX_MISSING_LOADS':str(self.config['evaluation']['spef_max_missing_loads'])})
                routed=read_inventory(verify_dir/'inventory.log');grt_data=read_inventory(verify_artifact(frozen['grt_inventory']))
                normalize_measurement(verify_dir/'measurement',routed)
                state=compare_routed_state(grt_data,routed)
                pg=connectivity(grt_data,routed,{})
                coverage=route_coverage(routed)
                libaudit=liberty_coverage(routed,sorted(Path(preflight['bundle']).glob('lib_*.lib')))
                primary=read_metrics(Path(env['REPORTS_DIR'])/'cell_reassignment/final/metrics.tsv')
                metrics=read_metrics(verify_dir/'measurement/metrics.tsv')
                repeat=repeat_timing_difference(primary,metrics,float(self.config['objective']['repeat_sta_tolerance_ns']))
                ep=endpoint_audit(verify_dir/'measurement',preflight['target_endpoint_audit'])
                rc=spef_annotation_audit(verify_dir/'measurement',verify_dir/'process.log')
                physical_passed=state['passed'] and pg['passed'] and coverage['complete'] and libaudit['complete']
                timing_passed=ep['complete'] and rc['passed'] and repeat['passed']
                result.update(status='complete',physical_passed=physical_passed,timing_passed=timing_passed,
                    metrics=metrics,routed_state_audit=state,pg_audit=pg,route_coverage=coverage,liberty_audit=libaudit,
                    design_summary=design_summary(routed,preflight['data']),tier_capacity=physical_audit(grt_data,routed,
                        suffixes=SUFFIXES,targets={},displacement_cap_um=0.0,capacity_fraction=dict(bottom=0.8,upper=0.8),
                        hbt_budget_um=0.0,hbt_records={},ordinary_records={},protected_instances=set(),protected_hbts=set())['capacity'],
                    endpoint_audit=ep,rc_annotation_audit=rc,repeat_timing_audit=repeat,
                    routed_artifacts={p.name:artifact(p,kind='evaluated_final_handoff',key=p.name) for p in results.glob('6_final.*')},
                    final_work=str(root),native_calls=dict(global_route=0,detailed_route=1,step_dr=0,rcx=1))
                drcs=sorted(Path(env['REPORTS_DIR']).glob('*drc*'))+sorted(results.glob('*drc*'))
                result['drc']=parse_drc_count(drcs[-1]) if drcs else dict(available=False,total=None)
        except Exception as exc:
            result.update(status='failed',failure_reason=type(exc).__name__+': '+str(exc))
        calls=route_calls(env,env['CELL_REASSIGN_CANDIDATE_ID'])
        result['actual_route_calls']=calls
        budget_errors=route_errors(calls,completed=result['status']=='complete')
        if budget_errors:
            result.update(status='failed',physical_passed=False,timing_passed=False,
                failure_reason='; '.join(budget_errors))
        write_json(result_path,result)
        return result

    def _baseline_metrics(self, design):
        # Retained Study calls this only after its global portfolio is frozen.
        path=self.baseline_run/'B_final/validation.json'
        validation=json.loads(path.read_text())
        if not validation['passed']:
            raise ValueError('original target baseline is not valid; fallback forbidden: '+repr(validation.get('errors')))
        return json.loads((self.baseline_run/'B_final/metrics.json').read_text())
