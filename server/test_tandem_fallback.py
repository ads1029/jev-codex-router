"""Coordinator state, identity, locking, and strict native-failure behavior."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

import jev_server as jev
from thread_state import ThreadState


USER_STEP = {"step_type": "user_turn", "digest": "", "errored": False}
TOOL_STEP = {"step_type": "tool_step", "digest": "tests passed", "errored": False}
SIGNALS = {"has_image": False, "n_items": 1}


class Identity(unittest.TestCase):
    def test_codex_metadata_defines_task_and_root_turn(self):
        headers = {"x-codex-turn-metadata": json.dumps({
            "thread_id": "main-1", "root_turn_id": "turn-2"
        })}
        self.assertEqual(jev.request_identity(headers, {})["kind"], "main")
        self.assertEqual(jev.request_identity(headers, {})["thread_id"], "main-1")
        self.assertEqual(jev.request_identity(headers, {})["root_turn_id"], "turn-2")

    def test_subagent_header_and_parent_are_retained(self):
        headers = {"thread-id": "child", "x-openai-subagent": "worker",
                   "x-codex-parent-thread-id": "parent"}
        identity = jev.request_identity(headers, {})
        self.assertEqual(identity["kind"], "subagent")
        self.assertEqual(identity["parent_thread_id"], "parent")

    def test_header_forwarding_is_allowlisted(self):
        result = jev.forward_headers({
            "Authorization": "secret", "thread-id": "t", "session-id": "s",
            "x-client-request-id": "r", "x-codex-new-field": "yes",
            "x-openai-subagent": "worker", "X-Unrelated": "no",
        })
        self.assertNotIn("Authorization", result)
        self.assertNotIn("X-Unrelated", result)
        self.assertEqual(result["x-codex-new-field"], "yes")


class CoordinatorState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = ThreadState(os.path.join(self.tmp.name, "routes.sqlite3"))
        self.patch = mock.patch.object(jev, "_thread_state", self.state)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    @staticmethod
    def identity(thread="main", turn="turn-1", kind="main", parent=None):
        return {"thread_id": thread, "root_turn_id": turn, "kind": kind,
                "parent_thread_id": parent, "subagent_type": "worker" if kind == "subagent" else None}

    def test_main_decides_once_per_root_turn_and_keeps_sol(self):
        first = {"answers": {"main_effort": {"choice": "high", "confidence": 0.9}}}
        with mock.patch.object(jev, "call_jev_routed", return_value=first) as judge:
            route1 = jev.resolve_route(self.identity(), "complex task", "plan", SIGNALS, USER_STEP, key="k")
            route2 = jev.resolve_route(self.identity(), "complex task", "plan", SIGNALS, TOOL_STEP, key="k")
        self.assertEqual((route1["model"], route1["effort"]), (jev.SOL, "high"))
        self.assertEqual(route2["gate"], "cached_main_turn")
        self.assertEqual(judge.call_count, 1)

    def test_new_main_turn_can_change_effort_but_not_model(self):
        answers = [
            {"answers": {"main_effort": {"choice": "high", "confidence": 1}}},
            {"answers": {"main_effort": {"choice": "low", "confidence": 1}}},
        ]
        with mock.patch.object(jev, "call_jev_routed", side_effect=answers):
            high = jev.resolve_route(self.identity(turn="a"), "plan", "", SIGNALS, USER_STEP, key="k")
            low = jev.resolve_route(self.identity(turn="b"), "format result", "", SIGNALS, USER_STEP, key="k")
        self.assertEqual((high["model"], high["effort"]), (jev.SOL, "high"))
        self.assertEqual((low["model"], low["effort"]), (jev.SOL, "low"))

    def test_existing_5_6_main_thread_keeps_model_across_policy_upgrade(self):
        self.state.save("main", "main", "gpt-5.6-sol", "high", "old")
        response = {"answers": {"main_effort": {"choice": "low", "confidence": 1}}}
        with mock.patch.object(jev, "call_jev_routed", return_value=response):
            result = jev.resolve_route(self.identity(turn="new"), "format result", "", SIGNALS,
                                       USER_STEP, key="k")
        self.assertEqual((result["model"], result["effort"]), ("gpt-5.6-sol", "low"))
        self.assertEqual(self.state.get("main")["model"], "gpt-5.6-sol")

    def test_existing_6_main_thread_keeps_model_after_sol_6_1_upgrade(self):
        self.state.save("main", "main", "gpt-6-sol", "high", "old")
        response = {"answers": {"main_effort": {"choice": "low", "confidence": 1}}}
        with mock.patch.object(jev, "call_jev_routed", return_value=response):
            result = jev.resolve_route(self.identity(turn="new"), "format result", "", SIGNALS,
                                       USER_STEP, key="k")
        self.assertEqual((result["model"], result["effort"]), ("gpt-6-sol", "low"))
        self.assertEqual(self.state.get("main")["model"], "gpt-6-sol")

    def test_existing_5_6_main_thread_keeps_model_on_jev_failure(self):
        self.state.save("main", "main", "gpt-5.6-sol", "xhigh", "old")
        with mock.patch.object(jev, "call_jev_routed", side_effect=TimeoutError):
            result = jev.resolve_route(self.identity(turn="new"), "continue", "", SIGNALS,
                                       USER_STEP, key="k")
        self.assertEqual((result["model"], result["effort"]), ("gpt-5.6-sol", "xhigh"))

    def test_missing_root_id_reroutes_user_turn_but_not_tool_continuation(self):
        response = {"answers": {"main_effort": {"choice": "high", "confidence": 1}}}
        identity = self.identity(turn="unknown")
        with mock.patch.object(jev, "call_jev_routed", return_value=response) as judge:
            jev.resolve_route(identity, "first", "", SIGNALS, USER_STEP, key="k")
            jev.resolve_route(identity, "next user turn", "", SIGNALS, USER_STEP, key="k")
            jev.resolve_route(identity, "next user turn", "", SIGNALS, TOOL_STEP, key="k")
        self.assertEqual(judge.call_count, 2)

    def test_subagent_route_is_locked_across_later_requests(self):
        response = {"answers": {"subagent_route": {"choice": "astra:medium", "confidence": 0.9}}}
        identity = self.identity("child", "c1", "subagent", "main")
        with mock.patch.object(jev, "call_jev_routed", return_value=response) as judge:
            first = jev.resolve_route(identity, "independent architecture review", "", SIGNALS, USER_STEP, key="k")
            second = jev.resolve_route({**identity, "root_turn_id": "c2"}, "continue", "", SIGNALS, USER_STEP, key="k")
        self.assertEqual((first["model"], first["effort"]), (jev.ASTRA, "medium"))
        self.assertEqual(second["gate"], "locked_subagent")
        self.assertEqual(judge.call_count, 1)

    def test_jev_error_reuses_main_effort_and_new_subagent_uses_sol_medium(self):
        self.state.save("main", "main", jev.SOL, "xhigh", "old")
        with mock.patch.object(jev, "call_jev_routed", side_effect=TimeoutError):
            main = jev.resolve_route(self.identity(turn="new"), "continue", "deep plan", SIGNALS, USER_STEP, key="k")
            sub = jev.resolve_route(self.identity("child", "c", "subagent", "main"), "work", "", SIGNALS, USER_STEP, key="k")
        self.assertEqual((main["model"], main["effort"]), (jev.SOL, "xhigh"))
        self.assertEqual((sub["model"], sub["effort"]), (jev.SOL, "medium"))

    def test_route_survives_state_object_restart(self):
        self.state.save("child", "subagent", jev.TERRA, "medium", "one", "main")
        reopened = ThreadState(self.state.path)
        self.assertEqual(reopened.get("child")["model"], jev.TERRA)
        self.assertEqual(reopened.get("child")["parent_thread_id"], "main")

    def test_corrupt_database_is_quarantined_and_recreated(self):
        path = os.path.join(self.tmp.name, "broken.sqlite3")
        with open(path, "wb") as fh:
            fh.write(b"not sqlite")
        repaired = ThreadState(path)
        repaired.save("main", "main", jev.SOL, "medium", "turn")
        self.assertEqual(repaired.get("main")["effort"], "medium")
        self.assertTrue(any(name.startswith("broken.sqlite3.corrupt-")
                            for name in os.listdir(self.tmp.name)))

    def test_concurrent_subagents_keep_independent_rows(self):
        errors = []
        def save(index):
            try:
                self.state.save(f"child-{index}", "subagent", jev.TERRA,
                                "medium", f"turn-{index}", "main")
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=save, args=(index,)) for index in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertTrue(all(self.state.get(f"child-{index}")["parent_thread_id"] == "main"
                            for index in range(12)))

    def test_display_claim_is_atomic_persistent_and_tool_only_can_release(self):
        outcomes = []

        def claim(index):
            outcomes.append((index, self.state.claim_display(
                "main", "turn", f"request-{index}")))

        threads = [threading.Thread(target=claim, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(accepted for _index, accepted in outcomes), 1)
        winner = next(index for index, accepted in outcomes if accepted)
        self.assertTrue(self.state.finish_display("main", "turn", f"request-{winner}", False))
        self.assertTrue(self.state.claim_display("main", "turn", "visible-request"))
        self.assertTrue(self.state.finish_display("main", "turn", "visible-request", True))
        reopened = ThreadState(self.state.path)
        self.assertFalse(reopened.claim_display("main", "turn", "duplicate"))

    def test_stale_unemitted_display_claim_is_recovered_after_restart(self):
        self.assertTrue(self.state.claim_display("main", "turn", "dead-owner"))
        with sqlite3.connect(self.state.path) as conn:
            conn.execute(
                "UPDATE display_claims SET updated_at = 0 WHERE thread_id = ?",
                ("main",),
            )
        restarted = ThreadState(self.state.path)
        self.assertTrue(restarted.claim_display(
            "main", "turn", "new-owner", stale_after=1
        ))
        self.assertTrue(restarted.finish_display(
            "main", "turn", "new-owner", emitted=True
        ))
        self.assertFalse(restarted.claim_display(
            "main", "turn", "third-owner", stale_after=0
        ))

    def test_subagent_route_is_recorded_against_parent_root_turn(self):
        self.state.save("main", "main", jev.SOL, "high", "root-7")
        answer = {"answers": {"subagent_route": {
            "choice": "luna:xhigh", "confidence": 0.9,
        }}}
        identity = self.identity("child", "child-turn", "subagent", "main")
        identity["subagent_type"] = "explorer"
        with mock.patch.object(jev, "call_jev_routed", return_value=answer):
            result = jev.resolve_route(identity, "inspect repository", "", SIGNALS,
                                       USER_STEP, key="k")
        rows = self.state.delegations_for("main", "root-7")
        self.assertEqual(result["parent_root_turn_id"], "root-7")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["model"], rows[0]["effort"]),
                         (jev.LUNA, "xhigh"))
        self.assertEqual(rows[0]["subagent_type"], "explorer")

    def test_delegations_are_isolated_by_parent_root_turn(self):
        self.state.record_delegation("c1", "main", "r1", jev.TERRA, "medium")
        self.state.record_delegation("c2", "main", "r2", jev.ASTRA, "medium")
        self.state.record_delegation("c3", "other", "r1", jev.LUNA, "high")
        self.assertEqual([row["child_thread_id"] for row in
                          self.state.delegations_for("main", "r1")], ["c1"])


class NativeFailurePolicy(unittest.TestCase):
    def test_compact_marker_maps_to_native_responses_endpoint(self):
        self.assertEqual(jev.native_responses_path("/v1/responses/compact"),
                         "/v1/responses")
        self.assertEqual(jev.native_responses_path("/responses/compact/"),
                         "/v1/responses")
        self.assertEqual(jev.native_responses_path("/v1/responses"),
                         "/v1/responses")
        self.assertEqual(jev.native_responses_path("/responses/background"),
                         "/v1/responses/background")

    def test_jev_route_overrides_codex_ui_reasoning_strength(self):
        payload = {"model": "jev/auto", "reasoning": {"effort": "max"},
                   "service_tier": "fast", "stream": False}
        jev.apply_effective_route(payload, jev.SOL, "low")
        self.assertEqual(payload["model"], jev.SOL)
        self.assertEqual(payload["reasoning"]["effort"], "low")
        self.assertEqual(payload["service_tier"], "default")
        self.assertTrue(payload["stream"])

    def test_no_external_models_are_routing_targets(self):
        source = Path(jev.__file__).read_text(encoding="utf-8")
        self.assertNotIn("opencode-go/", source)


if __name__ == "__main__":
    unittest.main()
