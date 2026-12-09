"""Order existing repair methods using mandatory geometric interactions."""
from .hbt_repair import repair as joint_repair
from .hbt_vacancy_adapter import check_repair_scope, repair as vacancy_repair
from .hbt_dispatch_policy import choose_order
from .hbt_optional_scope import point_scope_inputs, select_optional, optional_mobile
from .inventory import is_hbt


class BoundedVacancyFailure(ValueError):
    def __init__(self, details, joint_failure, dispatch_event=None):
        super().__init__('HBT local legalization failed: joint and vacancy-chain repair did not produce geometry')
        self.vacancy_repair_details = details
        self.joint_repair_failure = str(joint_failure)
        self.repair_dispatch = dispatch_event or {}
        if hasattr(joint_failure, 'point_repair_details'):
            self.point_repair_details = joint_failure.point_repair_details


def repair_order(before, after, plan, vacancy_chain, joint_options):
    default = {'order': 'joint_first', 'reason': 'legacy_default',
               'physical_infeasibility_claim': False}
    policy = vacancy_chain.get('policy')
    if policy not in {'mandatory_envelope_component_order', 'mandatory_optional_envelope_component_order'}:
        return default
    point = joint_options.get('point_fallback') or {}
    if not point.get('enabled', False):
        return {**default, 'reason': 'point_component_limit_not_enabled'}
    try:
        mandatory = {}
        for edit in plan['edits']:
            declared = edit.get('hbt')
            if not declared or declared['name'] not in after['instances']:
                continue
            name = declared['name']
            inst = after['instances'][name]
            anchor = before['instances'][name]['xy'] if name in before['instances'] else declared['xy']
            box = inst['box']
            mandatory[name] = {'anchor': anchor, 'size': [box[2]-box[0], box[3]-box[1]]}
        dbu = before['dbu']
        budget = round(joint_options.get('budget_um', 10)*dbu)
        event = choose_order(mandatory, budget=budget,
            spacing=dbu, component_limit=point.get('max_component_mobile', 64))
    except (KeyError, TypeError, ValueError):
        return {**default, 'reason': 'mandatory_geometry_unknown'}
    # The joint solver filters domains for all affected HBTs at once, even
    # when their spatial components are individually small. Bound aggregate
    # controller memory by using the existing vacancy-chain method first.
    aggregate_limit = vacancy_chain.get('aggregate_mandatory_joint_limit')
    if aggregate_limit is not None and len(mandatory) > aggregate_limit:
        return {**event, 'order': 'vacancy_first',
            'reason': 'aggregate_mandatory_exceeds_joint_host_budget',
            'mandatory_count': len(mandatory),
            'aggregate_mandatory_joint_limit': aggregate_limit,
            'component_dispatch': event,
            'physical_infeasibility_claim': False}
    # The legacy policy and existing mandatory fast result remain unchanged.
    if (policy != 'mandatory_optional_envelope_component_order' or not mandatory or
            event.get('reason') != 'no_mandatory_component_resource_exceedance'):
        return event
    try:
        hbts = {n:i for n,i in after['instances'].items() if is_hbt(i)}
        proposed = {e['hbt']['name']:e['hbt'] for e in plan['edits'] if e.get('hbt')}
        masters = after.get('masters', before['masters'])
        mobile,fixed = point_scope_inputs(before,hbts,proposed,masters)
        optional,_ = select_optional(before,hbts,mobile,fixed,die=before['die'],
            margin=dbu,spacing=dbu,budget=budget,
            limit=int(point.get('optional_pool_limit',32)),
            protected_hbts=joint_options.get('protected_hbts',()))
        mobile.update(optional_mobile(before,fixed,optional))
        augmented = choose_order(mobile,budget=budget,spacing=dbu,
            component_limit=point.get('max_component_mobile',64))
        if augmented.get('reason') == 'mandatory_geometry_unknown':
            return {**event,'reason':'optional_geometry_unknown'}
        return {**augmented,
            'reason': ('optional_augmented_component_exceeds_existing_point_limit'
                       if augmented['order']=='vacancy_first' else 'no_augmented_component_resource_exceedance'),
            'mandatory_count':len(mandatory), 'optional_count':len(optional),
            'selected_optional':optional, 'mandatory_dispatch':event,
            'pool_policy':'shared_original_point_optional_order',
            'physical_infeasibility_claim':False}
    except (KeyError,TypeError,ValueError):
        return {**event,'reason':'optional_geometry_unknown'}


def repair(before, after, plan, *, vacancy_chain=None, **joint_options):
    if not vacancy_chain or not vacancy_chain.get('enabled', False):
        return joint_repair(before, after, plan, **joint_options)
    protected = joint_options.get('protected_hbts', ())
    check_repair_scope(before, after, plan, protected)
    order = repair_order(before, after, plan, vacancy_chain, joint_options)

    def vacancy():
        try:
            limits = dict(vacancy_chain['limits'])
            if order['reason'] == 'aggregate_mandatory_exceeds_joint_host_budget':
                growth = (sum(is_hbt(i) for i in after['instances'].values())
                          - sum(is_hbt(i) for i in before['instances'].values()))
                cap = vacancy_chain.get('max_extra_slots_cap',
                                         limits['max_extra_slots'])
                limits['max_extra_slots'] = min(
                    cap, max(limits['max_extra_slots'], growth + 32))
            return vacancy_repair(before, after, plan, protected_hbts=protected,
                budget_um=joint_options.get('budget_um', 10), limits=limits)
        except ValueError as exc:
            return {'status': 'vacancy_unavailable', 'reason': str(exc)}

    if order['order'] == 'vacancy_first':
        result = vacancy()
        if result['status'] == 'assigned':
            result['repair_dispatch'] = {**order, 'fallback': False}
            return result
        event = {**order, 'fallback': True}
        if order['reason'] == 'aggregate_mandatory_exceeds_joint_host_budget':
            raise BoundedVacancyFailure(result,
                ValueError('joint solver skipped by aggregate host-memory bound'),
                event)
        try:
            joint_result = joint_repair(before, after, plan, **joint_options)
        except ValueError as joint_failure:
            raise BoundedVacancyFailure(result, joint_failure, event) from joint_failure
        joint_result['repair_dispatch'] = event
        joint_result['prior_vacancy_failure'] = result
        return joint_result
    try:
        result = joint_repair(before, after, plan, **joint_options)
    except ValueError as joint_failure:
        # The original topology/ordinary inventory remains the input. A failed
        # joint solver's partial assignment must never become the next anchor.
        result = vacancy()
        if result['status'] != 'assigned':
            raise BoundedVacancyFailure(result, joint_failure, {**order, 'fallback': True}) from joint_failure
        result['prior_joint_failure'] = str(joint_failure)
        result['repair_dispatch'] = {**order, 'fallback': True}
        return result
    result['repair_dispatch'] = {**order, 'fallback': False}
    return result
