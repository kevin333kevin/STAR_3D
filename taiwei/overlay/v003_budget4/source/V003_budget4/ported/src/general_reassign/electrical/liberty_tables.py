"""Small Liberty NLDM reader: explicit units, arc selection, bilinear LUT lookup.

Supports scalar and 1-D/2-D NLDM, not CCS/ECSM or statistical timing. Unhandled
table axes and ambiguous conditional arcs fail explicitly. This is not OpenSTA.
"""
from dataclasses import dataclass, field
from pathlib import Path
import bisect
import re


@dataclass
class Group:
    name: str
    args: tuple = ()
    attrs: dict = field(default_factory=dict)
    groups: list = field(default_factory=list)

    def children(self, name):
        return [g for g in self.groups if g.name == name]


TOKEN = re.compile(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|[{}():;,]|[^\s{}():;,]+', re.S)


def parse(text):
    tokens = [m.group() for m in TOKEN.finditer(text.replace('\\\n', ' '))
              if not m.group().startswith(('/*', '//'))]
    pos = 0

    def atom(t):
        return t[1:-1].replace('\\"', '"') if t.startswith('"') else t

    def args_until(end):
        nonlocal pos
        out = []
        while tokens[pos] != end:
            if tokens[pos] != ',': out.append(atom(tokens[pos]))
            pos += 1
        pos += 1
        return tuple(out)

    def body(group, close=False):
        nonlocal pos
        while pos < len(tokens):
            name = tokens[pos]; pos += 1
            if name == '}':
                if not close: raise ValueError('unexpected Liberty closing brace')
                return group
            if name == ';': continue
            op = tokens[pos]; pos += 1
            if op == ':':
                vals = args_until(';')
                group.attrs[name] = vals[0] if len(vals)==1 else vals
            elif op == '(':
                args = args_until(')')
                op = tokens[pos]; pos += 1
                if op == '{': group.groups.append(body(Group(name,args),True))
                elif op == ';': group.attrs[name] = args
                elif op == '}' and name in {'values','index_1','index_2','index_3'}:
                    # The frozen fakeram libraries omit the terminal semicolon
                    # on several final values(...) statements; preserve that
                    # supported syntax without consuming the group close.
                    group.attrs[name]=args;pos-=1
                else: raise ValueError(f'unsupported Liberty statement {name} {op}')
            else:
                raise ValueError(f'unsupported Liberty syntax {name} {op}')
        if close: raise ValueError('unterminated Liberty group')
        return group
    return body(Group('root'))


def numbers(values):
    if isinstance(values, str): values=(values,)
    return tuple(float(n) for v in values for n in re.split(r'[,\s]+',v.strip()) if n)


def unit_scale(unit, kind):
    if isinstance(unit, tuple):
        factor, symbol = float(unit[0]), unit[1]
    else:
        m=re.fullmatch(r'\s*([\d.eE+-]+)\s*([a-z]+)\s*',unit)
        if not m: raise ValueError(f'invalid {kind} unit {unit}')
        factor,symbol=float(m[1]),m[2]
    scales={'time':{'s':1e9,'ms':1e6,'us':1e3,'ns':1.,'ps':1e-3,'fs':1e-6},
            'cap':{'f':1e15,'mf':1e12,'uf':1e9,'nf':1e6,'pf':1e3,'ff':1.}}
    if symbol not in scales[kind]: raise ValueError(f'unsupported {kind} unit {symbol}')
    return factor*scales[kind][symbol]


def interval(axis, x):
    if not axis or any(a>=b for a,b in zip(axis,axis[1:])):
        raise ValueError('table index must be nonempty and strictly increasing')
    if len(axis)==1: return 0,0,0.,x!=axis[0]
    i=max(0,min(len(axis)-2,bisect.bisect_right(axis,x)-1))
    return i,i+1,(x-axis[i])/(axis[i+1]-axis[i]),not axis[0]<=x<=axis[-1]


_PARSED_LIBRARY_CACHE = {}


class Library:
    def __init__(self, path):
        p = Path(path).resolve()
        st = p.stat()
        key = (str(p), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        self.path = str(p)
        cached = _PARSED_LIBRARY_CACHE.get(key)
        if cached is not None:
            self.__dict__.update(cached)
            return
        data=p.read_bytes()
        roots=parse(data.decode()).children('library')
        if len(roots)!=1:raise ValueError('expected one Liberty library')
        self.root=roots[0]
        self.time_ns=unit_scale(self.root.attrs['time_unit'],'time')
        self.cap_ff=unit_scale(self.root.attrs['capacitive_load_unit'],'cap')
        self.templates={g.args[0]:g for g in self.root.children('lu_table_template')}
        self.cells={g.args[0]:g for g in self.root.children('cell')}
        _PARSED_LIBRARY_CACHE[key] = dict(self.__dict__)

    def pin(self, cell, pin):
        found=[p for p in self.cells[cell].children('pin') if p.args==(pin,)]
        if len(found)!=1:raise ValueError(f'pin unavailable/ambiguous {cell}/{pin}')
        return found[0]

    def input_cap_ff(self, cell, pin, transition=None):
        p=self.pin(cell,pin)
        if p.attrs.get('direction')!='input':raise ValueError('capacitance query requires input pin')
        key=(transition+'_capacitance') if transition else 'capacitance'
        if key not in p.attrs:key='capacitance'
        return float(p.attrs[key])*self.cap_ff

    def timing_arc(self, cell, input_pin, output_pin, when=None, timing_type=None):
        found=[]
        for arc in self.pin(cell,output_pin).children('timing'):
            if input_pin not in str(arc.attrs.get('related_pin','')).split():continue
            if arc.attrs.get('when')!=when:continue
            if timing_type is not None and arc.attrs.get('timing_type','combinational')!=timing_type:continue
            if not arc.children('cell_rise') and not arc.children('cell_fall'):continue
            found.append(arc)
        if len(found)!=1:raise ValueError(f'arc unavailable/ambiguous {cell} {input_pin}->{output_pin}; select when/type explicitly')
        return found[0]

    def lookup(self, table, slew_ns, load_ff):
        template=self.templates.get(table.args[0]) if table.args else None
        axes=[];outside=False
        for i in (1,2):
            var=template.attrs.get(f'variable_{i}') if template else None
            raw=table.attrs.get(f'index_{i}',template.attrs.get(f'index_{i}') if template else None)
            if raw is None:continue
            if var=='input_net_transition':x=slew_ns/self.time_ns
            elif var=='total_output_net_capacitance':x=load_ff/self.cap_ff
            else:raise ValueError(f'unsupported NLDM axis {var}')
            axes.append(interval(numbers(raw),x))
        vals=numbers(table.attrs['values'])
        if not axes:
            if len(vals)!=1:raise ValueError('non-scalar table without supported indices')
            return vals[0]*self.time_ns,False
        index1=numbers(table.attrs.get('index_1',template.attrs.get('index_1')))
        index2=numbers(table.attrs.get('index_2',template.attrs.get('index_2'))) if len(axes)==2 else (0.,)
        if len(vals)!=len(index1)*len(index2):raise ValueError('LUT dimensions mismatch')
        i,j,t,o=axes[0];outside|=o
        if len(axes)==1:value=vals[i]+t*(vals[j]-vals[i])
        else:
            k,l,u,o=axes[1];outside|=o
            width=len(index2)
            a=vals[i*width+k]+u*(vals[i*width+l]-vals[i*width+k])
            b=vals[j*width+k]+u*(vals[j*width+l]-vals[j*width+k])
            value=a+t*(b-a)
        # Linear boundary-pair extrapolation is reported, never silently clamped.
        return value*self.time_ns,outside

    def evaluate(self, cell, input_pin, output_pin, slew_ns, load_ff,
                 output_transition='rise', when=None, timing_type=None):
        if output_transition not in ('rise','fall'):raise ValueError('invalid transition')
        arc=self.timing_arc(cell,input_pin,output_pin,when,timing_type)
        delay=arc.children('cell_'+output_transition)
        slew=arc.children(output_transition+'_transition')
        if len(delay)!=1 or len(slew)!=1:raise ValueError('missing NLDM delay/transition tables')
        d,de=self.lookup(delay[0],slew_ns,load_ff)
        s,se=self.lookup(slew[0],slew_ns,load_ff)
        return dict(delay_ns=d,output_slew_ns=s,extrapolated=de or se,
                    timing_sense=arc.attrs.get('timing_sense'),
                    output_transition=output_transition,
                    time_unit_ns=self.time_ns,cap_unit_ff=self.cap_ff)
