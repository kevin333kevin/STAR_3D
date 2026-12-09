"""Manufacturing phases in dbInst.getLocation (bbox lower-left) coordinates."""
from numbers import Integral
from .electrical.geometry_inputs import MATRICES


def integer(value):
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise ValueError('integer DBU required')
    return int(value)


def origin_grid(record):
    grid = record['origin_grid']
    step = integer(grid['step'])
    if step <= 0:
        raise ValueError('positive grid step required')
    return step, integer(grid['x_residue']) % step, integer(grid['y_residue']) % step


def on_grid(point, record):
    g, rx, ry = origin_grid(record)
    return (point[0] - rx) % g == 0 and (point[1] - ry) % g == 0


def legal_origin_phases(master, orient, g):
    """All supplied pin edges must share a translated manufacturing phase.

    Caller supplies ALL MTerm pin boxes. No cell-name or layer exceptions;
    this is not a routing-track or pin-access guarantee.
    """
    try:
        g = integer(g)
        if g <= 0: raise ValueError('positive manufacturing grid required')
        w, h = integer(master['width']), integer(master['height'])
        ox, oy = map(integer, master['origin'])
        if w <= 0 or h <= 0: raise ValueError('positive master dimensions required')
        if master.get('pin_geometry_complete') is False:
            raise ValueError('incomplete pin geometry')
        a, b, c, d = MATRICES[orient]
        # Exactly geometry_inputs.placed_pin_xy's placement-boundary transform.
        boundary = [(a*x+b*y, c*x+d*y) for x in (-ox, w-ox) for y in (-oy, h-oy)]
        xmin, ymin = min(x for x, _ in boundary), min(y for _, y in boundary)
        size = [max(x for x, _ in boundary)-xmin, max(y for _, y in boundary)-ymin]
        pins = master['pins']
        pins = list(pins.items()) if isinstance(pins, dict) else [(str(i), p) for i, p in enumerate(pins)]
        if not pins: raise ValueError('missing pins')
        rectangles, xs, ys = [], [], []
        for name, pin in pins:
            if not pin['boxes']: raise ValueError('missing pin boxes: '+name)
            for box in pin['boxes']:
                l, bot, r, top = map(integer, box)
                if l >= r or bot >= top: raise ValueError('degenerate pin rectangle')
                corners = [(a*x+b*y-xmin, c*x+d*y-ymin) for x in (l, r) for y in (bot, top)]
                rect = [min(x for x, _ in corners), min(y for _, y in corners),
                        max(x for x, _ in corners), max(y for _, y in corners)]
                rectangles.append({'pin': name, 'box': rect})
                xs.extend((-rect[0] % g, -rect[2] % g))
                ys.extend((-rect[1] % g, -rect[3] % g))
    except (KeyError, TypeError, ValueError) as exc:
        return {'status': 'unknown', 'reason': str(exc), 'origin_grid': None}
    if len(set(xs)) != 1 or len(set(ys)) != 1:
        return {'status': 'unsupported', 'reason': 'incompatible_pin_edge_phases',
                'origin_grid': None, 'oriented_size': size}
    return {'status': 'supported', 'origin_grid': {'step': g, 'x_residue': xs[0], 'y_residue': ys[0]},
            'oriented_size': size, 'transformed_pin_rectangles': rectangles,
            'pin_access_guaranteed': False}
