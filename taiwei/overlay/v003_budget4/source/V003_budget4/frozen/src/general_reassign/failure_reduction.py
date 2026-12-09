"""Propose fresh B-rooted subsets after a current invocation's ordinary failure."""
from copy import deepcopy

from .capacity import CapacityCompensator
from .common import digest
from .errors import OrdinaryPlacementFailure
from .inventory import component_groups
from .propose import _pressure_by_instance
from .row_geometry import dimensions
from .row_pack import legalize


def failure_evidence(targets, target):
    return {'stage': 'ordinary_legalization', 'blocking_target': target,
            'input_targets_sha256': digest(targets), 'bounded_failure_not_impossibility': True}


def preview(data, targets):
    result = deepcopy(data)
    for name, master in targets.items():
        inst = result['instances'][name]
        x, y = inst['xy']
        width, height = dimensions(data['masters'][master], inst['orient'])
        inst.update(master=master, box=[x, y, x+width, y+height])
    return result


def reduce_failed_bundles(data, records, endpoints, *, entry, eligible, protected, ordinary_options,
                          capacity_options, options, processed=()):
    pressure = _pressure_by_instance(data, endpoints)
    weights = {}
    for group in component_groups(data):
        weight = max((pressure.get(e['name'], {}).get('max', 0) for e in group['endpoints']), default=0)
        for endpoint in group['endpoints']:
            if endpoint['kind'] == 'I':
                weights[endpoint['name']] = max(weights.get(endpoint['name'], 0), weight)
    reports = []
    for record in records:
        if len(reports) >= options['max_roots_per_refresh']:
            break
        evidence = record.get('failure_evidence', {})
        parent = record['descriptor']
        original = parent['targets']
        if (record['candidate_id'] in processed or record.get('status') != 'failed'
                or evidence.get('stage') != 'ordinary_legalization' or len(original) <= 1
                or evidence.get('input_targets_sha256') != digest(original)
                or evidence.get('blocking_target') not in original):
            continue
        if not set(original) <= set(eligible) or set(original) & set(protected):
            continue
        report = {'source_candidate_id': record['candidate_id'], 'status': 'bounded_failure',
                  'original_targets_sha256': digest(original), 'removed_targets': [], 'host_steps': []}
        targets = dict(original)
        blocker = evidence['blocking_target']
        for step in range(options['host_placement_attempts_per_root']):
            if blocker not in targets or len(report['removed_targets']) >= options['max_removed_targets']:
                break
            del targets[blocker]
            report['removed_targets'].append(blocker)
            if not targets:
                report['failure_reason'] = 'no nonempty reduced target map'
                break
            solver = CapacityCompensator(data, suffixes=entry['tier_master_suffixes'],
                capacity=entry['constraints']['tier_capacity'], eligible=set(eligible)-set(report['removed_targets']),
                pressure=weights, radius_um=entry['constraints'].get('ordinary_max_displacement_um') or 50,
                beam_width=capacity_options['beam_width'], branch_width=capacity_options['branch_width'], max_donors=capacity_options['max_donors'])
            compensation = solver.propose(targets)
            if compensation['status'] == 'bounded_search_exhausted':
                report['failure_reason'] = 'reduced bundle has no bounded capacity compensation'
                break
            if compensation['proposals']:
                targets = compensation['proposals'][0]['targets']
            step_record = {'step': step, 'targets_sha256': digest(targets), 'target_count': len(targets)}
            try:
                placement = legalize(data, preview(data, targets), targets,
                    suffixes=entry['tier_master_suffixes'], displacement_cap_um=entry['constraints'].get('ordinary_max_displacement_um'),
                    search_radius_um=ordinary_options.get('search_radius_um', 50), protected=protected,
                    max_neighbor_cells=ordinary_options.get('max_neighbor_cells', 64), max_rows=ordinary_options.get('max_rows', 32),
                    allow_reorientation=ordinary_options.get('allow_reorientation', True))
            except OrdinaryPlacementFailure as exc:
                blocker = exc.target
                step_record.update(status='ordinary_failure', blocking_target=blocker)
                report['host_steps'].append(step_record)
                continue
            except ValueError as exc:
                step_record.update(status='other_geometry_failure', reason=str(exc))
                report['host_steps'].append(step_record)
                break
            step_record.update(status='ordinary_plan_complete')
            report['host_steps'].append(step_record)
            lane = parent.get('lane', 'tns')
            values = [weights.get(name, 0) for name in targets]
            score = max(values, default=0) if lane == 'wns' else sum(values)
            descriptor = {'family': 'geometry_reduced_bundle', 'lane': lane, 'lane_score': score,
                'targets': dict(sorted(targets.items())), 'source': 'current_invocation_structured_ordinary_failures',
                'rationale': 'rebuild a reduced bundle from fixed B after bounded ordinary placement failure',
                'failure_reduction_evidence': {'source_candidate_id': record['candidate_id'],
                    'removed_targets': list(report['removed_targets']), 'host_steps': deepcopy(report['host_steps']),
                    'fresh_native_transaction_and_STA_required': True, 'host_geometry_is_not_PPA': True,
                    'no_global_target_ban': True}}
            token = digest(descriptor)
            descriptor.update(candidate_id='c_'+token[:20], descriptor_digest=token)
            report.update(status='proposed', descriptor=descriptor,
                          ordinary_plan_sha256=digest(placement['placements']))
            break
        reports.append(report)
    return reports
