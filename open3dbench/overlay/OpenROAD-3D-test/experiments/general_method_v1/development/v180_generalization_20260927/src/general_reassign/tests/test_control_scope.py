import copy
import tempfile
import unittest
from pathlib import Path

from general_reassign.control import control_master_pins,discover_controls
from general_reassign.hbt_repair import repair
from general_reassign.placement import physical_audit
from general_reassign.tests.test_joint_hbt import fixture


def example():
    def pin(name,pin,io='INPUT'):
        return {'kind':'I','name':name,'pin':pin,'io':io}
    def net(name,pins):
        return {'name':name,'sigtype':'SIGNAL','pins':pins}
    return {'instances':{n:{'master':m,'sequential':n=='r'} for n,m in
                          [('b','BUF'),('d','AND'),('tail','AND'),('r','REG')]},
            'masters':{'REG':{'pins':{p:{'io':'INPUT'} for p in ('C','R','D')}}},
            'hbt_pins':{},'nets':{
                'n0':net('n0',[{'kind':'B','name':'opaque_port','pin':'opaque_port','io':'INPUT'},pin('b','A')]),
                'n1':net('n1',[pin('b','Y','OUTPUT'),pin('r','R'),pin('d','A')]),
                'n2':net('n2',[pin('d','Y','OUTPUT'),pin('tail','A')]),
                'n3':net('n3',[pin('tail','Y','OUTPUT'),pin('r','D')])}}


class ControlScopeTest(unittest.TestCase):
    def test_liberty_clear_role_finds_opaque_reset_port_without_sdc_name_hint(self):
        data=example()
        with tempfile.TemporaryDirectory() as temp:
            lib=Path(temp)/'model.lib'
            lib.write_text('cell (REG) { ff (IQ, IQN) { next_state : "D"; clocked_on : "C"; clear : "!R"; } }')
            roles=control_master_pins(data,[lib])
        self.assertEqual(roles['REG']['R'],['clear'])
        scope=discover_controls(data,roles)
        self.assertEqual(scope['primary_control_roots'],['opaque_port'])
        self.assertEqual(scope['distribution_instances'],['b'])

    def test_reset_data_fanout_does_not_freeze_downstream_logic(self):
        scope=discover_controls(example(),{'REG':{'R':['clear']}})
        # d shares the protected distribution net; tail is beyond a real
        # logic boundary and is not part of the control distribution.
        self.assertIn('d',scope['protected_incident_instances'])
        self.assertNotIn('tail',scope['protected_incident_instances'])
        self.assertNotIn('n2',scope['protected_nets'])
        self.assertNotIn('n3',scope['protected_nets'])

    def test_control_scope_is_equivalent_after_ordinary_instance_rename(self):
        data=example();names={n:'node'+str(i) for i,n in enumerate(data['instances'])}
        renamed=copy.deepcopy(data)
        renamed['instances']={names[n]:v for n,v in renamed['instances'].items()}
        for net in renamed['nets'].values():
            for p in net['pins']:
                if p['kind']=='I':p['name']=names[p['name']]
        first=discover_controls(data,{'REG':{'R':['clear']}})
        second=discover_controls(renamed,{'REG':{'R':['clear']}})
        self.assertEqual({names[n] for n in first['protected_incident_instances']},set(second['protected_incident_instances']))

    def test_local_repair_cannot_move_control_hbt_as_a_blocker(self):
        before,h=fixture();before['die']=before['core']=[0,0,6000,3000]
        before['instances']['control']=h('control',[2500,1000])
        after=copy.deepcopy(before);after['instances']['new']=h('new',[2000,1000])
        plan={'edits':[{'old_hbts':[],'hbt':{'name':'new','xy':[2000,1000]}}]}
        with self.assertRaises(ValueError):
            repair(before,after,plan,budget_um=1,max_blockers=1,protected_hbts={'control'})
        self.assertEqual(before['instances']['control']['xy'],[2500,1000])

    def test_post_audit_rejects_legal_small_control_hbt_motion(self):
        before,h=fixture();before['instances']['control']=h('control',[2000,2000])
        after=copy.deepcopy(before);after['instances']['control']=h('control',[3000,2000])
        audit=physical_audit(before,after,suffixes={'upper':'_upper','bottom':'_bottom'},targets={},
            displacement_cap_um=0,capacity_fraction={},hbt_budget_um=10,protected_hbts={'control'})
        self.assertFalse(audit['passed'])
        self.assertFalse(audit['control_distribution']['passed'])


if __name__=='__main__':
    unittest.main()
