"""Bind reported bulk frontiers to the same current early observation."""


def observation_kwargs(options, control_scope, paths, observation_id, source_id):
    if options.get('frontier_policy')!='bidirectional_reported':
        return {}
    if observation_id!=source_id:
        raise ValueError('bulk path and endpoint observations belong to another candidate')
    return dict(observed_paths=paths,observation_id=observation_id,
        path_observation_id=source_id,endpoint_observation_id=source_id,
        control_terminals={r['instance']+'/'+r['pin'] for r in control_scope['control_terminals']})
