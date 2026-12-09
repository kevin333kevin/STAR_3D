"""Shared B-rooted proposal expansion and measured placement portfolio policy."""
from .capacity import CapacityCompensator
from .common import digest
from .inventory import component_groups
from .propose import _pressure_by_instance
from .large_parent_union import capacity_limit_failure


def merge_equivalent_descriptors(descriptors):
    """Merge identical B-rooted target maps before costly native transactions.

    This key is only valid for the present fixed-B, deterministic placement
    policy. A future parent/anchor/placement-policy variant must extend it.
    Native physical identity remains the final solution identity.
    """
    merged = {}
    for desc in descriptors:
        targets_key = tuple(sorted(desc['targets'].items()))
        if not targets_key:
            continue
        interaction = desc.get('paired_interaction_evidence', {})
        # A/B/A+B members are experiments, not interchangeable target-map
        # aliases.  Preserve the mask and hard-retained context even when
        # capacity compensation happens to make two maps electrically equal.
        experiment_key = ()
        if interaction:
            experiment_key = (
                'paired_interaction', interaction.get('pair_id'),
                interaction.get('phase'), interaction.get('member'),
                interaction.get('base_pair_id'),
                tuple(interaction.get('disabled_block_cells', ())),
                tuple(interaction.get('retained_context_cells', ())))
        key = (targets_key, experiment_key)
        if key not in merged:
            merged[key] = {**desc, 'targets':dict(desc['targets']), 'proposal_lineage':[]}
        for ancestor in desc.get('proposal_lineage', []):
            if ancestor not in merged[key]['proposal_lineage']:
                merged[key]['proposal_lineage'].append(ancestor)
        merged[key]['proposal_lineage'].append({
            'candidate_id':desc['candidate_id'], 'family':desc['family'],
            'lane':desc.get('lane'), 'rationale':desc.get('rationale')})
    return list(merged.values())


