"""Row/site validation from exported OpenDB master and site symmetries."""
from functools import lru_cache
from .inventory import is_hbt

# OpenDB dbTransform.cpp applies mirror first, then rotation for M*R90.
MATRICES = {'R0':(1,0,0,1),'R90':(0,-1,1,0),'R180':(-1,0,0,-1),
            'R270':(0,1,-1,0),'MX':(1,0,0,-1),'MY':(-1,0,0,1),
            'MXR90':(0,1,1,0),'MYR90':(0,-1,-1,0)}
ALIASES={'N':'R0','S':'R180','E':'R270','W':'R90','FS':'MX','FN':'MY','FE':'MYR90','FW':'MXR90'}

def canonical(orient):
    return ALIASES.get(orient,orient)

def _multiply(a,b):
    return (a[0]*b[0]+a[1]*b[2],a[0]*b[1]+a[1]*b[3],
            a[2]*b[0]+a[3]*b[2],a[2]*b[1]+a[3]*b[3])

@lru_cache(maxsize=128)
def _group(base,sx,sy,sr90):
    if base not in MATRICES:return frozenset()
    generators=[MATRICES[k] for k,enabled in [('MX',sx),('MY',sy),('R90',sr90)] if enabled]
    found={MATRICES[base]};pending=list(found)
    while pending:
        current=pending.pop()
        for generator in generators:
            value=_multiply(current,generator)
            if value not in found:found.add(value);pending.append(value)
    return frozenset(k for k,v in MATRICES.items() if v in found)

def orientations(master,row):
    def group(record,base):
        return _group(canonical(base),bool(record.get('symmetry_x')),bool(record.get('symmetry_y')),bool(record.get('symmetry_r90')))
    return group(master,'R0') & group(row,row.get('orient','R0'))

def dimensions(master,orient):
    matrix=MATRICES.get(canonical(orient))
    if matrix is None:return None
    w,h=master.get('width'),master.get('height')
    if not w or not h:return None
    return (w,h) if matrix[0] else (h,w)

def choose_orientation(master,row,original,allow_reorientation=False):
    allowed=orientations(master,row);old=canonical(original)
    if old in allowed:return original
    if not allow_reorientation or not allowed:return None
    # Alternate standard rows require the vertical reflection. Preserve the
    # horizontal reflection when possible; otherwise use a legal site member.
    flipped={'R0':'MX','MX':'R0','MY':'R180','R180':'MY'}.get(old)
    if flipped in allowed:return flipped
    base=canonical(row.get('orient','R0'))
    return base if base in allowed else sorted(allowed)[0]

def fits(instance,master,row):
    box=instance['box'];pitch=int(row.get('spacing',0))
    return bool(pitch>0 and master.get('site')==row.get('site')
        and box[1]==row['box'][1] and box[3]<=row['box'][3]
        and box[0]>=row['box'][0] and box[2]<=row['box'][2]
        and (box[0]-row.get('origin',row['box'][:2])[0])%pitch==0
        and canonical(instance['orient']) in orientations(master,row))

def audit(data):
    by_y={}
    for row in data.get('rows',[]):by_y.setdefault(row['box'][1],[]).append(row)
    errors=[];checked=0
    for name,instance in data['instances'].items():
        if is_hbt(instance):continue
        master=data['masters'].get(instance['master'],{})
        size=dimensions(master,instance['orient']);xy=instance['xy'];box=instance['box']
        if size is None or box!=[xy[0],xy[1],xy[0]+size[0],xy[1]+size[1]]:
            errors.append('ordinary bbox/master/orientation mismatch: '+name)
        if instance.get('block') or instance.get('type')=='BLOCK':continue
        checked+=1
        if not any(fits(instance,master,row) for row in by_y.get(box[1],())):
            errors.append('ordinary row/site/orientation violation: '+name)
    return {'passed':not errors,'checked_ordinary_cells':checked,'errors':errors}
