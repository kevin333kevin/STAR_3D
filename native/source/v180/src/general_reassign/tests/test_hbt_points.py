import copy
import unittest

from general_reassign.tests.test_joint_hbt import fixture
from general_reassign.placement import legalize_hbts, physical_audit
from general_reassign.hbt_point_assignment import solve_points


class PointRepairTests(unittest.TestCase):
    def test_fallback_repairs_blocker_and_preserves_inputs(self):
        before,h=fixture()
        before['die']=before['core']=[0,0,6000,3000]
        before['instances']['old']=h('old',[2500,1000])
        after=copy.deepcopy(before);after['instances']['new']=h('new',[2000,1000])
        original=copy.deepcopy(after)
        plan={'edits':[{'old_hbts':[],'hbt':{'name':'new','xy':[2000,1000]}}]}
        result=legalize_hbts(before,after,plan,budget_um=1,max_blockers=1,node_budget=0,
                             point_fallback={'enabled':True})
        self.assertEqual(after,original)
        self.assertEqual(result['expanded_blockers'],['old'])
        self.assertEqual(result['hbts']['old']['anchor_xy'],[2500,1000])
        self.assertIn('inclusion_reason',result['hbts']['old'])
        audit=physical_audit(before,{**after,'instances':result['instances']},
            suffixes={'upper':'_upper','bottom':'_bottom'},targets={},displacement_cap_um=0,
            capacity_fraction={},hbt_budget_um=1,hbt_records=result['hbts'])
        self.assertTrue(audit['passed'],audit['errors'])

    def test_protected_blocker_cannot_move(self):
        before,h=fixture();before['die']=before['core']=[0,0,6000,3000]
        before['instances']['old']=h('old',[2500,1000])
        after=copy.deepcopy(before);after['instances']['new']=h('new',[2000,1000])
        plan={'edits':[{'old_hbts':[],'hbt':{'name':'new','xy':[2000,1000]}}]}
        with self.assertRaises(ValueError):
            legalize_hbts(before,after,plan,budget_um=1,node_budget=0,protected_hbts={'old'},
                           point_fallback={'enabled':True})

    def test_joint_spacing_contact_and_insufficient_budget(self):
        mobile={n:{'anchor':[5,5],'size':[1,1]} for n in ['a','b']}
        for r in mobile.values(): r['origin_grid']={'step':1,'x_residue':0,'y_residue':0}
        good=solve_points(mobile,{},[0,0,12,12],spacing=1,margin=1,budget=1,
                          region_diversity=True,time_limit=2)
        self.assertEqual(good['status'],'feasible')
        self.assertFalse(good['geometry_errors'])
        bad=solve_points(mobile,{},[0,0,12,12],spacing=1,margin=1,budget=0,
                         region_diversity=True,time_limit=2)
        self.assertEqual(bad['status'],'infeasible_in_sample')

    def test_global_optional_cap(self):
        mobile={'a':{'anchor':[2,1],'size':[1,1]},'b':{'anchor':[2,1],'size':[1,1]}}
        for r in mobile.values(): r['origin_grid']={'step':1,'x_residue':0,'y_residue':0}
        args=dict(spacing=1,margin=1,budget=1,optional={'a','b'},region_diversity=True,time_limit=2)
        bad=solve_points(mobile,{},[0,0,5,3],max_blockers=1,**args)
        self.assertEqual(bad['status'],'infeasible_in_sample')
        good=solve_points(mobile,{},[0,0,5,3],max_blockers=2,**args)
        self.assertEqual(good['status'],'feasible')
        self.assertEqual(len(good['moved_optional']),2)


if __name__=='__main__':unittest.main()