def expand_capacity_descriptors(data, descriptors, endpoint_slacks, *, entry, options, cap,
                                feedback_records=None, baseline=None, known_targets=(), load_index=None):
    seeds = merge_equivalent_descriptors(descriptors['descriptors'])
    pressure = _pressure_by_instance(data, endpoint_slacks)
    neighbor_pressure = {}
    for group in component_groups(data):
        weight = max((pressure.get(e['name'], {}).get('max', 0) for e in group['endpoints']), default=0)
        for endpoint in group['endpoints']:
            if endpoint['kind'] == 'I':
                name = endpoint['name']
                neighbor_pressure[name] = max(neighbor_pressure.get(name, 0), weight)
    solver = CapacityCompensator(data, suffixes=entry['tier_master_suffixes'],
        capacity=entry['constraints']['tier_capacity'], eligible=set(descriptors['eligible_cells']),
        pressure=neighbor_pressure, radius_um=entry['constraints'].get('ordinary_max_displacement_um') or 50,
        beam_width=int(options['beam_width']), branch_width=int(options['branch_width']),
        max_donors=int(options['max_donors']))
    feedback = feedback_records is not None
    known = set(known_targets)
    filtered_known = 0
    load_parents = {r['candidate_id']: r['descriptor']['targets'] for r in feedback_records or ()}
    load_parents['fixed_B'] = {}
    if feedback:
        # Filter only unchanged, already-capacity-legal known maps. A known
        # over-capacity seed can still yield distinct valid donor variants.
        eligible = set(descriptors['eligible_cells'])
        from .topology import paired_master
        remaining = []
        for seed in seeds:
            if not set(seed['targets']) <= eligible or any(
                    master not in data['masters'] or master != paired_master(
                        data['instances'][name]['master'], entry['tier_master_suffixes'])
                    for name, master in seed['targets'].items()):
                raise ValueError('invalid feedback target map')
            key = tuple(sorted(seed['targets'].items()))
            if key in known and solver.excess(solver.totals(seed['targets'])) <= 0:
                filtered_known += 1
            else:
                remaining.append(seed)
        # This precedes the FIRST bounded discard, not just final pool entry.
        seeds = admit_feedback(remaining, feedback_records, baseline or {}, len(remaining))
    expanded = []
    evidence = []
    for seed in seeds:
        if feedback and len(evidence) >= cap:
            break
        failure = capacity_limit_failure(seed, seed['targets'])
        if failure:
            evidence.append({'seed_id': seed['candidate_id'], 'status': failure,
                             'states': 0, 'available_variants': 0})
            continue
        # Path partitions and factorial interaction masks explicitly bind cells
        # that must remain disabled/retained. Capacity may not silently activate
        # another block and invalidate the candidate identity.
        partition = seed.get('path_partition_evidence', {})
        interaction = seed.get('paired_interaction_evidence', {})
        retained_stages = (set(partition.get('segment_cells', ())) - set(seed['targets']))
        retained_stages.update(interaction.get('disabled_block_cells', ()))
        retained_stages.update(interaction.get('retained_context_cells', ()))
        bundle = solver.propose(seed['targets'], excluded_donors=retained_stages)
        evidence.append({'seed_id':seed['candidate_id'], 'status':bundle['status'],
                         'states':bundle['states'], 'available_variants':len(bundle['proposals']),
                         'retained_path_stages_excluded_from_donors': sorted(retained_stages),
                         'paired_interaction_mask_bound': bool(interaction)})
        variants = bundle['proposals']
        load_evidence = seed.get('bulk_evidence', {})
        load_parent = None
        if load_index is not None and load_evidence.get('discovery_mode') == 'direct_pin_load':
            from .direct_partition import order_group
            load_parent = load_parents[load_evidence['load_reference_candidate_id']]
            # Complete donor maps, before retaining the bounded alternatives.
            variants, load_event = order_group(load_index, variants, load_parent, compact=True)
            evidence[-1]['direct_pin_load_order'] = {
                'applied': load_event['applied'], 'reason': load_event['reason']}
        variants = variants[:int(options['variants_per_seed'])]
        # Preserve bounded failures as diagnostics, rather than claiming that
        # failure of the donor beam proves global infeasibility.
        produced = []
        if not variants:
            produced.append({**seed, 'capacity_seed_id':seed['candidate_id'], 'capacity_variant':0})
        for rank, variant in enumerate(variants):
            failure = capacity_limit_failure(seed, variant['targets'])
            if failure:
                evidence[-1].setdefault('union_limit_rejections', []).append(
                    {'variant': rank, 'reason': failure, 'target_count': len(variant['targets'])})
                continue
            value = {**seed, 'targets':variant['targets'], 'capacity_seed_id':seed['candidate_id'],
                     'capacity_variant':rank, 'capacity_compensation':variant,
                     'rationale':'capacity compensated '+seed['rationale']}
            if load_parent is not None:
                from .bulk_load_order import summary
                value['bulk_evidence'] = {**load_evidence,
                    'direct_pin_load': summary(load_index.score(variant['targets'], load_parent)),
                    'direct_pin_load_includes_capacity_donors': True}
            token = digest({k:v for k,v in value.items() if k not in {'candidate_id','descriptor_digest'}})
            produced.append({**value, 'candidate_id':'c_'+token[:20], 'descriptor_digest':token})
        expanded.extend(d for d in produced if not feedback or tuple(sorted(d['targets'].items())) not in known)
        if len(expanded) >= cap:
            break
    # First alternatives from different seeds precede later donor choices.
    expanded.sort(key=lambda x:(x['capacity_variant'], -x.get('lane_score', 0), x['candidate_id']))
    unique = merge_equivalent_descriptors(expanded)
    if feedback:
        unique = [d for d in unique if tuple(sorted(d['targets'].items())) not in known]
        unique = admit_feedback(unique, feedback_records, baseline or {}, cap)
    else:
        unique = unique[:cap]
    return {**descriptors, 'descriptors':unique,
            'capacity_expansion':{'input_count':len(descriptors['descriptors']),
                'unique_seed_count':len(seeds), 'output_count':len(unique), 'seeds':evidence,
                'requires_native_whole_candidate_timing':True,
                'feedback_known_capacity_legal_filtered':filtered_known,
                'feedback_fair_before_expansion':feedback}}


def unique_complete(records, baseline_fingerprint=None):
    found = {}
    for record in records:
        fingerprint = record.get('canonical_solution_fingerprint')
        if (record.get('status') == 'complete' and record.get('physical_passed')
                and record.get('timing_passed') and fingerprint and fingerprint != baseline_fingerprint):
            found.setdefault(fingerprint, record)
    return list(found.values())


def measured_order(record, baseline):
    metrics = record.get('metrics', {})
    gains = []
    nonregression = True
    for metric in ('setup_tns_ns','setup_wns_ns'):
        b, m = baseline.get(metric), metrics.get(metric)
        if b is None or m is None:
            nonregression = False
        elif min(m, 0) < min(b, 0):
            nonregression = False
        if metric.startswith('setup'):
            gains.append((m-b)/abs(b) if b is not None and b < 0 and m is not None else 0.0)
    return (not nonregression, -max(gains), -min(gains), record.get('candidate_id',''))


