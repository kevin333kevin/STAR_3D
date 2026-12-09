"""Portable budget4 I/O and recovery checks; importing this module runs no EDA."""
from copy import deepcopy
import datetime
import filecmp
import hashlib
import json
import math
from pathlib import Path
import shutil

VERSION = 'V003_fast_v5_budget4_v1'
POLICIES = ('grt_joint_partition', 'grt_paired_interaction',
            'grt_native_repair', 'grt_endpoint_coloring')
IDENTITY_KEYS = ('baseline', 'captured_files', 'flow_source_files',
                 'postcts_files', 'grt_files', 'route_profile', 'environment')


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n')
    temporary.replace(path)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    allow_nan=False).encode()).hexdigest()


def verify_file(record):
    path = Path(record['path'])
    if not path.is_file() or path.stat().st_size != record['bytes'] or sha(path) != record['sha256']:
        raise ValueError('Missing or changed artifact: ' + str(path))
    return path


def artifact(path):
    path = Path(path).resolve(strict=True)
    return dict(path=str(path), bytes=path.stat().st_size, sha256=sha(path))


def effective_config(original, design):
    config = deepcopy(original)
    config['active_designs'] = [design]
    config['algorithm_version'] = VERSION
    options = config['policy_portfolio']
    options.update(native_attempts_per_design=16, minimum_attempts_per_policy=4,
                   adaptive_attempts=4, endpoint_coloring_attempts=4,
                   native_repair_attempts=4, paired_interaction_attempts=4,
                   joint_partition_attempts=4, final_n=8,
                   precursor_attempts={p: 4 for p in POLICIES[:3]},
                   experiment_variant=VERSION,
                   allocation='four slots per policy; complete interaction, two seed/repair trajectories, representative coverage')
    options['fixed_fourth']['native_attempts'] = 4
    if options['fourth_policy_mode'] != 'fixed_endpoint_coloring':
        raise ValueError('budget4 requires its fixed endpoint-coloring fourth policy')
    return config


def equal_generated_sdc(left, right):
    """Only write_sdc's date at line three may differ; constraints stay exact."""
    a, b = (Path(p).read_bytes().splitlines(keepends=True) for p in (left, right))
    if a == b:
        return True
    if min(len(a), len(b)) < 3 or any(lines[1].strip() != b'# Created by write_sdc' for lines in (a, b)):
        return False
    for lines in (a, b):
        if not lines[2].startswith(b'# '):
            return False
        try:
            datetime.datetime.strptime(lines[2][2:].decode('ascii').strip(), '%a %b %d %H:%M:%S %Y')
        except (ValueError, UnicodeError):
            return False
    return a[:2] + a[3:] == b[:2] + b[3:]


def saved_root(path):
    path = Path(path).resolve(strict=True)
    if (path / 'run/features/features.json').is_file():
        return path / 'run'
    if (path / 'features/features.json').is_file():
        return path
    raise ValueError('Saved run has no feature identity: ' + str(path))


def checked_frozen(base, design, verify=verify_file):
    base = Path(base)
    portfolio = read(base / design / 'portfolio.json')
    rows = portfolio['candidates']
    if (portfolio.get('all_policy_search_closed') is not True
            or portfolio.get('final_feedback_to_search') is not False
            or portfolio['n_selected'] != len(rows) or len(rows) > 8):
        raise ValueError('Final portfolio is not frozen within the eight-candidate cap')
    fingerprints = [r['canonical_solution_fingerprint'] for r in rows]
    if len(set(fingerprints)) != len(rows) or any(not f for f in fingerprints):
        raise ValueError('Frozen physical candidates are missing identities or are duplicated')
    result = []
    for row in rows:
        policy, cid = row['policy'], row['candidate_id']
        if policy not in POLICIES or not isinstance(cid, str) or Path(cid).name != cid:
            raise ValueError('Frozen candidate is outside the four-policy scope')
        root = base / design / 'policies' / policy
        matches = [f for f in read(root / 'portfolio.json')['candidates'] if f['candidate_id'] == cid]
        if len(matches) != 1:
            raise ValueError('Frozen candidate is not uniquely bound to its policy')
        frozen = matches[0]
        if frozen['canonical_solution_fingerprint'] != row['canonical_solution_fingerprint']:
            raise ValueError('Global and policy frozen identities differ')
        for key in ('grt_odb', 'grt_sdc', 'grt_inventory'):
            verify(frozen[key])
        result.append((policy, frozen))
    return portfolio, result


