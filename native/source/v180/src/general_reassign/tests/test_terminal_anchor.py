import copy
import unittest
from general_reassign.terminal_anchor import optimal_box,first_anchor
from general_reassign.electrical.geometry_inputs import placed_pin_xy

S={'bottom':'_lo','upper':'_hi'}

def fixture():
    def model(pin,io,box,w=10,h=4):return dict(width=w,height=h,origin=[0,0],pins={pin:dict(io=io,boxes=[box])})
    masters={'d_lo':model('Y','OUTPUT',[1,1,3,3]),'d_hi':model('Y','OUTPUT',[5,1,7,3],8,6),
             's_lo':model('A','INPUT',[0,0,2,2]),'s_hi':model('A','INPUT',[2,2,4,4])}
    for n in ['HBT_BOTIN','HBT_TOPIN']:
        masters[n]=dict(width=2,height=2,origin=[0,0],pins={
            'BOT':dict(io='INPUT',boxes=[[-1,0,1,2]]),'TOP':dict(io='OUTPUT',boxes=[[1,0,3,2]])})
    data=dict(dbu=1,masters=copy.deepcopy(masters),instances={
        'd':dict(master='d_lo',xy=[0,0],box=[0,0,10,4],orient='R0'),
        's':dict(master='s_lo',xy=[20,0],box=[20,0,30,4],orient='R0')})
    group={'hbts':[],'endpoints':[dict(kind='I',name='d',pin='Y',io='OUTPUT'),dict(kind='I',name='s',pin='A',io='INPUT')]}
    return data,group,dict(dbu=1,masters=masters,pins={})

class AnchorTests(unittest.TestCase):
    def test_convex_box_matches_exhaustive_integer_HPWL(self):
        ps={'bottom':[[1,2],[5,4]],'upper':[[12,9],[15,12]]};offs={'bottom':[2,1],'upper':[-1,3]}
        r=optimal_box(ps,offs)
        values=[]
        for x in range(-4,22):
            for y in range(-4,18):
                value=sum(max([p[a] for p in points]+[[x,y][a]+offs[t][a]])-min([p[a] for p in points]+[[x,y][a]+offs[t][a]]) for t,points in ps.items() for a in (0,1))
                values.append((value,x,y))
        best=min(v[0] for v in values)
        self.assertEqual(r['min_sum_tier_hpwl_dbu'],best)
        opt=[(x,y) for v,x,y in values if v==best]
        self.assertEqual(r['optimal_origin_box'],[min(x for x,y in opt),min(y for x,y in opt),max(x for x,y in opt),max(y for x,y in opt)])

    def test_overlap_interval_midpoint_and_translation(self):
        ps={'bottom':[[0,0],[10,8]],'upper':[[4,2],[6,6]]};offs={t:[0,0] for t in ps}
        r=optimal_box(ps,offs);self.assertEqual(r['xy'],[5,4])
        shifted={t:[[x+7,y-3] for x,y in points] for t,points in ps.items()}
        self.assertEqual(optimal_box(shifted,offs)['xy'],[12,1])

    def test_actual_target_pin_not_source_pin_or_cell_center(self):
        d,g,geo=fixture();r=first_anchor(d,g,{'d':'d_hi'},suffixes=S,hbt_master='HBT_TOPIN',geometry=geo)
        self.assertEqual(r['status'],'terminal_hpwl_first_anchor')
        self.assertEqual(r['terminals'][0]['xy_dbu'],[6,2])
        self.assertEqual(r['terminals'][0]['master'],'d_hi')
        self.assertEqual(r['hbt_pin_offsets'],{'bottom':[0,1],'upper':[2,1]})
        self.assertEqual(r['xy'],[12,0])

    def test_master_origin_and_orient_transforms(self):
        for orient in ['R0','MX','MY','R180','R90','R270']:
            d,g,geo=fixture();geo['masters']['s_lo']['origin']=[2,1];d['instances']['s']['orient']=orient
            r=first_anchor(d,g,{'d':'d_hi'},suffixes=S,hbt_master='HBT_TOPIN',hbt_orient=orient,geometry=geo)
            self.assertEqual(r['status'],'terminal_hpwl_first_anchor')
            self.assertEqual(r['terminals'][1]['xy_dbu'],placed_pin_xy(geo['masters']['s_lo'],'A',[20,0],orient))
            self.assertEqual(r['hbt_pin_offsets']['upper'],placed_pin_xy(geo['masters']['HBT_TOPIN'],'TOP',[0,0],orient))

    def test_retained_and_replacement_use_B_before_geometry_lookup(self):
        d,g,geo=fixture();d['instances']['existing']={'xy':[71,82],'master':'HBT_BOTIN'};g['hbts']=['existing']
        for master in ['HBT_BOTIN','HBT_TOPIN']:
            r=first_anchor(d,g,{'d':'d_hi'},suffixes=S,hbt_master=master,geometry=None)
            self.assertEqual(r['xy'],[71,82]);self.assertEqual(r['reference'],'retained_B_origin')

    def test_port_unknown_preserves_original_driver_center(self):
        d,g,geo=fixture();g['endpoints'].append(dict(kind='B',name='port',pin='port',io='INPUT'))
        r=first_anchor(d,g,{'d':'d_hi'},suffixes=S,hbt_master='HBT_TOPIN',geometry=geo)
        self.assertEqual(r['xy'],[4,1]);self.assertEqual(r['status'],'fallback')

    def test_missing_target_shapes_do_not_become_exact_centers(self):
        d,g,geo=fixture();del geo['masters']['d_hi']['pins']['Y']['boxes']
        r=first_anchor(d,g,{'d':'d_hi'},suffixes=S,hbt_master='HBT_TOPIN',geometry=geo)
        self.assertEqual(r['status'],'fallback');self.assertEqual(r['xy'],[4,1])

    def test_invalid_native_pin_and_units_fallback(self):
        for bad in ['pin','dbu']:
            d,g,geo=fixture()
            if bad=='pin':geo['pins']['s/A']={'valid':False}
            else:geo['dbu']=2
            r=first_anchor(d,g,{'d':'d_hi'},suffixes=S,hbt_master='HBT_TOPIN',geometry=geo)
            self.assertEqual(r['status'],'fallback')

    def test_no_mutation_or_failed_domain_inputs(self):
        d,g,geo=fixture();old=copy.deepcopy((d,g,geo));targets={'d':'d_hi'}
        first_anchor(d,g,targets,suffixes=S,hbt_master='HBT_TOPIN',geometry=geo)
        self.assertEqual((d,g,geo),old);self.assertEqual(targets,{'d':'d_hi'})

    def test_both_sides_required_and_floor_midpoint(self):
        with self.assertRaises(ValueError):optimal_box({'bottom':[[0,0]],'upper':[]},{'bottom':[0,0],'upper':[0,0]})
        self.assertEqual(optimal_box({'bottom':[[0,0]],'upper':[[3,3]]},{'bottom':[0,0],'upper':[0,0]})['xy'],[1,1])

if __name__=='__main__':unittest.main(verbosity=2)
