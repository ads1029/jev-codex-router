"""Core request-state and Responses relay regression tests."""
import json
import os
import stat
import tempfile
import unittest
from unittest import mock

import jev_server as jev


class ResponseIdContinuity(unittest.TestCase):
    CREATED = b'data: {"type":"response.created","response":{"id":"resp_created"}}\n\n'

    def test_terminal_event_keeps_announced_id(self):
        terminal = b'data: {"type":"response.completed","response":{"id":"other"}}\n\n'
        marker = jev.SummaryMarker("")
        stream = marker.feed(self.CREATED) + marker.feed(terminal) + marker.flush()
        events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: {")]
        self.assertEqual([event["response"]["id"] for event in events],
                         ["resp_created", "resp_created"])

    def test_reasoning_marker_is_appended(self):
        raw = (b'data: {"type":"response.reasoning_summary_text.delta",'
               b'"item_id":"r","summary_index":0,"delta":"thought"}\n\n'
               b'data: {"type":"response.reasoning_summary_text.done",'
               b'"item_id":"r","summary_index":0,"text":"thought"}\n\n')
        marker = jev.SummaryMarker(" [sol:high]")
        out = marker.feed(raw) + marker.flush()
        self.assertIn("thought [sol:high]", out)


class JevTaskInput(unittest.TestCase):
    @staticmethod
    def user(text):
        return {"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": text}]}

    def test_machine_envelopes_do_not_hide_user_request(self):
        text = ("<environment_context><cwd>/tmp</cwd></environment_context>\n"
                "Continue the complex verification")
        task = jev.extract({"input": [self.user(text)]})[0]
        self.assertEqual(task, "Continue the complex verification")

    def test_long_task_keeps_head_and_tail(self):
        task = jev.extract({"input": [self.user("head " + "x" * 1000 + " tail") ]})[0]
        self.assertLessEqual(len(task), jev.TASK_CHARS)
        self.assertTrue(task.startswith("head"))
        self.assertTrue(task.endswith("tail"))

    def test_tool_result_and_recent_intent_are_bounded(self):
        payload = {"input": [
            self.user("continue"),
            {"type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "next action " * 100}]},
            {"type": "function_call_output", "call_id": "c", "output": "ok\n" * 1000},
        ]}
        task, assistant, signals = jev.extract(payload)
        state = jev.jev_state(task, assistant, signals, jev.classify(payload))
        self.assertLessEqual(len(state["previous_assistant"]), 240)
        self.assertLessEqual(len(state["step"]["last_tool_output_tail"]), jev.DIGEST_CHARS)


class KeyBoundary(unittest.TestCase):
    def test_key_requires_exact_mode_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, ".jev.env")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("TYPESAFE_API_KEY=fixture\n")
            with mock.patch.object(jev, "ENV_PATH", path):
                os.chmod(path, 0o644)
                self.assertEqual(jev.load_key(), "")
                os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
                self.assertEqual(jev.load_key(), "fixture")


if __name__ == "__main__":
    unittest.main()
