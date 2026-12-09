import copy
import unittest
from general_reassign.row_geometry import audit,orientations
from general_reassign.placement import legal_position
from general_reassign.tests.test_required_edges import _inventory,SUFFIXES

class RowGeometryTest(unittest.TestCase):
    def test_site_symmetry_restricts_master_symmetry(self):
        master={'symmetry_x':1,'symmetry_y':1}
        row={'orient':'R0','symmetry_x':0,'symmetry_y':1}
        self.assertEqual(orientations(master,row),{'R0','MY'})
        row['orient']='MX'
        self.assertEqual(orientations(master,row),{'MX','R180'})

    def test_off_row_off_site_and_forbidden_orientation_are_rejected(self):
        before=_inventory()
        self.assertTrue(audit(before)['passed'])
        for field in ('row','site','orientation'):
            data=copy.deepcopy(before)
            instance=data['instances']['rcv']
            if field=='row':instance['xy'][1]+=1;instance['box'][1]+=1;instance['box'][3]+=1
            elif field=='site':instance['xy'][0]+=1;instance['box'][0]+=1;instance['box'][2]+=1
            else:
                data['rows'][0].update(orient='R0',symmetry_x=0,symmetry_y=1)
            with self.subTest(field=field):self.assertFalse(audit(data)['passed'])

    def test_vacancy_search_skips_nearer_wrong_orientation_row(self):
        data=_inventory();row=data['rows'][0]
        row.update(orient='R0',symmetry_x=0,symmetry_y=1)
        data['rows'].append({**row,'name':'compatible','orient':'MX','box':[1000,5000,19000,7000],'origin':[1000,5000]})
        result=legal_position(data,'rcv',destination_master='INV_X1_upper',occupied=[],
            anchor=[7000,3000],radius_dbu=5000,suffixes=SUFFIXES)
        self.assertEqual(result[0],[7000,5000]);self.assertEqual(result[1],'FS')

if __name__=='__main__':unittest.main()
