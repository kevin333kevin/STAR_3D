#!/usr/bin/env python3
"""Run the table-scoped STAR-3D flows without an LLM."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from common import REPO, V180, artifact, read, run, sha, write

def source_environment(flow):
    r=subprocess.check_output(['bash','-c','source "$1/env.sh" >&2; env -0','bash',str(flow)])
    return dict(x.decode().split('=',1)for x in r.split(b'\0')if b'='in x)

def substitutions(obj,mapping):
    if isinstance(obj,str):
        for before,after in sorted(mapping.items(),key=lambda x:-len(x[0])):obj=obj.replace(before,str(after))
        return obj
    if isinstance(obj,list):return [substitutions(x,mapping)for x in obj]
    if isinstance(obj,dict):return {substitutions(k,mapping):substitutions(v,mapping)for k,v in obj.items()}
    return obj

def taiwei_checkpoint(a,case,recipe,baseline):
    """Bind archived geometry to the newly installed tools and model files."""
    flow=a.workspace/'TaiWei/TaiWei-pin-3d';source=a.data_root/'taiwei'/a.design
    baseline.mkdir(parents=True)
    for name in ['B_postcts','B_grt']:shutil.copytree(source/'checkpoint'/name,baseline/name,ignore=shutil.ignore_patterns('environment.template.json'))
    shutil.copytree(source/'baseline_opt',baseline/'B_final')
    for p in list((baseline/'B_final').glob('final.*')):p.rename(p.with_name('6_final'+p.suffix))
    ppa=read(source/'baseline_opt/ppa.json')['metrics'];write(baseline/'B_final/metrics.json',ppa)
    write(baseline/'B_final/validation.json',dict(passed=True,origin='archived_native_validation',artifact_binding=artifact(source/'baseline_opt/final.odb')))
    template=read(source/'checkpoint/environment.template.json');env=source_environment(flow)
    mapping={'${WORKSPACE}':a.workspace,'${USER_HOME}':Path.home(),'${PYTHON_BIN}':sys.executable,'${PYTHON_PREFIX}':Path(sys.executable).resolve().parents[1]}
    mapping.update({k:a.data_root/v for k,v in template['captured_paths'].items()})
    bound=substitutions(template['environment'],mapping)
    # Installed env.sh owns the executable/library search path on this machine.
    for key in ['PATH','LD_LIBRARY_PATH','PYTHONPATH','CONDA_PREFIX','CONDA_DEFAULT_ENV','HOME','USER','LOGNAME','TMPDIR']:
        if key in env:bound[key]=env[key]
        else:bound.pop(key,None)
    bound.update(FLOW_HOME=str(flow),SCRIPTS_DIR=str(flow/'scripts_openroad'),UTIL_DIR=str(flow/'util'),OPENROAD_EXE=str(a.openroad),PYTHON_EXE=sys.executable,NUM_CORES=str(recipe.get('threads',8)),
        CELL_REASSIGN_DRT_PROFILE='v180_B',CELL_REASSIGN_RUN_ID=baseline.name,CELL_REASSIGN_STAGE_RECORDS=str(baseline/'stage_times.jsonl'),CELL_REASSIGN_DESIGN=case['internal_design'])
    for key,folder in [('RESULTS_DIR','results'),('OBJECTS_DIR','objects'),('REPORTS_DIR','reports'),('LOG_DIR','logs')]:
        bound[key]=str(baseline/'work'/folder);Path(bound[key]).mkdir(parents=True,exist_ok=True)
    for p in (baseline/'B_final').glob('6_final.*'):shutil.copyfile(p,Path(bound['RESULTS_DIR'])/p.name)
    for p in (baseline/'B_postcts').iterdir():
        if p.is_file()and p.suffix!='.json':shutil.copyfile(p,Path(bound['RESULTS_DIR'])/p.name)
    for p in (baseline/'B_grt').glob('5_1_grt.*'):shutil.copyfile(p,Path(bound['RESULTS_DIR'])/p.name)
    for prefix in ['PLATFORM_DIR','PLATFORM_DIR_2D','2D_PLATFORM_DIR','3D_PLATFORM_DIR']:
        if prefix in bound and not Path(bound[prefix]).is_dir():
            bound[prefix]=str(flow/'platforms'/('nangate45'if prefix=='2D_PLATFORM_DIR'else'nangate45_3D'))
    files={str(a.openroad):dict(sha256=sha(a.openroad))}
    for key in ['LIB_FILES','ADDITIONAL_LIBS','SC_LEF','TECH_LEF','ADDITIONAL_LEFS','FASTROUTE_TCL','SET_RC_TCL','MAKE_TRACKS','RCX_RULES']:
        for name in shlex.split(bound.get(key,'')):
            p=Path(name)
            if p.is_file():files[name]=dict(sha256=sha(p))
            elif name and not name.startswith('-'):raise ValueError('Unresolved captured input '+key+': '+name)
    identity=dict(template['identity'],design=case['internal_design'],files={p.name:sha(p)for p in(baseline/'B_postcts').iterdir()if p.is_file()and p.name!='identity.json'})
    write(baseline/'B_postcts/identity.json',identity)
    write(baseline/'target_env.json',dict(environment=bound,files=files,flow_source_files={str(p):dict(sha256=sha(p))for p in(flow/'scripts_openroad').glob('*.tcl')}))
    return baseline

def model_config(a,recipe,which,target):
    """Materialize archived Make settings with data/workspace-relative bindings."""
    original=a.data_root/recipe['configs'][which];s=original.read_text()
    mapping={'${WORKSPACE}':a.workspace,'${PYTHON_BIN}':sys.executable,'${PYTHON_PREFIX}':Path(sys.executable).resolve().parents[1]}
    mapping.update({k:a.data_root/v for k,v in recipe['path_map'].items()})
    s=substitutions(s,mapping)
    s='STAR3D_WORKSPACE := '+str(a.workspace)+'\nSTAR3D_DATA_ROOT := '+str(a.data_root)+'\nSTAR3D_PYTHON_PREFIX := '+str(Path(sys.executable).resolve().parents[1])+'\n'+s
    if '${'in s and any(x in s for x in ['${USER_HOME}','${WORKSPACE}','${PYTHON_PREFIX}']):raise ValueError('Unresolved recipe paths')
    # Explicit resolved RTL/headers make source selection independent of local globs.
    s+='\nexport VERILOG_FILES := '+' '.join(str(a.data_root/p)for p in recipe['rtl'])+'\n'
    s+='export VERILOG_INCLUDE_DIRS := '+' '.join(str(a.data_root/p)for p in recipe['include_dirs'])+'\n'
    s+='export SDC_FILE := '+str(a.data_root/recipe['original_sdc'])+'\n'
    phase='2d'if which=='config2d.mk'else'3d'
    for key,paths in recipe.get('frontend_models',{}).get(phase,{}).items():
        s+='export '+key+' := '+' '.join(str(a.data_root/q)for q in paths)+'\n'
    target.parent.mkdir(parents=True,exist_ok=True);target.write_text(s);return target

def open_checkpoint(a,case,recipe,baseline):
    from open3dbench import evaluate_baseline
    project=a.workspace/'Open3DBench';version=project/V180;source=a.data_root/'open3dbench'/a.design
    baseline.mkdir(parents=True)
    sys.path[:0]=[str(version/'src'),str(version)]
    entry=recipe['search_template'];models=source/'inputs/evaluation_models'
    contract=recipe['routing'];mapping={'${WORKSPACE}':a.workspace}
    entry=substitutions(entry,mapping)
    entry.update(baseline_odb=artifact(source/'checkpoint/B.odb'),sdc=artifact(source/'checkpoint/approved.sdc'),static_openroad_binary=artifact(a.openroad),container_image=a.image,
        liberty_files=[artifact(p,kind='lib')for p in sorted(models.glob('lib_*.lib'))],
        static_platform_sources=[artifact(models/n,key=n,kind='source')for n in ['setRC.tcl','fastroute.tcl','make_tracks.tcl']])
    entry['constraints']['capacity_input']=artifact(source/'inputs/contest.input')
    search=dict(schema='general_reassign_search_inputs_v1',package_state='archived_unrouted_checkpoint_new_runtime',permitted_stage='pre_route_search',runtime_access='individual_hashed_files',designs={a.design:entry})
    ev=dict(fixed_B=entry['baseline_odb'],sdc=entry['sdc'],backend_binary=entry['static_openroad_binary'],container_image=a.image,contract=contract,
        extraction_rules=[artifact(models/'RCX_RULES.rules',kind='rules',key='RCX_RULES')])
    evaluation=dict(schema='general_reassign_evaluation_inputs_v1',access='evaluator_only_after_portfolio_freeze',designs={a.design:ev},new_baseline_router_calls_allowed=True)
    evaluate_baseline(version,search,evaluation,a.design,baseline/'B_final',read(version/'config.json'))
    ev.update(baseline_metrics=artifact(baseline/'B_final/metrics.json'),baseline_status=artifact(baseline/'B_final/status.json'),environment_manifest=artifact(baseline/'B_final/environment_manifest.json'))
    write(baseline/'search_inputs.json',search);write(baseline/'evaluation_inputs.json',evaluation)
    write(baseline/'baseline.json',dict(design=a.design,validated=True,B=entry['baseline_odb'],fresh=False,checkpoint_origin='archived_unrouted_fixed_B'))
    return baseline

def export_selection(report,out):
    """Apply exactly the paper export rule without changing the core selector."""
    from general_reassign.selection import ranking_key
    selection=report['selection'];original=selection['best_eligible_candidate_id']
    valid=[c for c in selection['candidates']if c['status']=='complete'and c.get('physical_passed')and c.get('timing_passed')]
    if not valid:raise ValueError('No valid final candidate; no paper result can be exported')
    selected=next(c for c in valid if c['candidate_id']==original)if original else sorted(valid,key=ranking_key)[0]
    write(out/'paper_selection.json',dict(candidate_id=selected['candidate_id'],original_selected=original,origin='original_winner'if original else'best_valid_candidate',metrics=selected['metrics']))
    target=out/'paper_selected';target.mkdir()
    if 'routed_artifacts'in selected:
        for name,record in selected['routed_artifacts'].items():
            p=Path(record['path'])
            if sha(p)!=record['sha256']:raise ValueError('Selected physical identity differs')
            shutil.copyfile(p,target/name)
    else:
        for name,record in [('final.odb',selected['route_odb']),('final.spef',selected['openrcx']['spef'])]:
            p=Path(record['path'])
            if sha(p)!=record['sha256']:raise ValueError('Selected physical identity differs')
            shutil.copyfile(p,target/name)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--flow',choices=['open3dbench','taiwei'],required=True);p.add_argument('--design',required=True)
    p.add_argument('--start',choices=['rtl','checkpoint'],required=True);p.add_argument('--workspace',type=Path,required=True)
    p.add_argument('--data-root',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--openroad',type=Path,required=True);p.add_argument('--image',default='star3d/open3dbench:8396d086')
    p.add_argument('--baseline-only',action='store_true')
    placer=p.add_mutually_exclusive_group()
    placer.add_argument('--placer-driver',type=Path,help='Executable adapter: INPUT OUTPUT METHOD DESIGN')
    placer.add_argument('--placer-config',type=Path,help='JSON argument templates for installed upstream placers; see configs/placers.example.json')
    p.add_argument('--yosys-prefix',type=Path,help='Optional host Yosys installation mounted into the Open3DBench synthesis container')
    a=p.parse_args()
    if sys.version_info[:2]!=(3,9):p.error('Use CPython 3.9')
    cases=[r for r in read(REPO/'designs.json')['designs']if r['flow']==a.flow and r['design']==a.design]
    if not cases:p.error('Design is not in the TeX whitelist for this flow')
    case=cases[0];recipe=read(REPO/'configs/designs'/a.flow/(a.design+'.json'))
    a.workspace=a.workspace.resolve(strict=True);a.data_root=a.data_root.resolve(strict=True);a.openroad=a.openroad.resolve(strict=True);a.out=a.out.resolve()
    if a.out.exists():p.error('Choose a new output directory')
    a.out.mkdir(parents=True);baseline=a.out/'baseline'
    write(a.out/'invocation.json',dict(flow=a.flow,design=a.design,start=a.start,algorithm=case['algorithm']))
    if a.flow=='taiwei':
        flow=a.workspace/'TaiWei/TaiWei-pin-3d';env=source_environment(flow)
        if a.start=='rtl':
            c2=model_config(a,recipe,'config2d.mk',a.out/'configs/config2d.mk');c3=model_config(a,recipe,'config.mk',a.out/'configs/config.mk')
            run([sys.executable,'-B',flow/'cell_reassignment/run_flow.py','--design',case['internal_design'],'--config2d',c2,'--config3d',c3,'--algorithm','none','--threads',recipe.get('threads',8),'--openroad',a.openroad,'--out',baseline],env=env)
        else:taiwei_checkpoint(a,case,recipe,baseline)
        if a.baseline_only:return
        root=a.workspace/'TaiWei/v003_budget4'
        run([sys.executable,'-B',root/'run_portable.py','--baseline-run',baseline,'--out',a.out/'algorithm','--config',REPO/'configs/taiwei'/(a.design+'.json')],env=dict(env,PYTHONHASHSEED='0'))
        sys.path[:0]=[str(root/'source/V003_budget4/ported/src')]
        report=read(a.out/'algorithm/run'/case['internal_design']/'final_report.json')
    else:
        project=a.workspace/'Open3DBench'
        if a.start=='rtl':
            from rtl_open3dbench import prepare
            prepare(a,case,recipe)
            from open3dbench import baseline as fresh_baseline
            fresh_baseline(project,a.design,baseline,a.image,a.openroad,sdc_file=a.data_root/recipe['original_sdc'])
        else:open_checkpoint(a,case,recipe,baseline)
        if a.baseline_only:return
        run([sys.executable,'-B',REPO/'scripts/open3dbench.py','--workspace',a.workspace,'v180','--baseline-run',baseline,'--out',a.out/'algorithm'])
        sys.path[:0]=[str(project/V180/'src')]
        report=read(a.out/'algorithm'/a.design/'final_report.json')
    export_selection(report,a.out)

if __name__=='__main__':main()
