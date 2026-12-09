"""Immediate CSV publication; missing/invalid measurements never become zero."""
from __future__ import annotations
import csv
import io
import math
from pathlib import Path
import threading
import runtime as r

EPS = 1e-6
LOCK = threading.RLock()
METRICS = ('max_tns_ns', 'max_wns_ns', 'min_tns_ns', 'min_wns_ns',
           'max_worst_slack_ns', 'min_worst_slack_ns', 'power_total_w', 'design_area_um2')


def timing_gate(before, after, strict=False):
    required = ('max_tns_ns', 'max_wns_ns', 'min_tns_ns', 'min_wns_ns')
    if any(k not in m or not math.isfinite(m[k]) for m in (before, after) for k in required):
        return {'passed': False, 'reason': 'missing_or_nonfinite_timing'}
    delta = {k: after[k] - before[k] for k in required}
    setup_ok = all(delta[k] >= -EPS for k in required[:2])
    improved = any(delta[k] > EPS for k in required[:2])
    hold_ok = all(delta[k] >= -EPS for k in required[2:])
    for k in required[2:]:
        if before[k] >= -EPS and after[k] < -EPS:
            hold_ok = False
    return {'passed': setup_ok and hold_ok and (improved or not strict),
            'setup_nonregression': setup_ok, 'setup_improved': improved,
            'hold_nonregression': hold_ok, 'delta_ns': delta,
            'reason': '' if setup_ok and hold_ok else 'setup_or_hold_regression'}


def write_csv(path, rows, fields):
    f = io.StringIO()
    writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    writer.writerows(rows)
    target = Path(path)
    tmp = target.with_suffix('.csv.tmp')
    tmp.write_text(f.getvalue())
    tmp.replace(target)


class Ledger:
    def __init__(self, dest, designs):
        self.dest = Path(dest)
        self.rows = {(d, b): {'design': d, 'branch': b, 'status': 'pending'}
                     for d in designs for b in ('A', 'B')}
        self.publish()

    def update(self, design, branch, **values):
        with LOCK:
            self.rows[design, branch].update(values)
            self.publish()

    def publish(self):
        rows = list(self.rows.values())
        fields = ['design', 'branch', 'status', 'legal', *METRICS,
                  'hbt_moved', 'hbt_total_displacement_um', 'resized_cells',
                  'pin_swap_operations', 'native_resize_operations', 'inserted_cells', 'inserted_buffers', 'cloned_gates', 'removed_buffers', 'rewired_nets',
                  'moved_cells', 'total_displacement_um', 'stage_movement_total_um', 'shared_seed_orientation_fixes', 'reason', 'evidence']
        write_csv(self.dest/'results.csv', rows, fields)
        comparisons = []
        for d in dict.fromkeys(x['design'] for x in rows):
            a, b = self.rows[d, 'A'], self.rows[d, 'B']
            row = {'design': d, 'A_status': a['status'], 'B_status': b['status'],
                   'stronger_baseline': False, 'reason': b.get('reason', '')}
            for k in METRICS:
                row['A_'+k], row['B_'+k] = a.get(k), b.get(k)
                if k in a and k in b:
                    row['B_minus_A_'+k] = b[k]-a[k]
            if all(k in m for k in METRICS for m in (a,b)):
                gate = timing_gate(a,b,strict=True)
                row['stronger_baseline'] = bool(a.get('legal') and b.get('legal') and gate['passed'])
                row['reason'] = row['reason'] or gate['reason'] or ('setup_ceiling_or_no_improvement' if not gate['setup_improved'] else '')
                for key, col in [('max_tns_ns','tns_violation_reduction_percent'),
                                 ('max_wns_ns','wns_violation_reduction_percent'),
                                 ('power_total_w','power_reduction_percent'),
                                 ('design_area_um2','area_reduction_percent')]:
                    if a[key] != 0:
                        row[col] = (b[key]-a[key])/abs(a[key])*100 * (-1 if key in ('power_total_w','design_area_um2') else 1)
            comparisons.append(row)
        fields = ['design','A_status','B_status']
        fields += [prefix+k for k in METRICS for prefix in ('A_', 'B_', 'B_minus_A_')]
        fields += ['tns_violation_reduction_percent','wns_violation_reduction_percent',
                   'power_reduction_percent','area_reduction_percent','stronger_baseline','reason']
        write_csv(self.dest/'comparison.csv', comparisons, fields)
        r.write_json(self.dest/'live_status.json', rows)
        if self.dest != r.SHARED_RESULTS:
            prior = __import__('json').loads((r.FIRST_RUN/'live_status.json').read_text())
            shared = object.__new__(Ledger)
            shared.dest = r.SHARED_RESULTS
            shared.rows = {(row['design'],row['branch']):row for row in prior}
            shared.rows.update(self.rows)
            shared.publish()



def publish_first_batch():
    """Seed the single shared CSV with the completed first batch."""
    rows = __import__('json').loads((r.FIRST_RUN/'live_status.json').read_text())
    ledger = object.__new__(Ledger)
    ledger.dest = r.SHARED_RESULTS
    ledger.rows = {(row['design'],row['branch']):row for row in rows}
    ledger.publish()
