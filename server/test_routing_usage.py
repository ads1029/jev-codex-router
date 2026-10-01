"""Usage reporting must preserve missing data and price each attempt only once."""
import json
import unittest

import jev_server as j
import report_routing as report


class Usage(unittest.TestCase):
    def test_fragmented_terminal_event_captures_only_token_counters(self):
        raw_usage = {"input_tokens": 1000, "output_tokens": 120, "total_tokens": 1120,
                     "input_tokens_details": {"cached_tokens": 900},
                     "output_tokens_details": {"reasoning_tokens": 100},
                     "private_field": "must not enter telemetry"}
        raw = ("data: " + json.dumps({"type": "response.completed",
               "response": {"id": "r", "usage": raw_usage}}) + "\n\n").encode()
        marker = j.SummaryMarker("")
        for at in range(0, len(raw), 13):
            marker.feed(raw[at:at + 13])
        marker.flush()
        self.assertEqual(marker.terminal_type, "response.completed")
        self.assertEqual(marker.usage, {
            "input_tokens": 1000, "output_tokens": 120, "total_tokens": 1120,
            "cached_input_tokens": 900, "reasoning_tokens": 100,
        })

    def test_missing_usage_is_not_a_free_call(self):
        self.assertIsNone(j.usage_counts(None))
        self.assertIsNone(j.usage_counts({"input_tokens": True, "output_tokens": -1}))
        self.assertIsNone(report.token_credits(j.LUNA, {"input_tokens": 1000, "output_tokens": 1}))

    def test_reasoning_is_not_billed_twice(self):
        usage = {"input_tokens": 1_000_000, "cached_input_tokens": 800_000,
                 "output_tokens": 100_000, "reasoning_tokens": 90_000}
        self.assertIsNone(report.token_credits(j.SOL, usage))
        self.assertIsNone(report.token_credits(j.LUNA, usage))
        self.assertEqual(report.token_credits("gpt-5.6-sol", usage), 78.0)
        self.assertEqual(report.token_credits("gpt-5.6-luna", usage), 4.4)

    def test_retries_count_and_external_fallback_does_not_inflate_native_savings(self):
        usage = {"input_tokens": 1_000_000, "cached_input_tokens": 0, "output_tokens": 0}
        entries = [{"attempts": [
            {"model": "gpt-5.6-luna", "speed": "default", "status": 500, "usage": usage},
            {"model": "gpt-5.6-sol", "speed": "default", "status": 200, "usage": usage},
            {"model": j.ASTRA, "speed": "default", "status": 429, "usage": None},
            {"model": "external", "speed": "default", "status": 200, "usage": usage},
        ]}, {"model": j.LUNA}]
        result = report.measured_usage(entries)
        self.assertEqual(result["native_attempts"], 3)
        self.assertEqual(result["priced_attempts"], 2)
        self.assertEqual(result["unknown_attempts"], 1)
        self.assertEqual(result["legacy_calls_without_attempts"], 1)
        self.assertEqual(result["routed_credits"], 105.0)
        self.assertEqual(result["all_sol_credits"], 200.0)
        self.assertEqual(result["all_astra_credits"], 500.0)

    def test_historical_fast_calls_keep_their_api_surcharge(self):
        for model in j.TIERS:
            self.assertAlmostEqual(report.turn_cost(model, speed="priority"),
                                   2 * report.turn_cost(model, speed="default"))
            self.assertAlmostEqual(report.turn_cost(model, speed="fast"),
                                   2 * report.turn_cost(model, speed="default"))

    def test_six_one_api_prices_are_distinct_from_historical_six(self):
        self.assertEqual(report.PRICES[j.SOL], (2.0, 10.0, 0.1, 2.5))
        self.assertEqual(report.PRICES["gpt-6-sol"], (2.0, 10.0, 0.2, 2.5))
        self.assertEqual(report.PRICES[j.LUNA], (0.1, 0.5, 0.01, 0.125))
        self.assertEqual(report.PRICES["gpt-5.6-sol"], (4.0, 20.0, 0.4, 5.0))
        self.assertEqual(report.PRICES["gpt-5.6-luna"], (0.2, 1.2, 0.02, 0.25))
        attempts = [{"attempts": [{"model": j.SOL, "speed": "default",
                                  "usage": {"input_tokens": 1000,
                                            "cached_input_tokens": 0,
                                            "output_tokens": 0}}]}]
        result = report.measured_usage(attempts)
        self.assertEqual((result["native_attempts"], result["priced_attempts"],
                          result["unknown_attempts"]), (1, 0, 1))


if __name__ == "__main__":
    unittest.main()
