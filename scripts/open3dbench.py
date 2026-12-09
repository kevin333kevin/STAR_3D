#!/usr/bin/env python3
"""Rebuild Open3DBench baselines; run the retained V180  implementation."""
import argparse
import importlib.util
import gzip
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from common import REPO, V180, read, write, sha, artifact, run

DESIGNS = {
    'aes': ('aes_cipher_top', 'cadb1051'), 'dynamic_node': ('dynamic_node_top_wrap','cadb1051'),
    'ibex': ('ibex_core','cadb1021'), 'jpeg': ('jpeg_encoder','cadb1021'),
    'swerv': ('swerv','cadb1021'), 'swerv_wrapper': ('swerv_wrapper','cadb1049'),
    'bp_fe': ('bp_fe_top','cadb0013'), 'bp_multi': ('bp_multi_top','cadb0013'),
    'ariane133': ('ariane133','cadb0013'), 'ariane136': ('ariane136','cadb0013'),
    'bp': ('black_parrot','cadb0013'), 'bp_be': ('bp_be_top','cadb0013'),
}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    sys.modules[name] = value
    spec.loader.exec_module(value)
    return value


def copy_flow(source, target, design):
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('results','logs','reports','objects','__pycache__'))
    for name in ['results','logs','reports','objects']:
        (target/name/'nangate45_3D'/design/'lol').mkdir(parents=True, exist_ok=True)
    # Disable image exports for headless execution.
    changed = []
    for name in ['read_def.tcl','lg_bottom.tcl','lg_upper.tcl']:
        p = target/'scripts_3D'/name
        text = p.read_text()
        lines = text.splitlines(True)
        image_lines = [l for l in lines if re.match(r'^\s*save_image\s', l)]
        if image_lines:
            p.write_text(''.join(l for l in lines if l not in image_lines))
            changed.append(dict(file=name, removed_commands=image_lines))
    write(target/'headless-image-exports.json', changed)
    return target


