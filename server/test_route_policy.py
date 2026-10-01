"""Contracts for the Sol coordinator and six locked sub-agent routes."""
import copy
import json
import os
import tempfile
import unittest

import routing_policy as policy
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
    def test_new_policy_uses_available_6_models_without_inventing_terra_6(self):
        self.assertEqual(SOL, "gpt-6.1-sol")
        self.assertEqual(LUNA, "gpt-6-luna")
        self.assertEqual(TERRA, "gpt-5.6-terra")  # Legacy sessions only.
        self.assertNotIn(TERRA, policy.MODEL_PROFILES)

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
    def test_exactly_six_templates_are_accepted(self):
        self.assertEqual(len(SUBAGENT_ROUTES), 6)
        for choice, expected in SUBAGENT_ROUTES.items():
            decision = subagent_decision_from_answers(
                answer("subagent_route", choice, SUBAGENT_ROUTES))
            self.assertEqual((decision["model"], decision["effort"]), expected)
            self.assertEqual(route(*expected), (*expected, "default", "apply"))

    def test_disallowed_templates_are_rejected(self):
        for pair in ((LUNA, "medium"), (TERRA, "medium"), (TERRA, "high"),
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


class EditablePolicy(unittest.TestCase):
    def setUp(self):
        self.original = policy.policy_document()

    def tearDown(self):
        policy.apply_policy(self.original)

    def test_policy_round_trip_is_atomic_and_reloadable(self):
        changed = copy.deepcopy(self.original)
        changed["version"] = "test-policy"
        changed["main"]["efforts"].pop("xhigh")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "policy.json")
            saved = policy.save_policy(changed, path)
            self.assertEqual(saved["version"], "test-policy")
            self.assertEqual(policy.MAIN_EFFORTS, ("low", "medium", "high"))
            with open(path, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), changed)
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")

    def test_policy_rejects_unsupported_or_duplicate_routes(self):
        bad = copy.deepcopy(self.original)
        bad["subagents"]["routes"]["astra:high"] = {
            "model": ASTRA, "effort": "high", "description": "invalid"
        }
        with self.assertRaisesRegex(ValueError, "unsupported"):
            policy.validate_policy(bad)
        duplicate = copy.deepcopy(self.original)
        duplicate["subagents"]["routes"]["other:medium"] = {
            "model": SOL, "effort": "medium", "description": "duplicate"
        }
        with self.assertRaisesRegex(ValueError, "duplicate"):
            policy.validate_policy(duplicate)
        wrong_role = copy.deepcopy(self.original)
        wrong_role["subagents"]["routes"]["sol:low"] = {
            "model": SOL, "effort": "low", "description": "main-only effort"
        }
        with self.assertRaisesRegex(ValueError, "unsupported"):
            policy.validate_policy(wrong_role)

    def test_main_model_and_max_remain_hard_blocked(self):
        bad_model = copy.deepcopy(self.original)
        bad_model["main"]["model"] = ASTRA
        with self.assertRaisesRegex(ValueError, "must remain"):
            policy.validate_policy(bad_model)
        bad_effort = copy.deepcopy(self.original)
        bad_effort["main"]["efforts"]["max"] = "too much"
        with self.assertRaisesRegex(ValueError, "capability"):
            policy.validate_policy(bad_effort)

    def test_expected_route_enabled_respects_role_and_active_subset(self):
        self.assertTrue(policy.expected_route_enabled("main", SOL, "low"))
        self.assertFalse(policy.expected_route_enabled("subagent", SOL, "low"))
        changed = copy.deepcopy(self.original)
        changed["main"]["efforts"].pop("low")
        policy.apply_policy(changed)
        self.assertFalse(policy.expected_route_enabled("main", SOL, "low"))


if __name__ == "__main__":
    unittest.main()
