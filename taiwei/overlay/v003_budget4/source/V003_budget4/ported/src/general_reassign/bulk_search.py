"""Complete endpoint frontier FM descriptors for the common transaction path."""
from .bulk_core import CoverageIndex, BulkFrontierSearch, derive_frontiers
from .bulk_inputs import native_frontier_inputs
from .common import digest
from .reported_frontier import observed_frontiers
from .stage_exposure import NativeStageExposure
from .bulk_load_order import LoadStateOrder


def propose_bulk(data, endpoints, *, entry, eligible, protected, reported_endpoints, options,
                 reported_path_cells=(), initial_targets=(), observed_paths=None,
                 observation_id=None, path_observation_id=None, endpoint_observation_id=None,
                 control_terminals=(), load_index=None):
    normalized = native_frontier_inputs(data, endpoints, suffixes=entry['tier_master_suffixes'],
        eligible=eligible, protected=protected, capacity_fraction=entry['constraints']['tier_capacity'],
        reported_endpoints=reported_endpoints, reported_cells=reported_path_cells)
    frontiers, traversal = derive_frontiers(normalized['endpoint_sources'], normalized['predecessors'],
        normalized['cells'], normalized['pairs'], protected=normalized['protected'],
        max_depth=int(options['max_depth']), max_frontier_cells=int(options['max_frontier_cells']),
        max_visited_nodes=int(options['max_visited_nodes']))
    frontier_observation={'policy':'structural_control'}
    if observed_paths is not None:
        frontiers,frontier_observation=observed_frontiers(
            normalized['endpoint_rows'],frontiers,observed_paths,normalized['cells'],
            eligible=eligible,protected=protected,max_frontier_cells=int(options['max_frontier_cells']),
            max_depth=int(options['max_depth']),max_visited_nodes=int(options['max_visited_nodes']),
            observation_id=observation_id,path_observation_id=path_observation_id,
            endpoint_observation_id=endpoint_observation_id,
            masters=data['masters'],control_terminals=control_terminals)
        observed=set(frontier_observation['observed_endpoints'])
        normalized['endpoint_rows']=[{**r,'reported':r['endpoint'] in observed} for r in normalized['endpoint_rows']]
    index = CoverageIndex(normalized['endpoint_rows'], frontiers, movable=eligible,
                          max_frontier_cells=int(options['max_frontier_cells']))
    solver = BulkFrontierSearch(index, normalized['cells'], normalized['pairs'],
        adjacency=normalized['adjacency'], baseline_area=normalized['baseline_area'],
        capacity_limits=normalized['capacity_limits'], protected=normalized['protected'],
        max_bundle_cells=int(options['max_bundle_cells']), prefix_sizes=options['prefix_sizes'],
        max_fm_steps=int(options['max_fm_steps']), seed_width=int(options['seed_width']),
        max_pool_cells=int(options['max_pool_cells']), max_candidates=int(options['descriptor_cap']),
        # Convert geometric distance to microns and capacity excess to um2.
        distance_cost=1e-3 / data['dbu'], area_scale_dbu2=data['dbu'] ** 2,
        max_donors=0)
    allocation = index.allocate_representatives(int(options['representative_budget']),
                                               wns_fraction=float(options['wns_fraction']))
    wns = set(allocation['selected_indices'][:allocation['lane_counts']['wns']])
    exposure = (NativeStageExposure(observed_paths, endpoints, data,
        control_terminals=control_terminals, observation_id=observation_id,
        path_observation_id=path_observation_id, endpoint_observation_id=endpoint_observation_id)
        if observed_paths is not None and options.get('wns_stage_exposure', False) else None)
    descriptors, records, seen = [], [], set()
    load_options = options.get('direct_pin_load', {})
    load_order = (LoadStateOrder(load_index, normalized['cells'], normalized['pairs'], initial_targets)
                  if load_index is not None and load_options.get('enabled') else None)
    modes = [('coverage', None, int(options['descriptor_cap']))]
    if load_order:
        modes.append(('direct_pin_load', load_order, int(load_options['descriptor_cap'])))
    counts = {mode: 0 for mode, _, _ in modes}
    for mode, ordering, mode_cap in modes:
        if mode_cap <= 0:
            continue
        for group in index.overlap_groups(allocation['selected_indices']):
            lane = 'wns' if any(i in wns for i in group) else 'tns'
            seeds = {n for i in group for n in solver._seed_cells(i)}
            seeds = sorted(seeds, key=lambda n: (not normalized['cells'][n]['timing_supported'], -index.cell_pressure.get(n, 0), n))[:int(options['seed_width']) * 2]
            reps = [index.endpoint_names[i] for i in group if i in wns]
            group_exposure = exposure.metrics(initial_targets, initial_targets, reps) if exposure and reps else None
            active_exposure = bool(group_exposure and group_exposure['fractions'])
            rank = (lambda targets: exposure.rank(targets, initial_targets, reps)) if active_exposure else None
            states = solver.fm_pass(seeds, group, lane, initial_targets=initial_targets, state_rank=rank, state_order=ordering)
            selected = solver._selected_states(states, state_rank=rank, state_order=ordering)
            records.append({'discovery_mode':mode, 'endpoint_group_size':len(group), 'symbolic_states':len(states),
                            'selected_sizes':[len(s['targets']) for s in selected],
                            'wns_representatives':reps,
                            'stage_exposure_status':group_exposure,
                            'contains_negative_proxy_state':any(s['proxy_score'] < 0 for s in states)})
            for state in selected:
                targets = {n:normalized['pairs'][data['instances'][n]['master']] for n in state['targets']}
                key = tuple(sorted(targets.items()))
                if not targets or key in seen:
                    continue
                if not set(targets) <= set(eligible):
                    raise ValueError('bulk FM emitted a noneligible target')
                seen.add(key)
                evidence = {k:state[k] for k in ('covered_debt_ns','covered_debt_fraction','covered_endpoint_count',
                                               'unreported_covered_debt_ns','capacity_excess_dbu2','proxy_score')}
                value = {'family':'endpoint_fm', 'targets':targets, 'lane':lane,
                         'lane_score':state['covered_debt_ns'],
                         'source':'current_complete_endpoint_frontiers',
                         'rationale':'bounded add/remove FM over overlapping native endpoint frontiers; complete joint transaction required',
                         'bulk_evidence':{**evidence, 'coverage_is_not_predicted_gain':True,
                                          'capacity_compensation_pending':True, 'fixed_B_reconstruction':True}}
                if observed_paths is not None:
                    value['bulk_evidence'].update(
                        reported_covered_debt_ns=state['reported_covered_debt_ns'],
                        frontier_policy=frontier_observation['policy'],observation_candidate_id=observation_id)
                if active_exposure:
                    value['bulk_evidence']['stage_exposure'] = exposure.metrics(state['targets'], initial_targets, reps)
                if ordering:
                    value['bulk_evidence'].update(discovery_mode=mode,
                        direct_pin_load=ordering.evidence(state['targets']),
                        load_reference_candidate_id=observation_id or 'fixed_B')
                token = digest(value)
                descriptors.append({**value, 'candidate_id':'c_'+token[:20], 'descriptor_digest':token})
                counts[mode] += 1
                if counts[mode] >= mode_cap:
                    break
            if counts[mode] >= mode_cap:
                break
    return {'descriptors':descriptors, 'allocation':allocation, 'traversal':traversal,
            'graph':normalized['diagnostics'], 'groups':records,
            'discovery_mode_counts':counts,
            'direct_pin_load_order':load_order.stats() if load_order else None,
            'direct_pin_cache': {'entries':len(load_index.partition_cache), 'hits':load_index.cache_hits,
                                 'misses':load_index.cache_misses, 'counters_scope':'current_invocation'} if load_order else None,
            'frontier_observation':frontier_observation,
            'negative_endpoint_count':len(index.endpoint_names), 'full_negative_endpoint_debt_ns':index.total_debt_ns,
            'raw_symbolic_descriptors_only':True, 'native_calls':0,
            'capacity_handler':'shared indexed CapacityCompensator after emission'}
