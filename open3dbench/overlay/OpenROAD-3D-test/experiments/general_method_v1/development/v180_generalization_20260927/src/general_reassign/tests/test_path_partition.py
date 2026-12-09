import unittest
from general_reassign.path_partition import generate_path_partition_descriptors

SUFFIX={'bottom':'_bottom','upper':'_upper'}


def fixture(tiers):
    masters={f'BUF_{t}':{'pins':{'A':{'io':'INPUT'},'Z':{'io':'OUTPUT'}}}for t in SUFFIX}
    masters.update({'HBT_BOTIN':{'pins':{'BOT':{'io':'INPUT'},'TOP':{'io':'OUTPUT'}}},
                    'HBT_TOPIN':{'pins':{'TOP':{'io':'INPUT'},'BOT':{'io':'OUTPUT'}}}})
    inst={f'c{i}':{'master':f'BUF_{t}'}for i,t in enumerate(tiers)}
    data={'instances':inst,'masters':masters,'nets':{},'hbt_pins':{}}
    def p(name,pin,io,kind='I'):return {'name':name,'pin':pin,'io':io,'kind':kind}
    def net(name,pins):data['nets'][name]={'sigtype':'SIGNAL','pins':pins}
    net('input',[p('in','in','INPUT','B'),p('c0','A','INPUT')])
    for i in range(len(tiers)-1):
        if tiers[i]==tiers[i+1]:net(f'n{i}',[p(f'c{i}','Z','OUTPUT'),p(f'c{i+1}','A','INPUT')])
        else:
            h=f'h{i}';hm='HBT_BOTIN' if tiers[i]=='bottom' else 'HBT_TOPIN';inst[h]={'master':hm}
            hin='BOT' if tiers[i]=='bottom' else 'TOP';hout='TOP' if hin=='BOT' else 'BOT'
            n,f=f'n{i}',f'f{i}'
            net(n,[p(f'c{i}','Z','OUTPUT'),p(h,hin,'INPUT')]);net(f,[p(h,hout,'OUTPUT'),p(f'c{i+1}','A','INPUT')])
            data['hbt_pins'][h]={hin:{'net':n},hout:{'net':f}}
    net('output',[p(f'c{len(tiers)-1}','Z','OUTPUT'),p('out','out','OUTPUT','B')])
    def a(n,pin,delay):return {'instance':n,'master':inst[n]['master'],'pin_name':n+'/'+pin,'delay_ns':delay}
    arcs=[{'instance':None,'master':'in','pin_name':'in','delay_ns':0.}]
    for i,t in enumerate(tiers):
        if i and tiers[i-1]!=t:
            h=f'h{i-1}';hin='BOT' if tiers[i-1]=='bottom' else 'TOP';hout='TOP' if hin=='BOT' else 'BOT'
            arcs.extend([a(h,hin,.001),a(h,hout,0.)])
        arcs.extend([a(f'c{i}','A',.001),a(f'c{i}','Z',.1+i*.001)])
    arcs.append({'instance':None,'master':'out','pin_name':'out','delay_ns':.001})
    path={'mode':'max','endpoint':'out','slack_ns':-.5,'arcs':arcs}
    return data,[path]


class PathPartitionTests(unittest.TestCase):
    def generate(self,tiers,eligible=None,lengths=(8,)):
        data,paths=fixture(tiers)
        eligible=set(eligible) if eligible is not None else {f'c{i}'for i in range(len(tiers))}
        rows=generate_path_partition_descriptors(data,paths,{'out':-.5},eligible,SUFFIX,{'segment_lengths':lengths})
        return data,rows

    def test_alternating_maps_are_not_contiguous_all_flip(self):
        _,rows=self.generate(['bottom']*8)
        maps={tuple(sorted(r['targets']))for r in rows}
        self.assertEqual(maps,{('c0','c2','c4','c6'),('c1','c3','c5','c7')})
        old={tuple(f'c{i}'for i in range(start,start+length))for length in range(1,9)for start in range(9-length)}
        self.assertTrue(maps.isdisjoint(old))
        for r in rows:
            e=r['path_partition_evidence'];self.assertEqual(e['new_cross_tier_path_edges'],7)
            self.assertFalse(e['equivalent_to_contiguous_all_flip'])
            self.assertTrue(e['complete_native_transaction_required'])

    def test_existing_alternation_deduplicates_noop_and_retains_relative_patterns(self):
        data,rows=self.generate(['bottom','upper']*4)
        self.assertEqual(len(rows),3)
        self.assertTrue(any(r['path_partition_evidence']['pattern']=='relative_parity_flip'for r in rows))
        self.assertEqual(len({tuple(sorted(r['targets'].items()))for r in rows}),3)
        for r in rows:
            self.assertTrue(r['targets'])
            self.assertTrue(all(m!=data['instances'][n]['master']for n,m in r['targets'].items()))

    def test_protected_breaks_run_and_controls_do_not_become_data(self):
        data,paths=fixture(['bottom']*8)
        data['instances']['c3']['dont_touch']=True
        rows=generate_path_partition_descriptors(data,paths,{'out':-.5},set(data['instances']),SUFFIX,{'segment_lengths':[4]})
        self.assertTrue(rows)
        for r in rows:self.assertEqual(r['path_partition_evidence']['segment_cells'],['c4','c5','c6','c7'])
        self.assertEqual(generate_path_partition_descriptors(data,paths,{'out':-.5},set(data['instances']),SUFFIX,
            {'segment_lengths':[4]},control_terminals={'out'}),[])

    def test_length_budgets_and_missing_native_roles(self):
        data,paths=fixture(['bottom']*16)
        rows=generate_path_partition_descriptors(data,paths,{'out':-.5},set(data['instances']),SUFFIX,
            {'segment_lengths':[4,8,16],'segment_cap':3,'descriptor_cap':3})
        self.assertEqual(len(rows),3)
        self.assertEqual({r['path_partition_evidence']['segment_size']for r in rows},{4,8,16})
        del data['masters']['BUF_bottom']['pins']['Z']
        self.assertEqual(generate_path_partition_descriptors(data,paths,{'out':-.5},set(data['instances']),SUFFIX,
            {'segment_lengths':[4]}),[])

if __name__=='__main__':unittest.main()
