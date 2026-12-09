import tempfile
import unittest
from pathlib import Path
from general_reassign.path_feedback import read_native_paths, path_segments, feedback_unions
from general_reassign.workflow import GeneralReassignWorkflow
from general_reassign.search_policy import next_descriptor


class PathFeedbackTest(unittest.TestCase):
    def data(self):
        return {'instances':{n:{'master':'X_bottom'} for n in ('a','b','fixed','c')},
                'masters':{'X_bottom':{},'X_upper':{}}}

    def test_native_path_excludes_capture_clock_and_keeps_real_cell_order(self):
        report='''Startpoint: input (input port)
Endpoint: output (output port)
Path Group: clk
Path Type: max
  1 2.0 0.01 0.02 0.03 ^ a/A (X_bottom)
  1 2.0 0.02 0.04 0.07 ^ a/Y (X_bottom)
  0.02 0.03 0.10 ^ b/A (X_bottom)
  0.02 0.04 0.14 ^ b/Y (X_bottom)
  0.02 0.00 0.14 ^ output (out)
  0.14 data arrival time
  0.02 0.00 1.14 ^ fixed/CK (X_bottom)
  -0.04 slack (VIOLATED)
'''
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'setup_paths.rpt';path.write_text(report)
            paths=read_native_paths(path,self.data())
        self.assertEqual(paths[0]['cells'],['a','b'])
        self.assertEqual(paths[0]['endpoint'],'output')
        self.assertEqual(paths[0]['slack_ns'],-.04)

    def test_protected_cell_breaks_segment_without_hiding_singletons(self):
        paths=[{'cells':['a','b','fixed','c'],'mode':'max','endpoint':'out','slack_ns':-.1,'arcs':[]}]
        result=path_segments(self.data(),paths,eligible={'a','b','c'},suffixes={'bottom':'_bottom','upper':'_upper'})
        sets={tuple(sorted(d['targets'])) for d in result}
        self.assertIn(('a','b'),sets)
        self.assertIn(('c',),sets)
        self.assertNotIn(('b','c'),sets)
        self.assertFalse(any('fixed' in names for names in sets))

    def test_late_shared_segment_can_displace_early_single_endpoint_at_cap(self):
        paths = [{'cells':['a'], 'mode':'max', 'endpoint':'first', 'slack_ns':-.5, 'arcs':[]}]
        paths += [{'cells':['b'], 'mode':'max', 'endpoint':'later'+str(i), 'slack_ns':-.3, 'arcs':[]} for i in range(3)]
        result = path_segments(self.data(), paths, eligible={'a','b'},
                              suffixes={'bottom':'_bottom','upper':'_upper'}, cap=1)
        self.assertEqual(set(result[0]['targets']), {'b'})
        self.assertAlmostEqual(result[0]['lane_score'], .9)

    def test_endpoint_incidence_is_not_double_counted_across_repeated_paths(self):
        path = {'cells':['a','b'], 'mode':'max', 'endpoint':'out', 'slack_ns':-.5, 'arcs':[]}
        result = path_segments(self.data(), [path, path], eligible={'a','b'},
                              suffixes={'bottom':'_bottom','upper':'_upper'})
        self.assertTrue(all(d['lane_score'] == .5 for d in result))

    def test_full_current_endpoint_join_excludes_unknown_and_uses_unrounded_values(self):
        paths = [{'cells':['a'], 'mode':'max', 'endpoint':'known', 'slack_ns':-.5, 'arcs':[]},
                 {'cells':['b'], 'mode':'max', 'endpoint':'unknown', 'slack_ns':-10., 'arcs':[]}]
        result = path_segments(self.data(), paths, eligible={'a','b'},
                              suffixes={'bottom':'_bottom','upper':'_upper'},
                              endpoint_slacks={'known':-.49}, source_candidate_id='current')
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['lane_score'], .49)
        self.assertEqual(result[0]['path_evidence']['observation_candidate_id'], 'current')

    def test_feedback_requires_current_measured_improvement_and_new_union(self):
        baseline={'setup_tns_ns':-10.,'setup_wns_ns':-1.,'hold_tns_ns':0.,'hold_wns_ns':0.}
        parent={'candidate_id':'current1','descriptor':{'targets':{'a':'X_upper'}},
                'status':'complete','physical_passed':True,'timing_passed':True,
                'metrics':{**baseline,'setup_tns_ns':-8.}}
        partner={'candidate_id':'current_path','targets':{'b':'X_upper'},'lane_score':.1,'lane':'wns'}
        kwargs=dict(baseline=baseline,suffixes={'bottom':'_bottom','upper':'_upper'},eligible={'a','b'})
        result=feedback_unions(self.data(),[parent],[partner],**kwargs)
        self.assertEqual(result[0]['targets'],{'a':'X_upper','b':'X_upper'})
        parent['metrics']['hold_wns_ns']=-1e-12
        self.assertEqual(feedback_unions(self.data(),[parent],[partner],**kwargs),result)

    def test_feedback_cannot_run_after_freeze(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'portfolio.json').write_text('{}')
            workflow=GeneralReassignWorkflow.__new__(GeneralReassignWorkflow)
            with self.assertRaisesRegex(RuntimeError,'closed after'):
                workflow._refresh_path_feedback('opaque',root,{},[],[])

    def test_residual_from_different_candidate_is_not_used_as_current_observation(self):
        baseline={'setup_tns_ns':-10.,'setup_wns_ns':-1.,'hold_tns_ns':0.,'hold_wns_ns':0.}
        parent={'candidate_id':'current1','descriptor':{'targets':{'a':'X_upper'}},
                'status':'complete','physical_passed':True,'timing_passed':True,
                'metrics':{**baseline,'setup_tns_ns':-8.}}
        partner={'candidate_id':'residual2','targets':{'b':'X_upper'},
                 'path_evidence':{'observation_candidate_id':'current2'}}
        result=feedback_unions(self.data(),[parent],[partner],baseline=baseline,
                              suffixes={'bottom':'_bottom','upper':'_upper'},eligible={'a','b'})
        self.assertEqual(result, [])

    def test_new_feedback_is_not_starved_by_static_descriptor_backlog(self):
        prior={'candidate_id':'old','descriptor':{'targets':{'a':'X_upper'}},'status':'failed'}
        pending=[{'candidate_id':'static','lane_score':100},
                 {'candidate_id':'union','lane_score':.1,'path_evidence':{'current_seed_candidate_id':'seed'}}]
        chosen=next_descriptor(pending,[prior],{})
        self.assertEqual(chosen['candidate_id'],'union')


if __name__=='__main__':
    unittest.main()
