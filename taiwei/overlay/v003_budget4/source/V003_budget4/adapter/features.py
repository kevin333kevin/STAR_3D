"""Fresh target feature boundary, independent of evaluator-only final metrics."""
import argparse
import json
from pathlib import Path
import shlex
import shutil

from general_reassign.common import artifact, digest, sha256, verify_artifact, write_json
from general_reassign.runner import read_metrics
from general_reassign.electrical.geometry_inputs import read_geometry
from .audit import endpoint_audit, liberty_coverage
from .model import compatibility, SUFFIXES
from .native import TargetRunner, read_inventory
from .timing import phase
from .names import normalize_measurement


def load_environment(run):
    return json.loads((Path(run)/'target_env.json').read_text())['environment']


def input_identity(run, environment):
    capture=json.loads((run/'target_env.json').read_text())
    for path,record in capture['files'].items():
        if sha256(Path(path))!=record['sha256']:
            raise ValueError('captured tool/library/technology/constraint identity changed: '+path)
    for path,record in capture.get('flow_source_files',{}).items():
        if sha256(Path(path))!=record['sha256']:
            raise ValueError('captured flow source identity changed: '+path)
    checkpoint=run/'B_postcts'
    original=json.loads((checkpoint/'identity.json').read_text())
    for name,expected in original['files'].items():
        if sha256(checkpoint/name)!=expected:raise ValueError('immutable postCTS changed: '+name)
    grt=run/'B_grt'
    grt_source=grt if (grt/'5_1_grt.odb').exists() else Path(environment['RESULTS_DIR'])
    code_root=Path(__file__).resolve().parents[1]
    code_files=sorted((code_root/'common').glob('*.tcl'))+sorted((code_root/'adapter').glob('*.py'))
    return dict(schema='taiwei_v180_cache_identity_v3',baseline=original,
        postcts_files={p.name:sha256(p) for p in sorted(checkpoint.iterdir()) if p.is_file()},
        grt_files={name:sha256(grt_source/name) for name in ('5_1_grt.odb','5_1_grt.sdc')},
        captured_files=capture['files'],
        flow_source_files={str(p):sha256(p) for p in sorted((Path(environment['FLOW_HOME'])/'scripts_openroad').glob('*.tcl'))},
        environment={k:v for k,v in environment.items() if not k.startswith('CELL_REASSIGN_')},
        route_profile=dict(name='v180_B',end_iter=1,seed=0,k=0,continuation=False,pin_access=True),
        adapter_source={str(p.relative_to(code_root)):sha256(p) for p in code_files},
        tree_helper_sha256=sha256(code_root/'ported/src/general_reassign/electrical/tree_server'))


