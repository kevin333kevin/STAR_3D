import copy
import unittest
from unittest.mock import patch
from .test_hbt_vacancy_adapter import fixture, LIMITS
from general_reassign import hbt_repair_dispatch as d

CONFIG={'enabled':True,'policy':'mandatory_envelope_component_order','limits':LIMITS}
OPTIONS={'budget_um':2,'point_fallback':{'enabled':True,'max_component_mobile':1}}
def large():
    b,a,p=fixture()
    p['edits'].append({'old_hbts':['a'],'hbt':{'name':'a','xy':[20,20]}})
    return b,a,p

class Tests(unittest.TestCase):
    def test_B_FIRST_anchors_not_current_temporary_poses(self):
        b,a,p=large();a['instances']['a']['xy']=[500,20];a['instances']['new']['xy']=[1000,20]
        snapshot=copy.deepcopy((b,a,p))
        r=d.repair_order(b,a,p,CONFIG,OPTIONS)
        self.assertEqual(r['order'],'vacancy_first');self.assertEqual((b,a,p),snapshot)
    def test_current_size_not_B_master_size(self):
        b,a,p=large();p['edits'][0]['hbt']['xy']=[55,20]
        opts={**OPTIONS,'budget_um':0}
        self.assertEqual(d.repair_order(b,a,p,CONFIG,opts)['order'],'joint_first')
        a['instances']['a']['box']=[20,20,50,30]
        self.assertEqual(d.repair_order(b,a,p,CONFIG,opts)['order'],'vacancy_first')
    def test_disconnected_and_exact_limit_keep_joint(self):
        b,a,p=large();p['edits'][0]['hbt']['xy']=[200,20]
        self.assertEqual(d.repair_order(b,a,p,CONFIG,OPTIONS)['order'],'joint_first')
        p['edits'][0]['hbt']['xy']=[0,20]
        opts={**OPTIONS,'point_fallback':{'enabled':True,'max_component_mobile':2}}
        self.assertEqual(d.repair_order(b,a,p,CONFIG,opts)['order'],'joint_first')
    def test_policy_or_point_disabled(self):
        b,a,p=large()
        self.assertEqual(d.repair_order(b,a,p,{**CONFIG,'policy':'joint_then_chain'},OPTIONS)['order'],'joint_first')
        self.assertEqual(d.repair_order(b,a,p,CONFIG,{'point_fallback':{'enabled':False}})['order'],'joint_first')
    def test_real_vacancy_success_no_joint(self):
        b,a,p=large();snapshot=copy.deepcopy((b,a,p))
        with patch.object(d,'joint_repair') as joint:
            r=d.repair(b,a,p,vacancy_chain=CONFIG,**OPTIONS)
        joint.assert_not_called();self.assertEqual(r['status'],'assigned')
        self.assertFalse(r['repair_dispatch']['fallback']);self.assertEqual((b,a,p),snapshot)
        self.assertEqual(set(r['old_hbt_movers']),{'a','b'})
    def test_real_bounded_vacancy_then_original_joint_success(self):
        b,a,p=large();snapshot=copy.deepcopy((b,a,p));actual=d.joint_repair
        def joint(bb,aa,pp,**kw):
            self.assertEqual((bb,aa,pp),snapshot)
            self.assertIs(aa,a)
            return actual(bb,aa,pp,**kw)
        with patch.object(d,'joint_repair',side_effect=joint):
            r=d.repair(b,a,p,vacancy_chain=CONFIG,protected_hbts={'b'},**OPTIONS)
        self.assertTrue(r['repair_dispatch']['fallback'])
        self.assertEqual(r['prior_vacancy_failure']['status'],'bounded_no_vacancy_chain')
        self.assertEqual((b,a,p),snapshot)
    def test_unavailable_vacancy_then_joint(self):
        b,a,p=large();snapshot=copy.deepcopy((b,a,p))
        with patch.object(d,'vacancy_repair',side_effect=ValueError('initial slot unavailable')):
            r=d.repair(b,a,p,vacancy_chain=CONFIG,**OPTIONS)
        self.assertEqual(r['prior_vacancy_failure']['status'],'vacancy_unavailable')
        self.assertEqual((b,a,p),snapshot)
    def test_both_bounded_failures_preserve_order_and_details(self):
        b,a,p=large();error=ValueError('bounded joint');error.point_repair_details={'component_sizes':[3]}
        with patch.object(d,'joint_repair',side_effect=error):
            with self.assertRaises(d.BoundedVacancyFailure) as c:
                d.repair(b,a,p,vacancy_chain=CONFIG,protected_hbts={'b'},**OPTIONS)
        e=c.exception;self.assertEqual(e.repair_dispatch['order'],'vacancy_first')
        self.assertEqual(e.vacancy_repair_details['status'],'bounded_no_vacancy_chain')
        self.assertEqual(e.point_repair_details,error.point_repair_details)
        self.assertIs(e.__cause__,error)
    def test_joint_first_unavailable_preserves_both_failure_details(self):
        b,a,p=fixture();error=ValueError('bounded joint')
        with patch.object(d,'joint_repair',side_effect=error), patch.object(d,'vacancy_repair',side_effect=ValueError('initial slot unavailable')):
            with self.assertRaises(d.BoundedVacancyFailure) as c:
                d.repair(b,a,p,vacancy_chain=CONFIG,**OPTIONS)
        self.assertEqual(c.exception.repair_dispatch['order'],'joint_first')
        self.assertEqual(c.exception.joint_repair_failure,'bounded joint')
        self.assertEqual(c.exception.vacancy_repair_details['status'],'vacancy_unavailable')
    def test_guard_before_either_method(self):
        for protected in ({'deleted'},{'a'}):
            with self.subTest(protected=protected):
                b,a,p=large()
                with patch.object(d,'joint_repair') as j, patch.object(d,'vacancy_repair') as v:
                    with self.assertRaises(ValueError):d.repair(b,a,p,vacancy_chain=CONFIG,protected_hbts=protected,**OPTIONS)
                j.assert_not_called();v.assert_not_called()

if __name__=='__main__':unittest.main()
