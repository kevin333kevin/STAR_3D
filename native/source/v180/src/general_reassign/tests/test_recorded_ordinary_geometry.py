import copy
import unittest
from general_reassign.placement import physical_audit
from general_reassign.row_pack import legalize
from general_reassign.topology import audit_transaction
from general_reassign.tests.test_local_row_pack import fixture
from general_reassign.tests.test_required_edges import _inventory,SUFFIXES

class RecordedOrdinaryGeometryTest(unittest.TestCase):
    def test_only_explicit_collateral_records_authorize_non_target_motion(self):
        before,topology=fixture();targets={'t':'T_bottom'}
        repair=legalize(before,topology,targets,suffixes=SUFFIXES,displacement_cap_um=5,search_radius_um=5,protected={'a'})
        after={**topology,'instances':repair['instances']}
        args=dict(suffixes=SUFFIXES,targets=targets,displacement_cap_um=5,capacity_fraction={'upper':.8,'bottom':.8},hbt_budget_um=10)
        self.assertFalse(physical_audit(before,after,**args)['passed'])
        self.assertTrue(physical_audit(before,after,ordinary_records=repair['placements'],**args)['passed'])
        plan={'targets':targets,'edits':[]}
        with self.assertRaises(ValueError):audit_transaction(before,after,plan)
        plan['ordinary_placements']=repair['placements']
        self.assertTrue(audit_transaction(before,after,plan)['passed'])
        bad=copy.deepcopy(repair['placements']);bad['b']['before_xy']=[99,0]
        self.assertFalse(physical_audit(before,after,ordinary_records=bad,**args)['passed'])
        self.assertFalse(physical_audit(before,after,ordinary_records=repair['placements'],protected_instances={'b'},**args)['passed'])

    def test_legalization_can_record_a_legal_target_flip_but_conversion_cannot_invent_one(self):
        before=_inventory();before['rows'][0].update(orient='MX',symmetry_x=0,symmetry_y=1)
        before['rows'].append({**before['rows'][0],'name':'row1','orient':'R0','box':[1000,5000,19000,7000],'origin':[1000,5000]})
        before['masters']['BLOCK_upper']={'width':18000,'height':2000,'site':'s','symmetry_x':1,'symmetry_y':1}
        before['instances']['block']={'name':'block','master':'BLOCK_upper','xy':[1000,3000],'box':[1000,3000,19000,5000],
            'orient':'R0','type':'BLOCK','block':True,'status':'FIRM'}
        topology=copy.deepcopy(before);topology['instances']['rcv']['master']='INV_X1_upper';targets={'rcv':'INV_X1_upper'}
        repair=legalize(before,topology,targets,suffixes=SUFFIXES,displacement_cap_um=10,search_radius_um=10,allow_reorientation=True)
        after={**topology,'instances':repair['instances']}
        self.assertEqual(after['instances']['rcv']['orient'],'R0')
        self.assertEqual(repair['placements']['rcv']['before_orient'],'FS')
        args=dict(suffixes=SUFFIXES,targets=targets,displacement_cap_um=10,capacity_fraction={'upper':.8,'bottom':.8},hbt_budget_um=10)
        self.assertFalse(physical_audit(before,after,**args)['passed'])
        self.assertTrue(physical_audit(before,after,ordinary_records=repair['placements'],**args)['passed'])
        after['instances']['rcv']['orient']='MX'
        self.assertFalse(physical_audit(before,after,ordinary_records=repair['placements'],**args)['passed'])

if __name__=='__main__':unittest.main()
