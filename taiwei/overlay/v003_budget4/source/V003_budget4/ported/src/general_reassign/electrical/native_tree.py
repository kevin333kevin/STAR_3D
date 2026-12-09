"""Native STT geometry with complete pin caps and shared-tree Elmore delays."""
from collections import defaultdict
from pathlib import Path
import subprocess


def connected_coordinate_groups(branches):
    """Equal locations may merge only through actual zero-length branches."""
    parent=list(range(len(branches)))
    def find(i):
        while parent[i]!=i:
            parent[i]=parent[parent[i]]
            i=parent[i]
        return i
    for i,(x,y,n) in enumerate(branches):
        if [x,y]==branches[n][:2]:
            parent[find(i)]=find(n)
    groups={}
    for i,(x,y,_) in enumerate(branches):
        point=(x,y);group=find(i)
        if point in groups and groups[point]!=group:
            # Coordinate-only pin observations cannot locate a pin among
            # electrically distinct native nodes at the same position.
            from .boundary_delta import Unsupported
            raise Unsupported('equal-coordinate native nodes are not zero-edge connected')
        groups[point]=group
    return groups


class NativeTree:
    def __init__(self, dbu, executable=None):
        self.dbu = dbu
        self.process = subprocess.Popen([str(executable or Path(__file__).with_name('tree_server'))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.cache = {}
        self.tree_calls = 0
        self.flute_fallbacks = 0

    def close(self):
        try:
            self.process.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        finally:
            self.process.wait()
            self.process.stdout.close()

    def point(self, xy):
        return tuple(round(v*self.dbu) for v in xy)

    def topology(self, root, sinks):
        points = sorted([root]+list(sinks))
        key = (root, tuple(points))
        if key in self.cache:
            return self.cache[key]
        words = [len(points), points.index(root)]
        for point in points:
            words.extend(point)
        self.process.stdin.write(' '.join(map(str,words))+'\n')
        self.process.stdin.flush()
        response = self.process.stdout.readline()
        if not response:
            raise RuntimeError('native tree helper terminated')
        values = list(map(int,response.split()))
        count, fallback = values[:2]
        if len(values) != 2+3*count:
            raise RuntimeError('invalid native tree response')
        branches = [values[i:i+3] for i in range(2,len(values),3)]
        connected_coordinate_groups(branches)
        graph = defaultdict(dict)
        for x,y,n in branches:
            p = (x,y)
            q = tuple(branches[n][:2])
            if p != q:
                distance = (abs(p[0]-q[0])+abs(p[1]-q[1]))/self.dbu
                graph[p][q] = distance
                graph[q][p] = distance
        parents = {root: None}
        order = [root]
        for p in order:
            for q in graph[p]:
                if q == parents[p]:
                    continue
                if q in parents:
                    raise ValueError('native tree contains a cycle after coincident points merge')
                parents[q] = p
                order.append(q)
        if any(p not in parents for p in points):
            raise ValueError('native tree does not reach a receiver')
        children = defaultdict(list)
        for q,p in parents.items():
            if p is not None:
                children[p].append((q,graph[p][q]))
        result = (order,children)
        self.cache[key] = result
        self.tree_calls += 1
        self.flute_fallbacks += fallback
        return result

    def __call__(self, root, sinks, rc):
        root = self.point(root)
        sinks = [(pin,self.point(xy),cap) for pin,xy,cap in sinks]
        if len({pin for pin,_,_ in sinks}) != len(sinks):
            raise ValueError('duplicate receiver pin')
        if not sinks:
            return {'load_ff':0.,'wire_length_um':0.,'receiver_delay_ns':{}}
        order,children = self.topology(root,[xy for _,xy,_ in sinks])
        local = defaultdict(float)
        for _,xy,cap in sinks:
            local[xy] += cap
        c = rc['capacitance_ff_um']
        r = rc['resistance_kohm_um']
        downstream = {}
        length = 0.
        for p in reversed(order):
            downstream[p] = local[p]+sum(downstream[q]+distance*c for q,distance in children[p])
            length += sum(distance for _,distance in children[p])
        delay = {root:0.}
        for p in order:
            for q,distance in children[p]:
                delay[q] = delay[p]+distance*r*(downstream[q]+distance*c/2)*1e-3
        return {'load_ff':downstream[root], 'wire_length_um':length,
            'receiver_delay_ns':{pin:delay[xy] for pin,xy,_ in sinks}}
