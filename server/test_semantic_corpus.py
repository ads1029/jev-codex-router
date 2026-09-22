"""Static quality gates for the human-labelled semantic routing corpus."""
import json
from pathlib import Path
import unittest

from routing_policy import ASTRA, MAIN_EFFORTS, SOL, SUBAGENT_ROUTES, route


CORPUS = Path(__file__).resolve().parents[1] / "poc" / "tasks.json"


class SemanticCorpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = json.loads(CORPUS.read_text(encoding="utf-8"))

    def test_ids_are_unique_and_fixtures_are_valid(self):
        self.assertEqual(len({task["id"] for task in self.tasks}), len(self.tasks))
        for task in self.tasks:
            with self.subTest(task=task["id"]):
                self.assertIn(task["role"], ("main", "subagent"))
                self.assertTrue(task["text"].strip())
                self.assertTrue(task["principle"].strip())
                expected = task["expect"]
                route(expected["model"], expected["effort"])

    def test_main_corpus_covers_every_effort_and_never_changes_model(self):
        main = [task for task in self.tasks if task["role"] == "main"]
        self.assertEqual({task["expect"]["effort"] for task in main}, set(MAIN_EFFORTS))
        self.assertEqual({task["expect"]["model"] for task in main}, {SOL})

    def test_subagent_corpus_covers_every_allowed_template(self):
        observed = {
            (task["expect"]["model"], task["expect"]["effort"])
            for task in self.tasks if task["role"] == "subagent"
        }
        self.assertEqual(observed, set(SUBAGENT_ROUTES.values()))

    def test_control_turns_include_inherited_context(self):
        controls = [task for task in self.tasks if task["text"] == "继续"]
        self.assertGreaterEqual(len(controls), 2)
        self.assertTrue(all(task.get("previous_assistant") for task in controls))
        self.assertGreater(len({task["expect"]["effort"] for task in controls}), 1)

    def test_astra_examples_are_explicit_escalations_only(self):
        astra = [task for task in self.tasks if task["expect"]["model"] == ASTRA]
        self.assertTrue(astra)
        self.assertTrue(all(task["role"] == "subagent" for task in astra))
        self.assertTrue(all("升级" in task["text"] for task in astra))


if __name__ == "__main__":
    unittest.main()
