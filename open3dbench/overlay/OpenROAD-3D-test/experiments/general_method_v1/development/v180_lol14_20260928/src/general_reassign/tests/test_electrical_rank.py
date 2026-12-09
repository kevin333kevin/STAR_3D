import unittest
from general_reassign.electrical.ranking import select_window
from general_reassign.electrical.native_tree import connected_coordinate_groups
from general_reassign.electrical.native_tree import NativeTree
from unittest.mock import Mock
from general_reassign.electrical.boundary_delta import Unsupported


def proposal(name,score=1,lane='tns',family='path_boundary'):
    return {'candidate_id':name,'family':family,'lane':lane,'lane_score':score,
            'path_evidence':{'endpoint_slacks':{'end/D':-.1}},'targets':{name:'BUF_upper'}}


class ElectricalRankTests(unittest.TestCase):
    def test_future_paired_reservations_are_not_consumed_early(self):
        nominal=proposal('now',family='paired_closure_exchange')
        nominal['paired_closure_evidence']={'initial_attempt_slot':1,'initial_ordinal':0}
        later=proposal('later',family='paired_closure_exchange')
        later['paired_closure_evidence']={'initial_attempt_slot':5,'initial_ordinal':1}
        pending=[later]
        chosen,event=select_window(nominal,pending,
            lambda d:{'local_priority_key_ascending':[0,0,1 if d is nominal else -100]},window_size=4)
        self.assertIs(chosen,nominal)
        self.assertEqual(event['window_candidate_ids'],['now'])
        self.assertEqual(pending,[later])

    def test_window_uses_native_dispatch_history_before_pressure(self):
        nominal=proposal('nominal')
        repeated=proposal('repeat',1000)
        repeated['capacity_seed_id']='already_tried'
        fresh=proposal('fresh',1)
        records=[{'candidate_id':'prior','descriptor':{**repeated,'candidate_id':'prior'},'status':'failed'}]
        pending=[repeated,fresh]
        chosen,event=select_window(nominal,pending,
            lambda d:{'local_priority_key_ascending':[0,0,0]},window_size=2,records=records)
        self.assertEqual(event['window_candidate_ids'],['nominal','fresh'])

    def test_broken_pipe_cleanup_still_waits_for_owned_helper(self):
        tree=NativeTree.__new__(NativeTree)
        tree.process=Mock()
        tree.process.stdin.close.side_effect=BrokenPipeError()
        tree.close()
        tree.process.wait.assert_called_once()
        tree.process.stdout.close.assert_called_once()

    def test_local_key_overrides_pressure_without_losing_pool_members(self):
        nominal=proposal('pressure_winner',100)
        better=proposal('electrical_winner',50)
        wrong_lane=proposal('other_lane',200,'wns')
        other=proposal('other_mechanism',300)
        other['bulk_evidence']={'covered_debt_ns':300}
        pending=[better,wrong_lane,other]
        seen=[]
        def score(d):
            seen.append(d['candidate_id'])
            return {'local_priority_key_ascending':[0,1,1 if d is nominal else .1]}
        chosen,event=select_window(nominal,pending,score,window_size=4)
        self.assertIs(chosen,better)
        self.assertEqual(set(seen),{'pressure_winner','electrical_winner'})
        self.assertEqual({d['candidate_id'] for d in pending}|{chosen['candidate_id']},
            {'pressure_winner','electrical_winner','other_lane','other_mechanism'})
        self.assertTrue(event['priority_applied'])
        self.assertFalse(event['predicted_positive_admission_gate'])

    def test_unknown_nominal_keeps_exploration(self):
        nominal=proposal('unsupported')
        alternative=proposal('supported')
        pending=[alternative]
        def score(d):
            return {'local_priority_key_ascending':None if d is nominal else [0,0,-1]}
        chosen,event=select_window(nominal,pending,score,window_size=4)
        self.assertIs(chosen,nominal)
        self.assertEqual(pending,[alternative])

    def test_window_is_bounded_and_does_not_change_targets(self):
        nominal=proposal('a')
        pending=[proposal(str(i),i) for i in range(10)]
        before={d['candidate_id']:dict(d['targets']) for d in [nominal]+pending}
        chosen,event=select_window(nominal,pending,
            lambda d:{'local_priority_key_ascending':[0,0,-d['lane_score']]},window_size=4)
        self.assertEqual(len(event['window_candidate_ids']),4)
        self.assertEqual({d['candidate_id']:d['targets'] for d in pending+[chosen]},before)

    def test_nonzero_branch_between_equal_coordinates_stays_unknown(self):
        with self.assertRaises(Unsupported):
            connected_coordinate_groups([[0,0,0],[10,0,0],[0,0,1]])
        self.assertEqual(len(connected_coordinate_groups([[0,0,0],[0,0,0],[10,0,1]])),2)
