from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from general_reassign.inventory import parse


class GridInventoryTests(unittest.TestCase):
    def test_actual_grid_shapes_and_origin_survive_master_catalog(self):
        hx = lambda x: x.encode().hex()
        m, pin, layer = map(hx, ('HBT_BOTIN', 'TOP', 'metal11'))
        text = '\n'.join([
            'M\t2000\t0\t0\t40000\t40000', 'DIE\t0\t0\t40000\t40000',
            'TECH_GRID\t10', f'D\t{m}\t2000\t2000\t10\t20',
            f'E\t{m}\t{pin}\tOUTPUT', f'HS\t{m}\t{pin}\t{layer}\t-10\t-20\t1990\t1980',
            f'MASTER\t{m}\t2000\t2000\t\t0\t0\t0\t0\t0',
            f'E\t{m}\t{pin}\tOUTPUT',
        ])
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/'inventory.log'; p.write_text(text); data = parse(p)
        self.assertEqual(data['manufacturing_grid_dbu'], 10)
        master = data['masters']['HBT_BOTIN']
        self.assertEqual(master['origin'], [10, 20])
        self.assertEqual(master['pins']['TOP'], {'io': 'OUTPUT',
            'boxes': [[-10, -20, 1990, 1980]], 'layers': ['metal11']})

    def test_legacy_inventory_does_not_invent_technology_grid(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)/'inventory.log'
            p.write_text('M\t2000\t0\t0\t40000\t40000\nDIE\t0\t0\t40000\t40000\n')
            data = parse(p)
        self.assertNotIn('manufacturing_grid_dbu', data)


if __name__ == '__main__':
    unittest.main()
