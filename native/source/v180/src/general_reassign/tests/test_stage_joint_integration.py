import unittest

from general_reassign.joint_partition import generate_joint_partition_descriptors
from general_reassign.tests.test_joint_partition import fixture, SUFFIXES


class StageJointIntegrationTests(unittest.TestCase):
    def test_native_stage_pin_join_admits_low_coverage_slow_driver(self):
        data, _ = fixture()
        data['instances'].update({n: {'master': 'BUF_upper'} for n in ('slow', 'sink')})
        data['nets']['slow_net'] = {'sigtype': 'SIGNAL', 'pins': [
            {'kind': 'I', 'name': 'slow', 'pin': 'Y', 'io': 'OUTPUT'},
            {'kind': 'I', 'name': 'sink', 'pin': 'A', 'io': 'INPUT'}]}
        def path(driver, receiver, endpoint, delay, slack):
            def point(name, pin, increment):
                return {'instance': name, 'master': data['instances'][name]['master'],
                        'pin_name': name+'/'+pin, 'delay_ns': increment}
            return {'mode': 'max', 'endpoint': endpoint, 'slack_ns': slack,
                    'cells': [driver, receiver], 'arcs': [
                        {'instance': None, 'master': 'in', 'pin_name': 'input', 'delay_ns': 0},
                        point(driver, 'A', .001), point(driver, 'Y', delay),
                        point(receiver, 'A', .001), point(receiver, 'Y', .001),
                        {'instance': None, 'master': 'out', 'pin_name': endpoint, 'delay_ns': .001}]}
        paths = [path('d', 'r1', f'e{i}', .01, -.5) for i in range(6)]
        paths.append(path('slow', 'sink', 'worst', .5, -1))
        endpoints = {p['endpoint']: p['slack_ns'] for p in paths}
        eligible = {'d', 'r1', 'r2', 'slow', 'sink'}
        rows = generate_joint_partition_descriptors(data, paths, endpoints, eligible, SUFFIXES,
            {'max_windows': 2, 'window_selection': 'stage_exposure_split'})
        windows = {r['joint_partition_evidence']['driver']:
                   r['joint_partition_evidence']['window_selection_lane'] for r in rows}
        self.assertEqual(windows, {'d': 'coverage', 'slow': 'wns'})
        slow = next(r for r in rows if r['joint_partition_evidence']['driver'] == 'slow')
        self.assertEqual(slow['joint_partition_evidence']['driver_pin'], 'slow/Y')
        self.assertGreater(slow['joint_partition_evidence']['window_stage_exposure']['wns_exposure'], .99)


if __name__ == '__main__':
    unittest.main()