def try_saved_route(history, design, policy, frozen, features, new_config, verify=verify_file):
    """Match cached results by physical inputs and evaluation configuration."""
    history = saved_root(history)
    old_features = read(history / 'features/features.json')
    old_identity, new_identity = old_features['cache_identity'], features['cache_identity']
    boundary = {key: key in old_identity and key in new_identity
                and old_identity[key] == new_identity[key] for key in IDENTITY_KEYS}
    if not all(boundary.values()):
        return None, dict(source=str(history), boundary_checks=boundary)
    report = read(history / design / 'final_report.json')
    if report['portfolio'].get('all_policy_search_closed') is not True:
        return None, dict(source=str(history), reason='saved portfolio is not closed')
    for row in report['portfolio']['candidates']:
        old_policy, cid = row['policy'], row['candidate_id']
        if old_policy not in POLICIES or not isinstance(cid, str) or Path(cid).name != cid:
            continue
        root = history / design / 'policies' / old_policy
        candidate = root / 'candidates' / cid
        try:
            search = read(candidate / 'search_result.json')
            config = read(root / 'config.json')
            result_path = candidate / 'final/final_result.json'
            result = read(result_path)
            checks = dict(
                canonical_state=search['canonical_solution_fingerprint'] == frozen['canonical_solution_fingerprint'],
                evaluation_configuration=config['evaluation'] == new_config['evaluation'],
                objective_configuration=config['objective'] == new_config['objective'],
                completed_valid=result['status'] == 'complete'
                    and result['physical_passed'] is True and result['timing_passed'] is True)
            if not all(checks.values()):
                continue
            checks.update(
                grt_odb=filecmp.cmp(verify(search['grt_odb']), verify(frozen['grt_odb']), shallow=False),
                grt_inventory=filecmp.cmp(verify(search['grt_inventory']), verify(frozen['grt_inventory']), shallow=False),
                grt_sdc_equal_except_generated_date_comment=equal_generated_sdc(
                    verify(search['grt_sdc']), verify(frozen['grt_sdc'])))
            if not all(checks.values()):
                continue
            if not result.get('routed_artifacts'):
                continue
            for record in result['routed_artifacts'].values():
                verify(record)
            result = deepcopy(result)
            qualified = policy + ':' + frozen['candidate_id']
            result['candidate_id'] = qualified
            return dict(qualified_candidate_id=qualified, evaluation_kind='reused_saved_drt',
                        new_drt_calls=0, source_history=str(history), source_final_result=str(result_path),
                        source_final_result_sha256=sha(result_path), source_candidate_id=old_policy + ':' + cid,
                        input_equivalence=dict(boundary_checks=boundary, byte_and_configuration_checks=checks),
                        result=result), None
        except (OSError, ValueError, KeyError):
            continue
    return None, dict(source=str(history), reason='No completed, valid saved final with exactly matching inputs')


def validate_receipt(record, qualified, binding, verify=verify_file):
    if record.get('binding') != binding or record.get('qualified_candidate_id') != qualified:
        raise ValueError('Route receipt belongs to another invocation or frozen candidate')
    result = record['result']
    if result['candidate_id'] != qualified or result.get('status') not in ('complete', 'failed'):
        raise ValueError('Route receipt is not a terminal result for this candidate')
    kind = record['evaluation_kind']
    if kind not in ('new_drt', 'reused_saved_drt'):
        raise ValueError('Unknown route receipt evaluation kind')
    calls = record['new_drt_calls']
    if isinstance(calls, bool) or calls not in (0, 1) or (kind == 'reused_saved_drt' and calls != 0):
        raise ValueError('Route receipt exceeds the one-DRT budget')
    if kind == 'new_drt':
        actual = result['actual_route_calls']
        if actual['step_dr'] != 0 or actual['detailed_route'] != calls:
            raise ValueError('Route receipt disagrees with observed native routing')
        if result['status'] == 'complete' and calls != 1:
            raise ValueError('A completed fresh final must have exactly one DRT')
    if result['status'] == 'complete' and result.get('physical_passed') and result.get('timing_passed'):
        if not result.get('routed_artifacts'):
            raise ValueError('A valid result must retain its physical handoff')
        for value in result['metrics'].values():
            if isinstance(value, (int, float)) and not math.isfinite(value):
                raise ValueError('Nonfinite final metrics')
        for artifact_record in result['routed_artifacts'].values():
            verify(artifact_record)


def refuse_unfinished_dispatch(dispatch, candidate_root):
    root = Path(candidate_root)
    if Path(dispatch).exists() or (root / 'final/drt_attempt.json').exists() or (root / 'final').exists():
        raise ValueError('Final dispatch has no terminal receipt: ' + str(root)
                         + '. Inspect native processes and explicitly recover the saved routed result; automatic DRT replay is forbidden.')


def commit_handoff(out, records, provenance):
    """Verify all sources before copying; publish commit only after the full copy."""
    out = Path(out)
    verified = {name: verify_file(record) for name, record in records.items()}
    if not verified or any(Path(name).name != name for name in verified):
        raise ValueError('Invalid handoff file set')
    destination = out / 'selected_handoff'
    temporary = out / '.selected_handoff.tmp'
    if destination.exists():
        if {p.name for p in destination.iterdir()} != set(records):
            raise ValueError('Existing handoff file set changed')
        for name, original in records.items():
            if sha(destination / name) != original['sha256']:
                raise ValueError('Existing handoff differs from its evaluated result')
    else:
        if temporary.exists():
            shutil.rmtree(temporary)
        temporary.mkdir()
        for name, source in verified.items():
            shutil.copy2(source, temporary / name)
        temporary.replace(destination)
    provenance = dict(provenance, artifacts={p.name: artifact(p) for p in sorted(destination.iterdir())})
    write(out / 'commit.json', provenance)
    return provenance
