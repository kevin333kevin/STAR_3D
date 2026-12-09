import unittest

from general_reassign.electrical.affected_support import affected_support, trace_manifest


class AffectedSupportTests(unittest.TestCase):
    key = [0, 0, 0, 1, -.9]

    def run_case(self, affected=True, supported=True, extra=()):
        t = {'id': 'p', 'endpoint': 'D', 'affected': affected, 'incidence_complete': True}
        return affected_support([t, *extra], {
            'supported_traces': [t] if supported else [],
            'unsupported_traces': [] if supported else [t]}, {'D': -2}, self.key)

    def test_all_affected_unknown_despite_unchanged_support(self):
        m = [{'id': str(i), 'endpoint': str(i), 'affected': i == 0,
              'incidence_complete': True} for i in range(10)]
        r = affected_support(m, {'supported_traces': m[1:], 'unsupported_traces': m[:1]},
                             {str(i): -1 for i in range(10)}, self.key)
        self.assertEqual(r['status'], 'affected_unknown')
        self.assertEqual(r['supported_affected_debt_fraction'], 0)
        self.assertIsNone(r['local_priority_key_ascending'])

    def test_supported_affected_zero_is_not_unknown(self):
        self.assertEqual(self.run_case()['local_priority_key_ascending'], self.key)
        self.assertEqual(self.run_case(affected=False)['status'], 'no_reported_affected_trace')

    def test_endpoint_dedup_does_not_hide_unknown_tag(self):
        t = {'id': 'other', 'endpoint': 'D', 'affected': True, 'incidence_complete': True}
        r = self.run_case(extra=[t, t])
        self.assertEqual((r['affected_tags'], r['affected_debt_ns']), (2, 2))
        self.assertEqual(r['unknown_affected_endpoint_debt_ns'], 2)
        self.assertEqual(r['fully_supported_affected_endpoint_debt_ns'], 0)
        self.assertEqual(r['local_priority_key_ascending'], self.key)

    def test_off_path_receiver_marks_fixed_driver_trace_affected(self):
        path = {'mode': 'max', 'endpoint': 'reg/D', 'points': [{'pin': 'fixed/Q'}, {'pin': 'reg/D'}]}
        m = trace_manifest([path], {'fixed/Q': 'net', 'reg/D': 'net'}, {'offpath'}, {'net'})
        self.assertTrue(m[0]['affected'])
        self.assertEqual(m[0]['id'], 'path_0')

    def test_preparse_failure_and_incomplete_incidence_retained(self):
        path = {'mode': 'max', 'endpoint': 'D', 'points': [{'pin': 'port'}]}
        m = trace_manifest([path], {}, set(), set())
        r = affected_support(m, {'supported_traces': [], 'unsupported_traces': m}, {'D': -1}, self.key)
        self.assertEqual(r['status'], 'incidence_unknown')
        self.assertIsNone(r['local_priority_key_ascending'])



if __name__ == '__main__':
    unittest.main()
