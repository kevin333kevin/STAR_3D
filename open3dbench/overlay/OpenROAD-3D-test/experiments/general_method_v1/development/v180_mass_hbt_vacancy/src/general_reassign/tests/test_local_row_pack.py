import copy
import unittest
from general_reassign.row_pack import legalize
from general_reassign.placement import legalize_targets

def fixture():
    masters={'S_bottom':{'width':3,'height':1,'site':'s'},'T_bottom':{'width':4,'height':1,'site':'s'},'T_upper':{'width':4,'height':1,'site':'s'}}
    def inst(n,m,x):return {'name':n,'master':m,'xy':[x,0],'box':[x,0,x+masters[m]['width'],1],'orient':'R0','status':'PLACED'}
    data={'dbu':1,'die':[0,0,15,5],'core':[0,0,15,5],'masters':masters,'nets':{},'hbt_pins':{},
        'rows':[{'name':'r','site':'s','box':[0,0,15,1],'origin':[0,0],'spacing':1,'orient':'R0','site_height':1}],
        'instances':{n:inst(n,m,x) for n,m,x in [('a','S_bottom',0),('b','S_bottom',4),('c','S_bottom',8),('t','T_upper',4)]}}
    after=copy.deepcopy(data);after['instances']['t']['master']='T_bottom'
    return data,after

class RowPackTest(unittest.TestCase):
    def test_fragmented_space_is_repaired_with_recorded_bounded_collateral(self):
        before,after=fixture();args=dict(suffixes={'upper':'_upper','bottom':'_bottom'},displacement_cap_um=5,search_radius_um=5)
        with self.assertRaises(ValueError):legalize_targets(before,after,{'t':'T_bottom'},**args)
        result=legalize(before,after,{'t':'T_bottom'},protected={'a'},**args)
        self.assertEqual(result['instances']['a'],before['instances']['a'])
        self.assertEqual(set(result['ordinary_repair']),{'b','c'})
        cells=sorted(result['instances'].values(),key=lambda i:i['box'][0])
        self.assertTrue(all(a['box'][2]<=b['box'][0] for a,b in zip(cells,cells[1:])))
        self.assertLessEqual(abs(result['instances']['t']['xy'][0]-4),5)
        self.assertTrue(all(r['reference_displacement_um']<=5 for r in result['ordinary_repair'].values()))
        self.assertEqual(before,fixture()[0]);self.assertEqual(after,fixture()[1])

    def test_protected_blockers_cannot_be_moved_to_make_space(self):
        before,after=fixture()
        with self.assertRaises(ValueError):legalize(before,after,{'t':'T_bottom'},suffixes={'upper':'_upper','bottom':'_bottom'},
            displacement_cap_um=5,search_radius_um=5,protected={'a','b','c'})

    def test_cumulative_B_cap_is_not_reset_to_prior_repair(self):
        before,after=fixture();after['instances']['b']['xy']=[5,0];after['instances']['b']['box']=[5,0,8,1]
        with self.assertRaises(ValueError):legalize(before,after,{'t':'T_bottom'},suffixes={'upper':'_upper','bottom':'_bottom'},
            displacement_cap_um=2,search_radius_um=2,protected={'a'})

if __name__=='__main__':unittest.main()
