"""Native pin geometry and same-stage path observations for a local model."""
import argparse
import json
from pathlib import Path
import re


def unhex(value):
    return bytes.fromhex(value).decode()


def read_geometry(path):
    result={'masters':{},'pins':{},'ports':{}}
    for line in Path(path).read_text().splitlines():
        f=line.split('\t')
        if f[0]=='DBU':
            result['dbu']=int(f[1])
        elif f[0]=='MASTER':
            result['masters'][unhex(f[1])]={'width':int(f[2]),'height':int(f[3]),
                'origin':list(map(int,f[4:6])),'pins':{}}
        elif f[0]=='SHAPE':
            master=result['masters'][unhex(f[1])]
            pin=master['pins'].setdefault(unhex(f[2]),{'io':f[3],'boxes':[]})
            pin['boxes'].append(list(map(int,f[4:8])))
        elif f[0]=='PIN':
            valid=f[4] in ('1','true')
            result['pins'][unhex(f[2])+'/'+unhex(f[3])]={'net':unhex(f[1]),'valid':valid,
                'xy_dbu':list(map(int,f[5:7])) if valid else None}
        elif f[0]=='PORT':
            p=result['ports'].setdefault(unhex(f[2]),{'net':unhex(f[1]),'boxes':[]})
            p['boxes'].append(list(map(int,f[3:7])))
    return result


MATRICES={'R0':(1,0,0,1),'R90':(0,-1,1,0),'R180':(-1,0,0,-1),
    'R270':(0,1,-1,0),'MX':(1,0,0,-1),'MY':(-1,0,0,1),
    'MXR90':(0,1,1,0),'MYR90':(0,-1,-1,0)}


def placed_pin_xy(master,pin,xy,orient):
    """Match dbInst setLocation/bbox and getAvgXY shape-center semantics."""
    boxes=master['pins'][pin]['boxes']
    if not boxes:
        raise ValueError('pin has no physical shapes')
    a,b,c,d=MATRICES[orient]
    ox,oy=master['origin'];w,h=master['width'],master['height']
    corners=[(x,y) for x in (-ox,w-ox) for y in (-oy,h-oy)]
    xmin=min(a*x+b*y for x,y in corners)
    ymin=min(c*x+d*y for x,y in corners)
    x=sum(q[0]+q[2] for q in boxes)/(2*len(boxes))
    y=sum(q[1]+q[3] for q in boxes)/(2*len(boxes))
    # Native getAvgXY truncates the transformed averaged coordinates to int.
    return [int(xy[0]+a*x+b*y-xmin),int(xy[1]+c*x+d*y-ymin)]


POINT=re.compile(r'\s([\^v])\s+(.+)\s+\(([^()]*)\)\s*$')
SLACK=re.compile(r'([-+\d.eE]+)\s+slack\s+\(')


def read_path_observations(path):
    current=None;data_part=False;result=[]
    with Path(path).open() as stream:
        for line in stream:
            if line.startswith('Startpoint: '):
                current={'startpoint_description':line[12:].strip(),'points':[]};data_part=True
            if current is None:
                continue
            for prefix,key in [('Endpoint: ','endpoint_description'),('Path Group: ','group'),('Path Type: ','mode')]:
                if line.startswith(prefix):current[key]=line[len(prefix):].strip()
            if 'data arrival time' in line:data_part=False
            match=SLACK.search(line)
            if match:
                current['slack_ns']=float(match[1])
                if current['points']:
                    current['endpoint']=current['points'][-1]['pin']
                    result.append(current)
                current=None
                continue
            match=POINT.search(line) if data_part else None
            if match:
                values=line[:match.start()].split()
                if len(values)<3:continue
                current['points'].append({'pin':match[2],'master':match[3],
                    'polarity':'rise' if match[1]=='^' else 'fall',
                    'slew_ns':float(values[-3]),'delay_ns':float(values[-2]),
                    'arrival_ns':float(values[-1]),
                    'load_ff':float(values[-4]) if len(values)>=5 else None})
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('input',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    args.output.write_text(json.dumps(read_geometry(args.input))+'\n')
