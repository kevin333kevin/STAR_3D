import copy
import unittest

from functools import partial
from general_reassign.hbt_repair import repair as raw_repair
repair = partial(raw_repair, deduplicate_scopes=True, guided_scopes=True, per_scope_node_budget=2048)
from general_reassign.tests.test_joint_hbt import fixture
from general_reassign.placement import physical_audit


class CriticalHbtSitesTest(unittest.TestCase):
    def test_non_lattice_slot_is_found_without_moving_fixed_neighbors_or_resetting_anchor(self):
        before, h = fixture()
        before['die'] = before['core'] = [0,0,7000,5000]
        before['instances'] = {n:h(n, xy) for n,xy in [('left',[1000,1000]),('right',[5000,1000])]}
        after = copy.deepcopy(before)
        after['instances']['new'] = h('new',[3250,1250])
        plan = {'edits':[{'old_hbts':[], 'hbt':{'name':'new','xy':[3250,1250]}}]}
        with self.assertRaisesRegex(ValueError, 'local legalization failed'):
            repair(before, after, plan, budget_um=1, max_blockers=0, critical_sites=False)
        result = repair(before, after, plan, budget_um=1, max_blockers=0, critical_sites=True)
        self.assertEqual(result['hbts']['new']['anchor_xy'], [3250,1250])
        self.assertEqual(result['instances']['new']['xy'], [3000,1250])
        self.assertEqual(result['expanded_blockers'], [])
        audit = physical_audit(before, {**after, 'instances':result['instances']},
            suffixes={'upper':'_upper','bottom':'_bottom'}, targets={}, displacement_cap_um=0,
            capacity_fraction={}, hbt_budget_um=1, hbt_records=result['hbts'])
        self.assertTrue(audit['passed'], audit['errors'])

    def test_no_geometry_domain_can_waive_the_original_budget(self):
        before,h=fixture();before['die']=before['core']=[0,0,3000,3000]
        after=copy.deepcopy(before);after['instances']['new']=h('new',[1250,1250])
        plan={'edits':[{'old_hbts':[],'hbt':{'name':'new','xy':[1250,1250]}}]}
        with self.assertRaises(ValueError):
            repair(before,after,plan,budget_um=.1,max_blockers=0)

    def test_node_budget_is_not_overshot_when_recursion_exits(self):
        before,h=fixture();after=copy.deepcopy(before)
        after['instances']={n:h(n,[5000,5000]) for n in ('a','b','c')}
        plan={'edits':[{'old_hbts':[],'hbt':{'name':n,'xy':[5000,5000]}} for n in after['instances']]}
        diagnostic={}
        with self.assertRaises(ValueError):
            repair(before,after,plan,budget_um=2,node_budget=1,diagnostics=diagnostic)
        self.assertLessEqual(diagnostic['_search']['nodes'],1)


if __name__=='__main__':
    unittest.main()
