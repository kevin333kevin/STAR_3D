"""Bind HBT manufacturing phases to the current native B technology."""
from .inventory import is_hbt


def instance_grids(data, instances, *, required=False):
    from .hbt_grid import legal_origin_phases
    g = data.get('manufacturing_grid_dbu')
    if g is None:
        if required:
            raise ValueError('missing actual B manufacturing grid for HBT point repair')
        return {}
    cache, grids = {}, {}
    for name, inst in instances.items():
        if not is_hbt(inst):
            continue
        key = (inst['master'], inst['orient'])
        if key not in cache:
            value = legal_origin_phases(data['masters'][key[0]], key[1], g)
            if value.get('origin_grid') is None:
                raise ValueError('HBT manufacturing phase unavailable: '+str(value))
            cache[key] = value['origin_grid']
        grids[name] = cache[key]
    return grids


def snap_neighbors(points, grid):
    """Generate both neighboring phase points BEFORE legality/domain pruning."""
    g, rx, ry = grid['step'], grid['x_residue'], grid['y_residue']
    result = set()
    for x, y in points:
        lx = rx + ((x-rx)//g)*g
        ly = ry + ((y-ry)//g)*g
        xs = (lx,) if lx == x else (lx, lx+g)
        ys = (ly,) if ly == y else (ly, ly+g)
        result.update((px, py) for px in xs for py in ys)
    return result


def phase_errors(before, after):
    from .hbt_grid import on_grid
    try:
        grids = instance_grids(before, after['instances'])
    except (KeyError, TypeError, ValueError) as exc:
        return ['HBT manufacturing phase check unavailable: '+str(exc)]
    return ['HBT pin-edge manufacturing grid violation: '+name
        for name, grid in grids.items()
        if not on_grid(after['instances'][name]['xy'], {'origin_grid': grid})]
