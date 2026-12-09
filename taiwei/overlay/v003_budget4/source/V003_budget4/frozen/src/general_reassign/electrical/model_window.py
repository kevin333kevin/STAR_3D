from ..search_policy import next_descriptor


def compose_window(nominal, alternatives, records, baseline, window_size):
    """Reuse scheduling with private counts for this model window only.

    This changes which descriptors receive existing model opportunities.
    Shadow entries are never returned as measurements or written to ledgers.
    Real completed observations still determine refinement priorities.
    """
    window = [nominal]
    pending = list(alternatives)
    shadow = list(records)
    while pending and len(window) < window_size:
        selected = window[-1]
        shadow.append({'candidate_id': selected['candidate_id'], 'descriptor': selected,
                       'status': 'unmeasured_model_window_admission'})
        window.append(next_descriptor(pending, shadow, baseline or {},
                                      reserve_initial_paired=False))
    return window
