"""CPU expectations for the native generation-lifetime fixture."""

import unittest

from native_lifetime_oracle import expected, verify_log

GOOD = """capture current=2 old_a=1 old_b=1 old_a_matches=1 old_b_matches=1 native_distinct=1 cpu_va_distinct=1 gpu_va_distinct=1
phase=new_done old_a=0 old_b=0 new=1 release=deny
new_before=40414243a0a1a2a3a4a5a6a7 PASS
phase=old_a_done old_a=1 old_b=0 new=1 release=deny
phase=all_done old_a=1 old_b=1 new=1 release=allow
old_a_bytes=101112131415161718191a1b PASS
old_b_bytes=101112131415161718191a1b PASS
old_cpu_final=101112131415161718191a1b PASS
new_cpu_final=40414243a0a1a2a3a4a5a6a7 PASS
old_released=1
"""


class NativeLifetimeOracleTests(unittest.TestCase):
    def test_independent_bytes_and_all_users(self):
        verdict = expected()
        self.assertEqual(verdict["bytes"]["old_b_bytes"], "101112131415161718191a1b")
        self.assertEqual(verdict["bytes"]["new_cpu_final"], "40414243a0a1a2a3a4a5a6a7")
        self.assertEqual([phase["release"] for phase in verdict["phases"]], ["deny", "deny", "allow"])
        verify_log(GOOD)

    def test_negative_control_cannot_pass_as_a_positive_result(self):
        unsafe = GOOD.replace("old_a=1 old_b=0 new=1 release=deny",
                              "old_a=1 old_b=0 new=1 release=allow")
        with self.assertRaisesRegex(ValueError, "phase.*old_a_done"):
            verify_log(unsafe)
        verify_log(unsafe, negative_control=True)
        with self.assertRaisesRegex(ValueError, "phase.*old_a_done"):
            verify_log(GOOD, negative_control=True)

    def test_wrong_bytes_identity_or_late_reclamation_are_detected(self):
        for valid, faulty in [
            ("old_b_bytes=101112131415161718191a1b", "old_b_bytes=40414243a0a1a2a3a4a5a6a7"),
            ("old_b_matches=1", "old_b_matches=0"),
            ("old_released=1", "old_released=0"),
        ]:
            with self.subTest(faulty=faulty), self.assertRaises(ValueError):
                verify_log(GOOD.replace(valid, faulty))

    def test_reverse_completion_discriminates_the_other_fence(self):
        reversed_run = GOOD.replace("old_a_done old_a=1 old_b=0", "old_b_done old_a=0 old_b=1")
        verify_log(reversed_run, reverse=True)
        unsafe = reversed_run.replace("old_a=0 old_b=1 new=1 release=deny",
                                      "old_a=0 old_b=1 new=1 release=allow")
        with self.assertRaisesRegex(ValueError, "phase.*old_b_done"):
            verify_log(unsafe, reverse=True)
        verify_log(unsafe, negative_control=True, reverse=True)

    def test_marker_order_matters_for_progress_and_release(self):
        for marker in ("new_before=40414243a0a1a2a3a4a5a6a7 PASS\n", "old_released=1\n"):
            moved = marker + GOOD.replace(marker, "")
            with self.subTest(marker=marker), self.assertRaisesRegex(ValueError, "order"):
                verify_log(moved)