def evaluate_baseline(version, search, evaluation, design, out, config):
    """Same runtime Tcl/audits as V180; no search descriptors or routed labels."""
    from general_reassign.manifests import build_evaluation_bundle
    from general_reassign.runner import NativeRunner, read_metrics
    from general_reassign.inventory import parse
    from general_reassign.audit import (endpoint_audit, spef_annotation_audit,
        repeat_timing_difference, route_coverage, compare_routed_state, liberty_coverage)
    bundle, identity = build_evaluation_bundle(search, evaluation, design,
        Path(search['designs'][design]['baseline_odb']['path']), out)
    scripts = version/'src/evaluation_runtime'
    runner = NativeRunner(image=search['designs'][design]['container_image'],
        program_root=scripts, threads=8, memory_gib=16)
    libs = ' '.join('/input/'+p.name for p in sorted(bundle.glob('lib_*.lib')))
    base = dict(SDC_FILE='/input/approved.sdc',SET_RC='/input/setRC.tcl',
        FASTROUTE='/input/fastroute.tcl',LIB_FILES=libs,NUM_CORES='8',
        MIN_ROUTING_LAYER='metal2',MAX_ROUTING_LAYER='metal20')
    def stage(name, script, files=None, **extra):
        work = out/name
        work.mkdir(parents=True, exist_ok=False)
        for source, target in files or []:
            shutil.copy2(source, work/target)
        runner.run_tcl(script=scripts/script, bundle=bundle, work=work,
                       environment=dict(base, **extra), label='fixed_B:'+name)
        return work
    before = stage('before','inventory.tcl',INVENTORY_INPUT='/input/input.odb',INVENTORY_OUTPUT='/output/inventory.log')
    contract = evaluation['designs'][design]['contract']
    grt = stage('grt','route_global.tcl',INPUT_DB='/input/input.odb',OUTPUT_DB='/output/grt.odb',
                OUTPUT_DIR='/output',GRT_ARGS=contract['grt_args'])
    route = None
    for iteration in [0,1]:
        args = contract['drt_args'].replace('-droute_end_iter 1','-droute_end_iter '+str(iteration))
        route = stage('drt'+str(iteration),'route_detail.tcl',[(grt/'grt.odb','input.odb')],
            INPUT_DB='/output/input.odb',OUTPUT_DB='/output/route.odb',OUTPUT_DIR='/output',DRT_ARGS=args)
    inventory = stage('after','inventory.tcl',[(route/'route.odb','route.odb')],
        INVENTORY_INPUT='/output/route.odb',INVENTORY_OUTPUT='/output/inventory.log')
    rcx = stage('rcx','route_rcx.tcl',[(route/'route.odb','route.odb')],INPUT_DB='/output/route.odb',
        SPEF_OUTPUT='/output/candidate.spef',RCX_RULES='/input/RCX_RULES.rules')
    sta_dirs = []
    for name in ['sta','sta_repeat']:
        directory = stage(name,'sta_final.tcl',[(route/'route.odb','route.odb'),(rcx/'candidate.spef','candidate.spef')],
            INPUT_DB='/output/route.odb',SPEF_INPUT='/output/candidate.spef',OUTPUT_DIR='/output/measurement',
            SPEF_MAX_PARTIAL_NETS=str(config['evaluation']['spef_max_partial_nets']),
            SPEF_MAX_MISSING_LOADS=str(config['evaluation']['spef_max_missing_loads']))
        sta_dirs.append(directory)
    measured = [read_metrics(d/'measurement/metrics.tsv') for d in sta_dirs]
    route_data = parse(inventory/'inventory.log')
    audits = dict(route_state=compare_routed_state(parse(before/'inventory.log'),route_data),
        route_coverage=route_coverage(route_data), liberty=liberty_coverage(sorted(bundle.glob('lib_*.lib')),route_data),
        repeat=repeat_timing_difference(*measured,contract['repeat_sta_tolerance_ns']))
    for i, directory in enumerate(sta_dirs):
        audits['endpoints_'+str(i)] = endpoint_audit(directory/'measurement')
        audits['spef_'+str(i)] = spef_annotation_audit(directory/'measurement',directory/'process.log')
    passed = all(x.get('passed',x.get('complete',False)) for x in audits.values())
    write(out/'status.json',dict(status='passed' if passed else 'failed',audits=audits,
        native_calls=dict(global_route=1,detailed_route_iter0=1,detailed_route_iter1=1,rcx=1,sta=2)))
    if not passed:
        raise ValueError('Baseline final validation failed; inspect '+str(out/'status.json'))
    m = measured[0]
    metrics = dict(max_tns_ns=m['setup_tns_ns'],max_wns_ns=m['setup_wns_ns'],
        min_tns_ns=m['hold_tns_ns'],min_wns_ns=m['hold_wns_ns'],power_total_w=m.get('power_total_w'),
        design_area_um2=m.get('design_area_um2'),route_iteration=1,
        min_violating_endpoints=m.get('hold_violating_endpoints'),max_violating_endpoints=m.get('setup_violating_endpoints'))
    write(out/'metrics.json',metrics)
    write(out/'environment_manifest.json',dict(bundle=identity,contract=contract))
    return out


