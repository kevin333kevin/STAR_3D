"""Design-independent representative registry for four early slots."""


def representative_registry(descriptors, slots):
    if slots < 1:
        raise ValueError('representative budget must be positive')
    ranked = sorted(enumerate(descriptors),
                    key=lambda row: (len(row[1]['targets']), row[0]))
    count = min(slots, len(ranked))
    if count <= 1:
        positions = [0] if count else []
    else:
        # Nearest equally spaced order statistics, retaining both extremes.
        positions = [(i * (len(ranked) - 1) + (count - 1) // 2) //
                     (count - 1) for i in range(count)]
    chosen = [ranked[i] for i in positions]
    return [item for _, item in chosen], {
        'rule': 'intended_move_count_equally_spaced_rank_representatives',
        'generated_count': len(descriptors), 'retained_count': count,
        'selected_original_registry_positions': [i + 1 for i, _ in chosen],
        'selected_candidate_ids': [item['candidate_id'] for _, item in chosen],
        'selected_intended_move_counts': [len(item['targets']) for _, item in chosen],
        'uses_design_name': False, 'uses_routed_metrics': False,
    }
