"""One original GRT, one B-profile DRT, and the original final evaluator."""
import json
from pathlib import Path
import shutil

from general_reassign.common import artifact, sha256, write_json
from general_reassign.runner import read_metrics
from general_reassign.audit import spef_annotation_audit, route_coverage
from .audit import endpoint_audit, liberty_coverage, design_summary
from .features import load_environment
from .native import TargetRunner, read_inventory
from .timing import phase
from .names import normalize_measurement
from .route_audit import route_calls, errors as route_errors


def freeze_postcts(run, env):
    run=Path(run);checkpoint=run/'B_postcts';checkpoint.mkdir()
    results=Path(env['RESULTS_DIR']);files={}
    for suffix in ('def','v','sdc','odb'):
        name='4_cts.'+suffix;path=checkpoint/name;shutil.copy2(results/name,path);path.chmod(0o444);files[name]=sha256(path)
    for source in results.glob('pin3d_split*'):
        if source.is_file():shutil.copy2(source,checkpoint/source.name)
    write_json(checkpoint/'identity.json',dict(files=files,threads=int(env['NUM_CORES']),
        platform=env['PLATFORM'],design=env.get('CELL_REASSIGN_DESIGN',env.get('DESIGN_NICKNAME',env['DESIGN_NAME'])),
        stage='after_complete_cts_post_handoff_before_first_signal_grt'))


def freeze_grt(run, env):
    grt=Path(run)/'B_grt'
    if grt.exists():return
    grt.mkdir()
    for name in ('5_1_grt.odb','5_1_grt.sdc'):
        shutil.copy2(Path(env['RESULTS_DIR'])/name,grt/name);(grt/name).chmod(0o444)
    measurement=Path(env['REPORTS_DIR'])/'cell_reassignment/grt'
    shutil.copytree(measurement,grt/'measurement')
    write_json(grt/'identity.json',dict(stage='saved_original_grt_checkpoint_no_reroute',
        files={p.name:sha256(p) for p in grt.iterdir() if p.is_file()}))


def evaluate(run, env):
    run=Path(run);flow=Path(env['FLOW_HOME']);runner=TargetRunner(env,flow,timeout_s=7200)
    dispatch=run/'baseline_routing_dispatch.json'
    if dispatch.exists():raise ValueError('baseline was already dispatched; repeating DRT is forbidden')
    write_json(dispatch,dict(allowed_grt_calls=1,allowed_detailed_route_calls=1,allowed_step_dr_calls=0,route_profile='v180_B'))
    runner.run(flow/'scripts_openroad/global_route.tcl',run/'baseline_native/grt',label='baseline_original_grt',environment=env)
    freeze_grt(run,env)
    runner.run(flow/'scripts_openroad/detail_route.tcl',run/'baseline_native/drt',label='baseline_single_drt',environment=env)
    runner.run(flow/'scripts_openroad/final_report.tcl',run/'baseline_native/final',label='baseline_original_rcx_sta_report',environment=env)
    runner.run_command([env['PYTHON_EXE'],env['EXTRACT_EVAL_METRICS_PY'],
        '--openroad-log-dir',env['LOG_DIR'],'--openroad-report-dir',env['REPORTS_DIR'],
        '--openroad-result-dir',env['RESULTS_DIR'],'--openroad-output',str(Path(env['REPORTS_DIR'])/'openroad_eval.json')],
        run/'baseline_native/python_metrics',label='baseline_final_python_metrics',environment=env)
    return verify_final(run,env)


def verify_final(run, env=None, *, directory='baseline_final_verification'):
    run=Path(run);env=dict(env or load_environment(run));flow=Path(env['FLOW_HOME'])
    runner=TargetRunner(env,flow,timeout_s=7200);root=run/directory
    freeze_grt(run,env)
    errors=[]
    try:
        runner.run(Path(__file__).resolve().parents[1]/'common/final_verify.tcl',root,label='baseline_same_routed_readonly_audit',environment={
            **env,'TARGET_DB':str(Path(env['RESULTS_DIR'])/'6_final.odb'),
            'TARGET_SDC':str(Path(env['RESULTS_DIR'])/'6_final.sdc'),
            'TARGET_SPEF':str(Path(env['RESULTS_DIR'])/'6_final.spef'),
            'TARGET_INVENTORY':str(root/'inventory.log'),'OUTPUT_DIR':str(root/'measurement'),
            'SPEF_MAX_PARTIAL_NETS':'1','SPEF_MAX_MISSING_LOADS':'8'})
    except Exception as exc:errors.append(str(exc))
    data=read_inventory(root/'inventory.log')
    normalize_measurement(root/'measurement',data)
    ep=endpoint_audit(root/'measurement')
    rc=spef_annotation_audit(root/'measurement',root/'process.log')
    coverage=route_coverage(data)
    libs=list(Path(env['LIB_FILES'].split()[0]).parent.glob('*.lib'))
    # Preserve the actual loaded libraries, including each tier.
    import shlex
    libs=[Path(p) for p in shlex.split(env['LIB_FILES'])]
    liberty=liberty_coverage(data,libs)
    from general_reassign.control import control_master_pins
    roles=control_master_pins(data,libs)
    lost=[]
    for name,inst in data['instances'].items():
        for pin,kinds in roles.get(inst['master'],{}).items():
            if any(k.startswith('clocked_on') for k in kinds) and not data['all_iterms'][name][pin]['net']:
                lost.append(name+'/'+pin)
    if lost:errors.append('original CTS lost sequential clock connections: '+repr(lost))
    if not ep['complete']:errors.append('incomplete native endpoint response')
    if not rc['passed']:errors.extend(rc['errors'])
    if not coverage['complete']:errors.append('missing detailed signal routes')
    if not liberty['complete']:errors.extend(liberty['errors'])
    metrics=read_metrics(root/'measurement/metrics.tsv')
    calls=route_calls(env,env.get('CELL_REASSIGN_CANDIDATE_ID',''))
    errors.extend(route_errors(calls,completed=True))
    final=run/'B_final';final.mkdir(exist_ok=True)
    for source in Path(env['RESULTS_DIR']).glob('6_final.*'):
        path=final/source.name
        if path.exists():raise ValueError('B_final artifact already exists: '+str(path))
        shutil.copy2(source,path);path.chmod(0o444)
    write_json(final/'metrics.json',metrics)
    validation=dict(passed=not errors,errors=errors,clock_disconnected_pins=lost,endpoint_audit=ep,
        rc_annotation_audit=rc,route_coverage=coverage,liberty_audit=liberty,
        design_summary=design_summary(data),
        artifacts={p.name:artifact(p,kind='evaluated_baseline_final',key=p.name) for p in final.glob('6_final.*')},
        detailed_route_call_count=calls['detailed_route'],step_dr_call_count=calls['step_dr'],
        route_calls=calls,route_call_authority='actual native command entry trace')
    write_json(final/'validation.json',validation)
    return validation