def baseline(project, design, out, image, executable, *, sdc_file):
    tree = project/'OpenROAD-3D-test'
    version = project/V180
    sys.path[:0] = [str(version/'src'),str(tree/'experiments/full_repair_20260908')]
    import runtime as r
    import physical
    repair = load('release_repair',r.HERE/'run.py')
    # Bind the executable and container by content identity.
    image_id = subprocess.check_output(['docker','image','inspect','--format','{{.Id}}',image],text=True).strip()
    tool = tree/'release-tools'/('openroad-'+sha(executable))
    tool.parent.mkdir(exist_ok=True)
    if not tool.exists():
        shutil.copy2(executable,tool)
        tool.chmod(0o555)
    r.BINARY, r.IMAGE, r.DESIGNS = tool, image_id, dict(DESIGNS)
    out.mkdir(parents=True,exist_ok=False)
    seed_flow = copy_flow(tree/'flow',out/'input_flow',design)
    # Bind the released constraint explicitly; several upstream design folders
    # use a nickname that differs from the directory containing the SDC.
    shutil.copyfile(Path(sdc_file).resolve(strict=True),seed_flow/'release_input.sdc')
    folder, method = DESIGNS[design]
    def docker(flow, command, env=None):
        argv=['docker','run','--rm','--memory=40g','--memory-swap=40g','--cpus=8',
            '--user',f'{os.getuid()}:{os.getgid()}','--entrypoint','/bin/bash',
            '-v',str(project)+':'+str(project)+':ro','-v',str(out)+':'+str(out)+':rw',
            '-v',str(project/'Place-LoL')+':/opt/Place-LoL:ro']
        if flow is not None:
            argv += ['-v',str(flow)+':'+r.FLOW_MOUNT+':rw','-w',r.FLOW_MOUNT]
        for k,v in (env or {}).items():argv += ['-e',str(k)+'='+str(v)]
        return argv+[image_id,'-lc',shlex.join(list(map(str,command)))]
    r.docker = docker
    r.prepare_flow = lambda dest, token: copy_flow(tree/'flow',Path(dest),token)
    command=['make','-j1','DESIGN_CONFIG=designs/nangate45_3D/'+folder+'/config_lol.mk',
        'METHOD='+method,'DEF_VARIANT=default','PLACE_LOL_ROOT=/opt/Place-LoL',
        'SDC_FILE='+r.FLOW_MOUNT+'/release_input.sdc',
        'OPENROAD_EXE='+str(tool),'OR_ARGS=-threads 8','NUM_CORES=8','do-lol-legal-seed']
    r.command(docker(seed_flow,command),out/'input_flow.log')
    results=seed_flow/'results/nangate45_3D'/design/'lol'
    source,sdc=results/'lol_legal_seed.odb',results/'4_cts.sdc'
    r.source_input=lambda token:(source,sdc)
    # Load the SDC clock-port parser.
    clock_parser=load('release_clock_parser',project/'OpenROAD-3D-test/experiments/general_method_v1/development/v180_lol14_20260928/run_baseline_b.py')
    # Restore this invocation's runtime after loading the parser.
    r.BINARY,r.IMAGE,r.DESIGNS=tool,image_id,dict(DESIGNS)
    r.docker=docker
    r.source_input=lambda token:(source,sdc)
    r.prepare_flow=lambda dest, token:copy_flow(tree/'flow',Path(dest),token)
    clocks=clock_parser.clock_ports(sdc)
    catalog_path=tree/'experiments/cell_reassignment_0901_20_method_test/repair_hbt_20260906/seed_catalog.json'
    catalog=read(catalog_path) if catalog_path.exists() else dict(designs={})
    catalog['designs'][design]=dict(public_clock_nets=clocks)
    write(catalog_path,catalog)
    # The existing repair controller owns all acceptance/rollback decisions.
    # A/B final routing is deferred here to the V180 evaluator contract below.
    class Ledger:
        rows={(design,b):dict(status='pending') for b in ['A','B']}
        def update(self,d,b,**kw):self.rows[d,b].update(kw)
    class DeferredFinals:
        def submit(self,*args,**kwargs):return None
    import backend.screen as screen_backend
    screen_backend.e.DESIGNS=dict(DESIGNS)
    capacities=physical.capacity_source(design)['limits']
    config=dict(tolerance_ns=1e-6,designs={design:dict(clock_nets=clocks,
        capacity_limits=capacities,cell_displacement_um=45 if design=='aes' else 50)})
    repaired=out/'repair'
    repair.build_repair(design,repaired,Ledger(),DeferredFinals(),config)
    status=read(repaired/'repair_status.json')
    if status['status']!='complete' or not status['once_per_tier']:
        raise ValueError('Baseline repair did not complete both tier invocations')
    platform=seed_flow/'platforms/nangate45_3D'
    search_template=read(version/'search_inputs.json')
    example=next(iter(search_template['designs'].values()))
    entry=dict(example)
    # Ask the selected design's Make configuration for its actual Liberty list,
    # including memory/macro models. Do not assume every design uses only two libs.
    export_mk=seed_flow/'release-models.mk'
    selected_vars=['LIB_FILES','ADDITIONAL_LIBS']
    expression="import os,json;open('release-models.json','w').write(json.dumps({k:os.environ.get(k,'') for k in "+repr(selected_vars)+"}))"
    export_mk.write_text('release-models:\n\t@python3 -c '+shlex.quote(expression)+'\n')
    r.command(docker(seed_flow,['make','-s','-f','Makefile','-f','release-models.mk',
        'DESIGN_CONFIG=designs/nangate45_3D/'+folder+'/config_lol.mk','METHOD='+method,
        'DEF_VARIANT=default','PLACE_LOL_ROOT=/opt/Place-LoL','release-models']),out/'models.log')
    loaded=read(seed_flow/'release-models.json')
    lib_paths=[]
    for value in loaded.values():
        for name in shlex.split(value):
            path=Path(name)
            if name.startswith(r.FLOW_MOUNT+'/'):
                path=seed_flow/path.relative_to(r.FLOW_MOUNT)
            elif not path.is_absolute():path=seed_flow/path
            if str(path).endswith('.lib.gz'):
                destination=out/'models'/path.name[:-3]
                destination.parent.mkdir(exist_ok=True)
                with gzip.open(path,'rb') as compressed:destination.write_bytes(compressed.read())
                path=destination
            if path.suffix=='.lib' and path not in lib_paths:lib_paths.append(path)
    if not lib_paths:raise ValueError('Selected Make configuration exported no Liberty files')
    entry.update(baseline_odb=artifact(repaired/'B.odb'),sdc=artifact(sdc),
        static_openroad_binary=artifact(tool),container_image=image_id,
        liberty_files=[artifact(path,kind='lib') for path in lib_paths],
        static_platform_sources=[artifact(platform/n,key=n) for n in ['setRC.tcl','fastroute.tcl','make_tracks.tcl']])
    entry['constraints']=dict(entry['constraints'],tier_capacity=capacities,
        ordinary_max_displacement_um=45 if design=='aes' else 50,
        capacity_input=artifact(project/'Place-LoL/binaries/converted_input/default'/(design+'.input')))
    search=dict(search_template,designs={design:entry})
    eval_template=read(version/'evaluation_inputs.json')
    ev=dict(contract=next(iter(eval_template['designs'].values()))['contract'])
    # Build evaluator inputs for this baseline and toolchain.
    ev.update(fixed_B=entry['baseline_odb'],sdc=entry['sdc'],backend_binary=entry['static_openroad_binary'],
        container_image=image_id,extraction_rules=[artifact(platform/'nangate45_3D.rules',kind='rules',key='RCX_RULES')])
    evaluation=dict(eval_template,designs={design:ev},new_baseline_router_calls_allowed=True,
                    package_state='fresh_baseline_rebuilt_for_this_reproduction')
    current_config=read(version/'config.json')
    evaluate_baseline(version,search,evaluation,design,out/'B_final',current_config)
    ev.update(baseline_metrics=artifact(out/'B_final/metrics.json'),baseline_status=artifact(out/'B_final/status.json'),
        environment_manifest=artifact(out/'B_final/environment_manifest.json'))
    ev.pop('metric_snapshot',None)
    write(out/'search_inputs.json',search)
    write(out/'evaluation_inputs.json',evaluation)
    write(out/'baseline.json',dict(design=design,validated=True,source=artifact(source),B=entry['baseline_odb'],
        final_status=artifact(out/'B_final/status.json'),fresh=True))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--workspace',type=Path,required=True)
    sub=p.add_subparsers(dest='command',required=True)
    b=sub.add_parser('baseline');b.add_argument('--design',choices=DESIGNS,required=True)
    b.add_argument('--image',required=True);b.add_argument('--openroad',type=Path,required=True)
    b.add_argument('--sdc',type=Path,required=True)
    b.add_argument('--out',type=Path,required=True)
    for name in ['v180']:
        q=sub.add_parser(name);q.add_argument('--baseline-run',type=Path,required=True)
        q.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    if sys.version_info[:2]!=(3,9):p.error('Use CPython 3.9')
    if a.out.exists():p.error('Output must be a new directory')
    project=a.workspace.resolve()/'Open3DBench'
    if a.command=='baseline':
        baseline(project,a.design,a.out.resolve(),a.image,a.openroad.resolve(strict=True),sdc_file=a.sdc);return
    base=a.baseline_run.resolve(strict=True)
    identity=read(base/'baseline.json')
    if not identity['validated'] or read(base/'B_final/status.json')['status']!='passed':
        p.error('Invalid baseline cannot be used for search/fallback')
    design=identity['design'];version=project/V180
    sys.path[:0]=[str(version/'src'),str(version)]
    from general_reassign.manifests import validate_search_manifest,validate_evaluation_manifest
    from general_reassign.workflow import GeneralReassignWorkflow
    validate_search_manifest(base/'search_inputs.json');validate_evaluation_manifest(base/'evaluation_inputs.json')
    a.out.mkdir(parents=True,exist_ok=False)
    config=read(version/'config.json');config['active_designs']=[design]
    write(a.out/'config.json',config)
    if a.command=='v180':
        import run_portfolio as retained
        class PortableStudy(retained.Study):
            def workflow(self,token,policy):
                root=self.out/token/'policies'/policy;root.mkdir(parents=True)
                write(root/'config.json',retained.policy_config(self.common,policy))
                return GeneralReassignWorkflow(work_root=version,out_root=root,
                    search_manifest_path=base/'search_inputs.json',evaluation_manifest_path=base/'evaluation_inputs.json',
                    config_path=root/'config.json',designs=[token],n=self.common['policy_portfolio']['final_n'],max_workers=1)
        report=PortableStudy(a.out.resolve(),config).run_design(design)
        write(a.out/'summary.json',report)


if __name__=='__main__':
    main()
