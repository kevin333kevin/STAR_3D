"""Regression contracts for orientation restoration and four-slot admission."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parents[1]

def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

class OrientationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module=load('star3d_physical_contract',ROOT/'open3dbench/overlay/OpenROAD-3D-test/experiments/full_repair_20260908/physical.py')

    def fixture(self):
        return dict(row_details=[dict(site='site',box=[0,0,1000,280],xy=[0,0],spacing=190,orient='MX',symx=False,symy=True)],
            master_details={'INV_X1_bottom':dict(site='site',symx=True,symy=True)},
            instances={'cell':dict(master='INV_X1_bottom',box=[190,0,570,280],xy=[190,0],orient='R0',status='PLACED',type='CORE')})

    def test_restore_legal_orientation_without_xy_or_master_change(self):
        before=self.fixture();after,changes=self.module.seed_orientations(before)
        self.assertEqual(before['instances']['cell']['orient'],'R0')
        self.assertEqual(after['instances']['cell']['orient'],'MX')
        for key in ['xy','box','master','status']:self.assertEqual(after['instances']['cell'][key],before['instances']['cell'][key])
        self.assertEqual(len(changes),1)
        self.assertTrue(self.module.row_fits(after,after['instances']['cell'],after['row_details'][0]))

    def test_fixed_illegal_pose_and_off_grid_xy_are_rejected(self):
        for kind in ['fixed','off_grid']:
            d=self.fixture()
            if kind=='fixed':d['instances']['cell']['status']='FIRM'
            else:d['instances']['cell']['box']=[191,0,571,280]
            with self.subTest(kind=kind),self.assertRaises(ValueError):self.module.seed_orientations(d)

class BudgetTests(unittest.TestCase):
    def test_representatives_retain_extremes_and_expected_four_of_eight(self):
        module=load('star3d_budget_representatives',ROOT/'taiwei/overlay/v003_budget4/source/V003_budget4/ported/src/general_reassign/budget4_rules.py')
        rows=[dict(candidate_id=str(i),targets={str(j):'master'for j in range(i+1)})for i in range(8)]
        chosen,record=module.representative_registry(rows,4)
        self.assertEqual([c['candidate_id']for c in chosen],['0','2','5','7'])
        self.assertFalse(record['uses_design_name']);self.assertFalse(record['uses_routed_metrics'])
        with self.assertRaises(ValueError):module.representative_registry(rows,0)

    def test_every_released_taiwei_design_has_the_fixed_sixteen_eight_contract(self):
        package=ROOT/'taiwei/overlay/v003_budget4';runtime=load('star3d_effective_budget',package/'budget4_runtime.py')
        cases=[r for r in json.loads((ROOT/'designs.json').read_text())['designs']if r['flow']=='taiwei']
        self.assertEqual(len(cases),42)
        self.assertEqual(set(json.loads((package/'designs.json').read_text())['designs']),{r['internal_design']for r in cases})
        for r in cases:
            original=json.loads((ROOT/'configs/taiwei'/(r['design']+'.json')).read_text());c=runtime.effective_config(original,r['internal_design']);o=c['policy_portfolio']
            with self.subTest(design=r['design']):
                self.assertEqual(o['native_attempts_per_design'],16);self.assertEqual(o['minimum_attempts_per_policy'],4);self.assertEqual(o['final_n'],8)
                for key in ['adaptive_attempts','endpoint_coloring_attempts','native_repair_attempts','paired_interaction_attempts','joint_partition_attempts']:self.assertEqual(o[key],4)

if __name__=='__main__':unittest.main()
