import unittest
from general_reassign.stage_window_selector import select_windows

class StageWindowTests(unittest.TestCase):
    def test_low_incidence_long_stage_survives_first_cutoff(self):
        rows=[{'component':str(i),'driver_pin':'buffer'+str(i)+'/Z'}for i in range(8)]
        rows += [{'component':'deep','driver_pin':'slow/S'}]
        stages={'critical':[[{'output_pin':'buffer0/Z','delay_ns':.02}, {'output_pin':'slow/S','delay_ns':.15}]]}
        chosen,evidence=select_windows(rows,{'critical':-.4},stages,8)
        self.assertIn(rows[-1],chosen)
        self.assertEqual(evidence['lanes']['deep'],'wns')
        self.assertEqual(len(chosen),8)
        self.assertTrue(evidence['exposure_is_not_predicted_gain'])

    def test_small_budgets_and_unique_components(self):
        rows=[{'component':str(i),'driver_pin':'c'+str(i)+'/Z'} for i in range(10)]
        stages={'e':[[{'output_pin':r['driver_pin'],'delay_ns':.01*(i+1)} for i,r in enumerate(rows)]]}
        for limit in (1,2,3,8):
            chosen,_=select_windows(rows,{'e':-.3},stages,limit)
            self.assertLessEqual(len(chosen),limit)
            self.assertEqual(len(chosen),len({r['component'] for r in chosen}))
        with self.assertRaises(ValueError):
            select_windows(rows+[rows[0]],{'e':-.3},stages,8)

    def test_exact_output_and_unknown_support(self):
        rows=[{'component':'base','driver_pin':'b/Z'}, {'component':'wrong','driver_pin':'f/CO'},
              {'component':'right','driver_pin':'f/S'}, {'component':'fill','driver_pin':'u/Z'}]
        tags=[[{'output_pin':'b/Z','delay_ns':.01},{'output_pin':'f/S','delay_ns':.1}]]
        chosen,evidence=select_windows(rows,{'e':-.2,'missing':-.2},{'e':tags},4)
        self.assertEqual(evidence['scores']['wrong']['wns_exposure'],0)
        self.assertGreater(evidence['scores']['right']['wns_exposure'],0)
        self.assertEqual(evidence['supported_debt_fraction'],.5)
        self.assertEqual(len(chosen),4)

if __name__=='__main__':unittest.main()
