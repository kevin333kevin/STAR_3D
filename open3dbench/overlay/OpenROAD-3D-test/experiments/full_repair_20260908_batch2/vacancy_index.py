"""Exact candidate-list acceleration for physical.vacancy_candidates.

The index owns no placement policy and never changes ``data``. Rows and master
metadata must remain constant. After changing any instance's box/master, call
``update(name)``; use ``invalidate()`` after changing rows/master metadata.
Candidate edges, lattice arithmetic, orientation choice and sorted output are
identical to the original function. HBTs are excluded using the caller's policy.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
import math


class VacancyIndex:
    def __init__(self, data, *, tier, is_hbt, legal_orientations):
        self.data = data
        self.tier = tier
        self.is_hbt = is_hbt
        self.legal_orientations = legal_orientations
        self.stats = defaultdict(int)
        self.invalidate()

    def invalidate(self):
        """Rebuild all spatial state after an arbitrary data/metadata edit."""
        heights = [r['height'] for r in self.data['row_details'] if r['height'] > 0]
        self._bin_height = min(heights) if heights else max(
            [1] + [abs(v['box'][3] - v['box'][1])
                   for v in self.data['instances'].values()])
        self._bins = defaultdict(set)
        self._instances = {}
        self._bands = {}
        self._results = {}
        self._result_bands = {}
        self._dependents = defaultdict(set)
        self._name_results = defaultdict(set)
        for name in self.data['instances']:
            self._insert(name)
        self.stats['rebuilds'] += 1

    def _bin_range(self, low, high):
        first = low // self._bin_height
        last = max(first, (high - 1) // self._bin_height)
        return range(first, last + 1)

    def _insert(self, name):
        value = self.data['instances'].get(name)
        if value is None or self.is_hbt(value):
            return
        side = self.tier(value['master'])
        box = tuple(value['box'])
        self._instances[name] = (side, box)
        for bucket in self._bin_range(box[1], box[3]):
            self._bins[side, bucket].add(name)

    def _drop_result(self, key):
        self._results.pop(key, None)
        for band in self._result_bands.pop(key, ()):
            self._dependents[band].discard(key)
        self._name_results[key[0]].discard(key)

    def update(self, name):
        """Notify after moving/resizing/inserting/deleting one data instance.

        Old boxes are copied by the index, so in-place edits of data are safe.
        Only affected vertical bands and dependent query results are evicted.
        Orientation/status-only edits may also call this method safely.
        """
        affected = []
        old = self._instances.pop(name, None)
        if old is not None:
            side, box = old
            affected.append(old)
            for bucket in self._bin_range(box[1], box[3]):
                members = self._bins[side, bucket]
                members.discard(name)
                if not members:
                    del self._bins[side, bucket]
        self._insert(name)
        if name in self._instances:
            affected.append(self._instances[name])
        invalid_bands = [
            key for key in self._bands
            if any(key[0] == side and box[1] < key[1] + key[2]
                   and box[3] > key[1] for side, box in affected)
        ]
        invalid_results = set(self._name_results.get(name, ()))
        for band in invalid_bands:
            invalid_results.update(self._dependents.get(band, ()))
        for key in invalid_results:
            self._drop_result(key)
        for band in invalid_bands:
            del self._bands[band]
            self._dependents.pop(band, None)
        self.stats['updates'] += 1
        self.stats['invalidated_bands'] += len(invalid_bands)
        self.stats['invalidated_results'] += len(invalid_results)

    def _band(self, side, y, height):
        key = (side, y, height)
        if key not in self._bands:
            names = set()
            for bucket in self._bin_range(y, y + height):
                names.update(self._bins.get((side, bucket), ()))
            # Preserve the old strict vertical overlap test, including macros
            # and fixed cells; only the ordering used for collision queries is new.
            boxes = [(self._instances[n][1], n) for n in names
                     if self._instances[n][1][1] < y + height
                     and self._instances[n][1][3] > y]
            boxes.sort(key=lambda pair: (pair[0][0], pair[1]))
            self._bands[key] = boxes
            self.stats['band_builds'] += 1
        return key, self._bands[key]

    def candidates(self, name, budget, anchors=None):
        """Return exactly the original sorted list of (distance,x,y,orient)."""
        value = self.data['instances'][name]
        master = self.data['master_details'][value['master']]
        x0, y0 = anchors[name] if anchors else value['box'][:2]
        key = (name, value['master'], budget, x0, y0)
        self.stats['queries'] += 1
        if key in self._results:
            self.stats['result_hits'] += 1
            return list(self._results[key])
        width, height = master['width'], master['height']
        side = self.tier(value['master'])
        candidates = set()
        dependencies = set()
        for row in self.data['row_details']:
            y = row['box'][1]
            dy = abs(y - y0)
            if row['site'] != master['site'] or row['height'] < height or dy > budget:
                continue
            allowed = self.legal_orientations(master, row)
            if not allowed:
                continue
            orient = row['orient'] if row['orient'] in allowed else sorted(allowed)[0]
            lo = max(row['box'][0], x0 - budget + dy)
            hi = min(row['box'][2] - width, x0 + budget - dy)
            pitch, origin = row['spacing'], row['xy'][0]
            band, occupants = self._band(side, y, height)
            dependencies.add(band)
            blockers = [box for box, other in occupants if other != name]
            points = {lo, hi, x0}
            starts = []
            prefix_right = []
            rightmost = -math.inf
            for box in blockers:
                points |= {box[0] - width, box[2]}
                starts.append(box[0])
                rightmost = max(rightmost, box[2])
                prefix_right.append(rightmost)
            for edge in points:
                # Keep floating division/floor/ceil identical to the reference.
                for site in (math.floor((edge - origin) / pitch),
                             math.ceil((edge - origin) / pitch)):
                    x = origin + site * pitch
                    if x < lo or x > hi:
                        continue
                    count = bisect_left(starts, x + width)
                    # Any rectangle with left < candidate.right and
                    # right > candidate.left is a strict overlap. Prefix-max
                    # also handles nested/multi-row macro intervals correctly.
                    if count == 0 or prefix_right[count - 1] <= x:
                        candidates.add((abs(x - x0) + dy, x, y, orient))
        result = tuple(sorted(candidates))
        self._results[key] = result
        self._result_bands[key] = dependencies
        self._name_results[name].add(key)
        for band in dependencies:
            self._dependents[band].add(key)
        return list(result)