def prepare(run, out, environment=None):
    run,out=Path(run).resolve(),Path(out).resolve()
    env=dict(environment or load_environment(run))
    flow=Path(env['FLOW_HOME'])
    common=Path(__file__).resolve().parents[1]/'common'
    out.mkdir(parents=True,exist_ok=True)
    if not (run/'B_grt').exists():
        from .baseline import freeze_grt
        with phase(env,'baseline_saved_grt_checkpoint_copy'):freeze_grt(run,env)
    cache_identity=input_identity(run,env)
    if (out/'features.json').exists():
        identity=json.loads((out/'features.json').read_text())
        if identity.get('cache_identity')!=cache_identity:raise ValueError('feature cache baseline/tool/model identity mismatch; use a new output directory')
        for record in identity['artifacts'].values():
            verify_artifact(record)
        for record in identity['bundle_manifest']['files']:verify_artifact(record)
        return identity
    runner=TargetRunner(env,flow)
    post=out/'postcts'
    early=out/'grt'
    with phase(env,'feature_extraction',kind='parent'):
        runner.run(common/'postcts_export.tcl',post,label='postcts_feature_export',environment={
            'TARGET_POSTCTS_DEF':str(run/'B_postcts/4_cts.def'),
            'TARGET_POSTCTS_SDC':str(run/'B_postcts/4_cts.sdc'),
            'TARGET_POSTCTS_DB':str(post/'B.odb'),
            'TARGET_INVENTORY':str(post/'inventory.log'),
            'TARGET_SPLIT_MANIFEST':str(run/'B_postcts/pin3d_split_manifest.list'),
            'TARGET_SPLIT_AUDIT':str(post/'split_state.list'),
            'TARGET_PIN_GEOMETRY':str(post/'pin_geometry.tsv'),
            'OUTPUT_DIR':str(post/'placement')})
        results=run/'B_grt' if (run/'B_grt/5_1_grt.odb').exists() else Path(env['RESULTS_DIR'])
        runner.run(common/'grt_measure.tcl',early,label='baseline_saved_grt_readonly',environment={
            'TARGET_DB':str(results/'5_1_grt.odb'),'TARGET_SDC':str(results/'5_1_grt.sdc'),
            'OUTPUT_DIR':str(early/'measurement')})
        data=read_inventory(post/'inventory.log')
        normalize_measurement(post/'placement',data)
        normalize_measurement(early/'measurement',data)
        signal_wires=[n for n,w in data['wire_status'].items() if w and data['nets'][n]['sigtype']=='SIGNAL']
        if signal_wires: raise ValueError('postCTS boundary already has detailed signal wires')
        libs=[Path(p) for p in shlex.split(env['LIB_FILES'])]
        compat=compatibility(data,libs)
        if not compat['pairs']: raise ValueError('no verified homogeneous combinational master pairs')
        libaudit=liberty_coverage(data,libs)
        if not libaudit['complete']: raise ValueError('target Liberty coverage failed: '+repr(libaudit['errors'][:8]))
        for directory in (post/'placement',early/'measurement'):
            ep=endpoint_audit(directory)
            write_json(directory/'endpoint_audit.json',ep)
            if not ep['complete']: raise ValueError('incomplete native endpoint export: '+str(directory))
        bundle=out/'bundle';bundle.mkdir()
        sources={'B.odb':post/'B.odb','approved.sdc':run/'B_postcts/4_cts.sdc',
                 'setRC.tcl':Path(env['SET_RC_TCL']),'fastroute.tcl':Path(env['FASTROUTE_TCL']),
                 'make_tracks.tcl':Path(env['MAKE_TRACKS'])}
        sources.update({'lib_%d.lib'%i:path for i,path in enumerate(libs)})
        files=[]
        for name,path in sources.items():
            target=bundle/name;shutil.copy2(path,target);target.chmod(0o444)
            files.append(artifact(target,kind='target_search_input',key=name))
        manifest=dict(schema='taiwei_v180_search_boundary_v1',files=files,
            baseline_identity=json.loads((run/'B_postcts/identity.json').read_text()),
            tool_identity=json.loads((run/'target_env.json').read_text())['files'],
            evaluator_metrics_visible=False,interconnect_model='taiwei_signal_nets')
        write_json(bundle/'manifest.json',manifest)
        write_json(out/'master_compatibility.json',compat)
        entry=dict(tier_master_suffixes=SUFFIXES,baseline_odb=artifact(bundle/'B.odb',kind='current_target_core_odb',key='B.odb'),
            sdc=artifact(bundle/'approved.sdc',kind='original_target_sdc',key='approved.sdc'),
            liberty_files=[artifact(bundle/name,kind='target_liberty',key=name) for name in sources if name.startswith('lib_')],
            constraints=dict(tier_capacity=dict(bottom=0.8,upper=0.8),ordinary_max_displacement_um=45.0,hbt=dict(local_repair_budget_um=0.0)))
        identity=dict(schema='taiwei_v180_features_v1',run=str(run),out=str(out),entry=entry,
            cache_identity=cache_identity,cache_key=digest(cache_identity),
            bundle=str(bundle),bundle_manifest=manifest,postcts_dir=str(post/'placement'),
            placement_dir=str(early/'measurement'),inventory=str(post/'inventory.log'),
            electrical_geometry=str(post/'pin_geometry.tsv'),compatibility=str(out/'master_compatibility.json'),
            split_state=str(post/'split_state.list'),
            native_pre_route_metrics=read_metrics(post/'placement/metrics.tsv'),
            early_reference=read_metrics(early/'measurement/metrics.tsv'),
            artifacts={name:artifact(path,kind='target_feature',key=name) for name,path in {
                'inventory':post/'inventory.log','pin_geometry':post/'pin_geometry.tsv',
                'split_state':post/'split_state.list',
                'endpoints':early/'measurement/endpoints.tsv','paths':early/'measurement/setup_paths.rpt',
                'metrics':early/'measurement/metrics.tsv','compatibility':out/'master_compatibility.json'}.items()})
        write_json(out/'features.json',identity)
        return identity


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--run',type=Path,required=True);ap.add_argument('--out',type=Path,required=True)
    args=ap.parse_args();identity=prepare(args.run,args.out)
    print(json.dumps(dict(status='complete',features=str(args.out/'features.json'),
        verified_master_pairs=len(json.loads(Path(identity['compatibility']).read_text())['pairs']))))


if __name__=='__main__':main()
