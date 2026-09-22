"""Contracts for the Sol coordinator and seven locked sub-agent routes."""
import copy
import unittest

from routing_policy import (
    ASTRA, LUNA, MAIN_EFFORTS, SOL, SUBAGENT_ROUTES, TERRA,
    main_decision_from_answers, route, subagent_decision_from_answers,
)


def answer(name, choice, choices):
    probabilities = {key: 0.0 for key in choices}
    probabilities[choice] = 1.0
    return {name: {"choice": choice, "confidence": 0.4,
                   "probabilities": probabilities}}


class MainPolicy(unittest.TestCase):
    def test_all_four_main_efforts_keep_sol(self):
        for effort in MAIN_EFFORTS:
            decision = main_decision_from_answers(answer("main_effort", effort, MAIN_EFFORTS))
            self.assertEqual((decision["model"], decision["effort"]), (SOL, effort))
            self.assertEqual(route(SOL, effort), (SOL, effort, "default", "apply"))

    def test_main_rejects_max_and_other_models(self):
        with self.assertRaises(ValueError):
            main_decision_from_answers({"main_effort": {"choice": "max"}})
        for model, effort in ((LUNA, "low"), (TERRA, "high"), (ASTRA, "high")):
            with self.assertRaises(ValueError):
                route(model, effort)


class SubagentPolicy(unittest.TestCase):
    def test_exactly_seven_templates_are_accepted(self):
        self.assertEqual(len(SUBAGENT_ROUTES), 7)
        for choice, expected in SUBAGENT_ROUTES.items():
            decision = subagent_decision_from_answers(
                answer("subagent_route", choice, SUBAGENT_ROUTES))
            self.assertEqual((decision["model"], decision["effort"]), expected)
            self.assertEqual(route(*expected), (*expected, "default", "apply"))

    def test_disallowed_templates_are_rejected(self):
        for pair in ((LUNA, "medium"), (TERRA, "high"),
                     (ASTRA, "high"), (ASTRA, "xhigh"), (ASTRA, "max")):
            with self.assertRaises(ValueError):
                route(*pair)

    def test_confidence_is_diagnostic_only(self):
        raw = answer("subagent_route", "luna:high", SUBAGENT_ROUTES)
        raw["subagent_route"]["confidence"] = None
        decision = subagent_decision_from_answers(raw)
        self.assertEqual((decision["model"], decision["effort"]), (LUNA, "high"))
        self.assertIsNone(decision["confidence"])

    def test_invalid_probability_distribution_is_rejected(self):
        raw = answer("subagent_route", "sol:medium", SUBAGENT_ROUTES)
        broken = copy.deepcopy(raw)
        broken["subagent_route"]["probabilities"] = {"sol:medium": 1.0}
        with self.assertRaises(ValueError):
            subagent_decision_from_answers(broken)


if __name__ == "__main__":
    unittest.main()
