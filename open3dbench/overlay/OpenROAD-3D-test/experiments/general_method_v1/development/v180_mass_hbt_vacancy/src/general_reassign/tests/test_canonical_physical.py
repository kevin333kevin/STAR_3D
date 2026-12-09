import copy
import unittest

from general_reassign.inventory import canonical_solution as canonical_physical


class IdentityTest(unittest.TestCase):
    def example(self):
        return {'instances':{
            'a':{'master':'INV_bottom','xy':[0,0],'orient':'R0'},
            'b':{'master':'INV_upper','xy':[2000,0],'orient':'R0'},
            'h':{'master':'HBT_BOTIN','xy':[1000,1000],'orient':'R0'}},
            'nets':{
                'left':{'sigtype':'SIGNAL','pins':[{'kind':'I','name':'a','pin':'Y','io':'OUTPUT'}, {'kind':'I','name':'h','pin':'BOT','io':'INPUT'}]},
                'right':{'sigtype':'SIGNAL','pins':[{'kind':'I','name':'b','pin':'A','io':'INPUT'}, {'kind':'I','name':'h','pin':'TOP','io':'OUTPUT'}]}},
            'hbt_pins':{'h':{'BOT':{'net':'left','io':'INPUT'},'TOP':{'net':'right','io':'OUTPUT'}}}}

    def key(self,d):
        return canonical_physical(d,'sameB','sameModel')

    def test_incidental_net_and_hbt_names_do_not_consume_another_slot(self):
        data = self.example(); other = copy.deepcopy(data)
        other['instances']['generated_123'] = other['instances'].pop('h')
        for net in other['nets'].values():
            for p in net['pins']:
                if p['name']=='h':p['name']='generated_123'
        other['hbt_pins']['generated_123']=other['hbt_pins'].pop('h')
        other['nets']={'renamed_'+n:v for n,v in other['nets'].items()}
        for p in other['hbt_pins']['generated_123'].values():p['net']='renamed_'+p['net']
        self.assertEqual(self.key(data),self.key(other))

    def test_physical_change_is_distinct(self):
        data = self.example();other = copy.deepcopy(data)
        other['instances']['h']['xy']=[1000,2000]
        self.assertNotEqual(self.key(data),self.key(other))

    def test_HBT_side_connectivity_is_distinct(self):
        data=self.example();other=copy.deepcopy(data)
        for name in ('left','right'):
            other['nets'][name]['pins'][1]['pin']={'BOT':'TOP','TOP':'BOT'}[other['nets'][name]['pins'][1]['pin']]
        other['hbt_pins']['h']['BOT']['net']='right'
        other['hbt_pins']['h']['TOP']['net']='left'
        self.assertNotEqual(self.key(data),self.key(other))

    def test_incomplete_HBT_incidence_is_rejected(self):
        data=self.example();data['nets']['left']['pins'].pop()
        with self.assertRaises(ValueError):self.key(data)


if __name__=='__main__':unittest.main()
