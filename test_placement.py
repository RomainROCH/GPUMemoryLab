"""Check device-local admission against the same authoritative bytes."""

import unittest
from unittest.mock import patch

from gpumemorylab import ObservationMismatch
from placement_probe import evaluate, scenario


class PlacementTests(unittest.TestCase):
    def test_refusal_keeps_the_old_reader_and_new_bytes(self):
        for budget, uploads, system, local, refused, peak in [
            (0, 0, 16, 0, 2, 0), (3, 0, 16, 0, 2, 0),
            (4, 4, 12, 4, 1, 4), (7, 4, 12, 4, 1, 4),
            (8, 8, 0, 16, 0, 8),
        ]:
            with self.subTest(budget=budget):
                result = evaluate(budget, repeats=3)
                self.assertEqual((result["upload_bytes"], result["system_consumer_bytes"],
                                  result["local_consumer_bytes"], result["refusals"],
                                  result["peak_local_bytes"]),
                                 (uploads, system, local, refused, peak))
                self.assertEqual(result["blocked_steps"], 1)
                self.assertEqual(result["verified_reads"], 4)

    def test_stale_local_fallback_fails_the_byte_oracle(self):
        trace, refused, peak = scenario(4, 3)
        for event in trace:
            if event.get("ticket", "").startswith("read-new-"):
                event["source"] = "local-old"
        with patch("placement_probe.scenario", return_value=(trace, refused, peak)):
            with self.assertRaisesRegex(ObservationMismatch, "expected 'a0a1a2a3'"):
                evaluate(4, repeats=3)

    def test_invalid_budget_rejected(self):
        with self.assertRaises(ValueError):
            evaluate(-1)
