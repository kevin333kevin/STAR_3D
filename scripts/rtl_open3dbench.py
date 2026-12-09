"""Synthesize RTL, construct LoL input, invoke the original external placer."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from common import REPO, artifact, run, write

def synthesize(a,recipe):
    """Create a new 2D netlist and IO floorplan before external placement."""
    project=a.workspace/'Open3DBench';flow=project/'OpenROAD-3D-test/flow';lol=project/'Place-LoL'
    work=a.out/'rtl_frontend';work.mkdir()
    config=work/'config2d.mk'
    top='ariane'if a.design in ['ariane133','ariane136']else recipe['top']
    values=recipe['resolved_values']
    text='export DESIGN_NICKNAME := '+a.design+'\nexport DESIGN_NAME := '+top+'\nexport PLATFORM := nangate45\nexport FLOW_VARIANT := star3d\n'
    text+='export VERILOG_FILES := '+' '.join(str(a.data_root/p)for p in recipe['rtl'])+'\n'
    text+='export VERILOG_INCLUDE_DIRS := '+' '.join(str(a.data_root/p)for p in recipe['include_dirs'])+'\n'
    text+='export SDC_FILE := '+str(a.data_root/recipe['original_sdc'])+'\n'
    for key in ['SYNTH_HIERARCHICAL','ABC_AREA','SKIP_GATE_CLONING','VERILOG_DEFINES','SYNTH_MEMORY_MAX_BITS']:
        if values.get(key):text+='export '+key+' := '+values[key]+'\n'
    text+='export CORE_UTILIZATION := '+(values.get('CORE_UTILIZATION')or'60')+'\nexport CORE_ASPECT_RATIO := 1\nexport CORE_MARGIN := 1\n'
    if a.design in ['ariane133','ariane136','bp','bp_be','bp_fe','bp_multi','swerv_wrapper']:
        text+='export ADDITIONAL_LEFS := $(sort $(wildcard $(PLATFORM_DIR)/lef/fakeram*.lef))\nexport ADDITIONAL_LIBS := $(sort $(wildcard $(PLATFORM_DIR)/lib/fakeram*.lib))\n'
    config.write_text(text)
    argv=['docker','run','--rm','--user',f'{os.getuid()}:{os.getgid()}','-v',str(project)+':'+str(project)+':rw',
        '-v',str(a.out)+':'+str(a.out)+':rw','-v',str(a.data_root)+':'+str(a.data_root)+':ro','-w',str(flow),
        '--entrypoint','/bin/bash',a.image,'-lc']
    prefix=getattr(a,'yosys_prefix',None)
    if prefix:
        prefix=prefix.resolve(strict=True)
        if not(prefix/'bin/yosys').is_file():raise ValueError('--yosys-prefix must contain bin/yosys')
        argv=argv[:-4]+['-v',str(prefix)+':/opt/star3d-yosys:ro',*argv[-4:]]
    import shlex
    command=['make','-j1','FLOW_HOME='+str(flow),'DESIGN_CONFIG='+str(config),'YOSYS_EXE=/opt/star3d-yosys/bin/yosys',
        'OPENROAD_EXE='+str(a.openroad),'NUM_CORES=8','OR_ARGS=-threads 8',
        'RESULTS_DIR='+str(work/'results'),'OBJECTS_DIR='+str(work/'objects'),'REPORTS_DIR='+str(work/'reports'),'LOG_DIR='+str(work/'logs'),'synth','floorplan']
    run(argv+[shlex.join(command)])
    db=work/'results/2_2_floorplan_io.odb'
    if not db.is_file():raise ValueError('Synthesis/floorplan did not produce the expected 2D IO checkpoint')
    script=work/'export.tcl';script.write_text('read_db $::env(STAR3D_INPUT)\nwrite_def $::env(STAR3D_DEF)\nexit\n')
    export=argv[:-4]+['-e','STAR3D_INPUT='+str(db),'-e','STAR3D_DEF='+str(work/'floorplan.def'),*argv[-4:]]
    run(export+[shlex.join([str(a.openroad),'-no_init','-exit',str(script)])])
    return work

def prepare(a,case,recipe):
    if a.placer_config:
        from placer_driver import load_entry
        a.placer_config=a.placer_config.resolve(strict=True)
        entry=load_entry(a.placer_config,recipe['placer'])
        driver=[sys.executable,'-B',REPO/'scripts/placer_driver.py','--config',a.placer_config]
        driver_identity=dict(configuration=artifact(a.placer_config),launcher=artifact(entry['argv'][0]))
    else:
        if not a.placer_driver or not a.placer_driver.is_file()or not os.access(a.placer_driver,os.X_OK):
            raise ValueError('Fresh RTL placement requires an installed upstream placer: use --placer-config or --placer-driver. See docs/reproduction.md.')
        a.placer_driver=a.placer_driver.resolve()
        driver=[a.placer_driver]
        driver_identity=dict(executable=artifact(a.placer_driver))
    project=a.workspace/'Open3DBench';lol=project/'Place-LoL'
    work=synthesize(a,recipe)
    # The pinned converter uses the generated DEF topology and original technology views.
    params=json.loads((lol/'test/3D_input_default'/f'{a.design}.json').read_text())
    for key in ['lef_input','lib_input']:
        params[key]=[str(lol/x)for x in params[key]]
    params['def_input']=str(work/'floorplan.def');params['verilog_input']=str(work/'results/1_synth.v');params['gpu']=0
    params_file=work/'converter.json';write(params_file,params)
    converted=work/(a.design+'.input')
    run([sys.executable,'-B',lol/'dreamplace/convert_input.py',params_file,a.design,'default','100','--outfile',converted],cwd=lol/'install',env=dict(os.environ,PYTHONPATH=str(lol/'install')))
    raw=work/(a.design+'.txt')
    run(driver+[converted,raw,recipe['placer'],a.design],cwd=work)
    if not raw.is_file():raise ValueError('The placer driver did not produce its required output')
    method=recipe['placer'];year='iccad2022'if method in ['cadb1051','cadb1021']else'iccad2023'
    for src,dst in [(converted,lol/'binaries/converted_input/default'/(a.design+'.input')),(raw,lol/f'binaries/{year}/{method}/output/default'/(a.design+'.txt')),(work/'floorplan.def',lol/f'benchmarks/3D_input/{a.design}/2_2_floorplan_io.def')]:
        dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst)
    # Reuse the newly synthesized topology in both conversion directions.
    # The upstream shell wrapper reloads its benchmark JSON.
    run([sys.executable,'-B',lol/'dreamplace/convert_output.py',params_file,a.design,method,'default',
        '--txt-file',raw,'--output-dir',lol/'binaries/converted_output/default'/method],
        cwd=lol/'install',env=dict(os.environ,PYTHONPATH=str(lol/'install')))
    write(work/'identity.json',dict(origin='new_synthesis_and_new_external_placement',placer_driver=driver_identity,rtl=[artifact(a.data_root/p)for p in recipe['rtl']],placer_output=artifact(raw)))