def choose_placement_portfolio(records, baseline, n, baseline_fingerprint=None):
    """Alternate actual TNS/WNS leaders within nonregression priority classes.

    Early regression is a ranking signal, not a final rejection condition:
    placement estimates and final extraction can differ.
    """
    candidates = unique_complete(records, baseline_fingerprint)
    selected = []
    for regressing in (False, True):
        group = [r for r in candidates if measured_order(r, baseline)[0] == regressing]
        lanes = [sorted(group, key=lambda r:(-r['metrics'][metric], measured_order(r, baseline)))
                 for metric in ('setup_tns_ns','setup_wns_ns')]
        while any(lanes) and len(selected) < n:
            for lane in lanes:
                while lane and lane[0] in selected:
                    lane.pop(0)
                if lane and len(selected) < n:
                    selected.append(lane.pop(0))
    return selected


def next_descriptor(pending, records, baseline, *, reserve_initial_paired=True):
    """Balance available mechanism/lane work before measured donor refinements."""
    from collections import Counter
    def mechanism(desc):
        if desc.get('family') == 'path_partition':
            return 'path_partition'
        if desc.get('family') == 'joint_partition':
            return 'joint_partition'
        if desc.get('family') == 'paired_closure_exchange':
            return 'paired_closure'
        if desc.get('family') == 'geometry_reduced_bundle':
            return 'geometry_reduction'
        if desc.get('bulk_evidence', {}).get('discovery_mode') == 'direct_pin_load':
            return 'partition_load_bulk'
        if desc.get('bulk_evidence'):
            return 'endpoint_bulk'
        evidence = desc.get('path_evidence', {})
        if evidence.get('current_seed_candidate_id'):
            return 'feedback_union'
        if evidence.get('endpoint_slacks'):
            return 'native_path'
        return 'endpoint_neighborhood'
    measured = {}
    work = Counter()
    lane_work = Counter()
    for record in records:
        desc = record['descriptor']
        seed = desc.get('capacity_seed_id', record['candidate_id'])
        measured.setdefault(seed, []).append(record)
        work[mechanism(desc)] += 1
        lane_work[(mechanism(desc),desc.get('lane','wns'))] += 1
    def priority(desc):
        kind = mechanism(desc)
        history = measured.get(desc.get('capacity_seed_id', desc['candidate_id']), [])
        complete = [r for r in history if r.get('status') == 'complete']
        rank = min((measured_order(r, baseline) for r in complete), default=(True, float('inf'), float('inf'), ''))
        return (work[kind], lane_work[(kind,desc.get('lane','wns'))], len(history),
                rank if history else (), -desc.get('lane_score',0), desc['candidate_id'])
    # Joint partition arms must explore driver/receiver state classes, not
    # spend their entire small budget on same-class capacity variants.
    joint_counts = Counter()
    window_counts = Counter()
    for record in records:
        evidence = record.get('descriptor', {}).get('joint_partition_evidence')
        if evidence:
            joint_counts[(evidence['driver_moved'], evidence['receiver_subset'])] += 1
            window_counts[evidence['logical_component']] += 1
    base_priority = priority
    def priority(desc):
        evidence = desc.get('joint_partition_evidence')
        if not evidence:
            return (base_priority(desc)[0], 0, 0, base_priority(desc)[1:])
        category = (evidence['driver_moved'], evidence['receiver_subset'])
        return (base_priority(desc)[0], joint_counts[category],
                window_counts[evidence['logical_component']], base_priority(desc)[1:])
    available = pending
    if reserve_initial_paired:
        attempt = len(records) + 1
        def slot(desc):
            if desc.get('family') != 'paired_closure_exchange':
                return None
            return desc.get('paired_closure_evidence', {}).get('initial_attempt_slot')
        due = [d for d in pending if slot(d) == attempt]
        if due:
            chosen = min(due, key=lambda d:d['paired_closure_evidence']['initial_ordinal'])
            pending.remove(chosen)
            return chosen
        # Preserve generated order until the scheduled slot. With no other
        # work left, drain the existing pool instead of inventing idle attempts.
        available = [d for d in pending if slot(d) is None or slot(d) <= attempt] or pending
    chosen = min(available, key=priority)
    pending.remove(chosen)
    return chosen


def admit_feedback(descriptors, records, baseline, room):
    """Use mechanism diversity before a full pending pool truncates feedback."""
    pending = list(descriptors)
    shadow = list(records)
    admitted = []
    while pending and len(admitted) < room:
        chosen = next_descriptor(pending, shadow, baseline, reserve_initial_paired=False)
        admitted.append(chosen)
        # Private scheduling counters only; no fabricated timing observation
        # enters the invocation records or measurement ledger.
        shadow.append({'candidate_id': chosen['candidate_id'], 'descriptor': chosen,
                       'status': 'unmeasured_feedback_admission'})
    return admitted
