"""Bind the retained controller, adapted program and native helpers separately."""
from pathlib import Path
import sys

from general_reassign.common import artifact, digest, sha256


V180 = Path(__file__).resolve().parents[1]


def program_identity(root):
    root = Path(root)
    files = [root / 'run_portfolio.py']
    files += sorted((root / 'src/general_reassign').rglob('*.py'))
    files += sorted((root / 'src/general_reassign').glob('*.tcl'))
    records = [(str(path.relative_to(root)), sha256(path)) for path in files]
    return dict(program_sha256=digest(records), files=dict(records),
                controller_sha256=sha256(root / 'run_portfolio.py'),
                configuration_sha256=sha256(root / 'config.json'))


def execution_identity(environment, config):
    frozen = program_identity(V180 / 'frozen')
    ported = program_identity(V180 / 'ported')
    helper = V180 / 'ported/src/general_reassign/electrical/tree_server'
    return dict(schema='taiwei_v180_execution_identity_v1',
        algorithm_version='V180_taiwei_V003',
        split_admission_policy='physical_connectivity_v1',
        primary_input_policy='fixed_native_source_receivers_v1',
        launch_interval_policy='native_startpoint_data_interval_v1',
        version_source={str(p.relative_to(V180)):sha256(p) for p in sorted(V180.rglob('*'))
            if p.is_file() and (p.parent == V180 or p.parent.name in {'adapter','common'})
            and p.suffix in {'.py','.tcl','.json'}},
        shared_original_helpers={str(p):sha256(p) for p in sorted((V180.parent/'common').iterdir())
            if p.is_file() and p.suffix in {'.py','.tcl'}},
        frozen_source=frozen, ported_source=ported,
        original_controller_unchanged=frozen['controller_sha256'] == ported['controller_sha256'],
        original_configuration_unchanged=frozen['configuration_sha256'] == ported['configuration_sha256'],
        tools=dict(
            python=artifact(Path(sys.executable).resolve(), kind='actual_python_executable', key='python'),
            python_version=sys.version,
            openroad=artifact(Path(environment['OPENROAD_EXE']).resolve(), kind='actual_openroad_executable', key='openroad'),
            tree_helper=artifact(helper, kind='target_built_v180_tree_helper', key='tree_server')),
        effective_runtime=dict(
            aggregate_memory_limit_bytes=128000000000,
            design_memory_limit_bytes=38000000000,
            aggregate_swap_limit_bytes=0,
            parallel_design_workers=3, native_workers_per_design=1,
            reservation_worker_memory_gib=16, reservation_headroom_gib=8,
            native_threads=int(environment['NUM_CORES']),
            early_cap=config['policy_portfolio']['native_attempts_per_design'],
            final_cap=config['policy_portfolio']['final_n']))
