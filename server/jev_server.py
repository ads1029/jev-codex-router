#!/usr/bin/env python3
"""Jev coordinator router on 127.0.0.1:4321 for Codex Router.

Receives Responses requests destined for the "jev/auto" model (the Codex
Router's "jev" generic provider), asks Jev (TypeSafe System One) for a tier
and a thinking depth, applies the routing policy, then relays to the Codex
Router's local caller edge (native session sharing enabled) — with no format
conversion: Responses in, Responses out, SSE relayed verbatim.

New Main tasks are served by GPT-6.1 Sol. Jev chooses low, medium, high, or
xhigh once per root turn. A sub-agent is assigned one of six allowed
model/effort templates on its first request and keeps that route for its task.
Confidence is diagnostic only. Jev failures keep the previous main effort, or
fall back to Sol medium for a new task/sub-agent.

Per-call awareness (v2): every request is classified as a fresh user turn, a
tool-step continuation, or other. Tool-steps carry a digest of the last tool
output and its tool name into the Jev state, so Jev routes THIS step
(mechanical continuation, standard next action, or frontier-worthy) instead
of re-judging the session's original prompt. On live sessions (7 days):
~92% of model calls are tool-steps — ~74% of the money weight.

Input handling (v3): Jev sees the current ask, never the thread — the task is
Codex's last user text, with Codex's own machine-generated envelopes stripped
(goal context, plugin catalog, environment, skills) and clipped to the
calibrated 500 chars as head+tail, because Codex appends the real tail after
its own blocks. Thread length never reaches the judge: extract() keeps one tail
item, the assistant side is bounded to 240 chars, and the only thread-sized
number (n_items) stays in the local log instead of the Jev state.
Live data (4 516 calls): 1 291 (29%) had sent Jev nothing but a
`<codex_internal_context source="goal">` block (~6.4k chars, p50) and 23 more
only a `<recommended_plugins>` catalog — the head-clip stopped inside the
envelope, so the user's actual request was never judged.

Fail-open: any Jev error preserves the established route; a new identity uses
Sol medium. Kill switch: ~/.codex/codex-router/jev-router.off skips Jev.
Shadow: file ~/.codex/codex-router/jev-router.shadow → decide and log the
route, but serve plain astra (quality-neutral data collection).
Debug: file ~/.codex/codex-router/jev-router.debug → dump request shapes
(jev-router-debug.jsonl) and raw response streams (jev-router-debug-stream.log).
Display: streamed reasoning summaries get the routed tag appended in place
( · 🧠sol:low · ) so the Codex thread shows the picked model per call.
The stream rewriter also keeps one response id across the relay.
Non-stream callers (auto-compaction checkpoints, litellm non-stream path)
receive the SSE stream reassembled into a single JSON response object.
Balance: sufficient capability and effort for the next decision, including
compaction. Capability profiles are priors; outcome quality requires evaluation.
Log: ~/.codex/codex-router/jev-router-live.jsonl

Native quota and rate-limit failures are returned unchanged. The router never
switches a locked task to an external model.
"""
import codecs
import http.client
import json
import mimetypes
import os
import re
import stat
import sys
import threading
import time
import urllib.request
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import routing_policy as policy
from routing_policy import ASTRA, EFFORTS, LUNA, SOL, TERRA, TIERS
from thread_state import ThreadState


def __getattr__(name):
    """Compatibility view for tests/local imports of reloadable policy fields."""
    if name in {"POLICY_VERSION", "MAIN_QUESTIONS", "SUBAGENT_QUESTIONS",
                "MAIN_EFFORTS", "SUBAGENT_ROUTES", "MAIN_MODEL"}:
        return getattr(policy, name)
    raise AttributeError(name)

HOME = os.path.expanduser("~")
STATE = os.path.join(HOME, ".codex", "codex-router")
ENV_PATH = os.path.join(HOME, ".jev.env")
CALLER_SECRET_PATH = os.path.join(STATE, "caller-secret")
OFF_PATH = os.path.join(STATE, "jev-router.off")
SHADOW_PATH = os.path.join(STATE, "jev-router.shadow")
DEBUG_PATH = os.path.join(STATE, "jev-router.debug")
# Opt-in route header on each assistant text message. Presentation metadata is
# removed from replayed history, including legacy trailing signatures.
SIGNATURE_PATH = os.path.join(STATE, "jev-router.signature")
LOG_PATH = os.path.join(STATE, "jev-router-live.jsonl")
STATE_DB_PATH = os.environ.get(
    "JEV_ROUTER_STATE_DB", os.path.join(STATE, "jev-router-state.sqlite3")
)

def _port(name, default):
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        value = default
    return value if 1 <= value <= 65535 else default


LISTEN = ("127.0.0.1", _port("JEV_ROUTER_PORT", 4321))
ROUTER = ("127.0.0.1", _port("CODEX_ROUTER_PORT", 4202))

DISPLAY_NAME = "Jev Codex Router"
VERSION = "2.0"

API = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-latest"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_ROOT = os.path.join(REPO_ROOT, "web")
TEST_CORPUS_PATH = os.path.join(REPO_ROOT, "poc", "tasks.json")
TEST_SUITE_MAX_REPEATS = 3
TEST_SUITE_MAX_BYTES = 32 * 1024
_test_suite_lock = threading.Lock()
_policy_update_lock = threading.Lock()


# Generic ask surface (POST /ask): a thin typed pass-through to System One for
# callers that own their question set — the in-app browser chooser is the first
# one. No routing policy, no logging of the caller's state.
ASK_PATHS = ("/ask", "/v1/ask")
ASK_MAX_BYTES = 256 * 1024
ASK_MAX_STATE_CHARS = 120_000
ASK_MAX_QUESTIONS = 40
ASK_TIMEOUT = 15.0
ASK_TYPES = ("noul", "choice", "score")

# Used only to recognize native quota failures so their body can be relayed
# unchanged. It never triggers a retry or model switch.
QUOTA_RX = re.compile(
    r"(?i)(rate[ _-]?limit|out_of_usage|usage limit|hit your usage|insufficient_quota|quota)")

FORWARD_HEADERS = (
    "openai-beta", "originator", "session-id", "session_id", "thread-id",
    "traceparent", "tracestate", "x-client-request-id", "x-codex-beta-features",
    "x-codex-installation-id", "x-codex-parent-thread-id", "x-codex-turn-metadata",
    "x-codex-turn-state", "x-codex-window-id", "x-oai-attestation",
    "x-openai-internal-codex-responses-lite", "x-openai-subagent",
    "x-responsesapi-include-timing-metrics",
)


def forward_headers(headers):
    """Allow only Codex correlation/identity headers; never forward auth."""
    exact = {name.lower() for name in FORWARD_HEADERS}
    return {
        name: value for name, value in headers.items()
        if name.lower() in exact or name.lower().startswith("x-codex-")
    }

# The events that close a Responses stream and repeat the response id it opened
# with. A relayed stream is rewritten onto that opening id.
TERMINAL_EVENT_TYPES = ("response.completed", "response.incomplete", "response.failed")

ERROR_RX = re.compile(
    r"(?i)(traceback|error|failed|exit code [1-9]|assertion|exception|fatal|panic)")
DIGEST_CHARS = 520

# The task budget Jev was calibrated on (500 chars), spent as a head+tail window
# so the tail survives: Codex puts its own blocks around the user's text, and the
# ask itself can be the last thing in a long paste. 320 + marker + 171 <= 500.
TASK_CHARS = 500
TASK_HEAD_CHARS = 320
TASK_TAIL_CHARS = TASK_CHARS - TASK_HEAD_CHARS - 9
TASK_CLIP_MARK = "\n[...]\n"

# Codex wraps every turn in machine-generated blocks (goal context, plugin
# catalog, environment, skills, mode notices). They are the longest part of a
# turn and they describe the harness, not the work, so they are removed before
# the clip instead of eating the budget. A block that is never closed simply
# does not match and is left to the clip.
ENVELOPE_TAGS = (
    "codex_internal_context", "recommended_plugins", "environment_context",
    "skills_instructions", "plugins_instructions", "apps_instructions",
    "app-context", "collaboration_mode", "model_switch", "multi_agent_mode",
    "permissions instructions", "memory_instructions",
)
ENVELOPE_RX = re.compile(
    r"<(%s)(?:\s[^<>]*)?>.*?</\1\s*>" % "|".join(re.escape(t) for t in ENVELOPE_TAGS),
    re.S)
# `<codex_internal_context source="goal">` is the one envelope whose body is a
# work objective ("Continue working toward the active thread goal. / The
# objective below is ..."), so it is what an envelope-only turn falls back to.
GOAL_BODY_RX = re.compile(
    r'<codex_internal_context(?:\s[^<>]*)?>(.*?)</codex_internal_context\s*>', re.S)
# A single envelope has been seen at 950k chars. Past this size only the two ends
# are scanned, which is where the user's text sits anyway.
ENVELOPE_SCAN_CHARS = 200_000

_log_lock = threading.Lock()
_thread_state = ThreadState(STATE_DB_PATH)
_route_locks_lock = threading.Lock()
_route_locks = {}


def load_key():
    """Read the TypeSafe key only from a mode-0600 ~/.jev.env file."""
    try:
        if stat.S_IMODE(os.stat(ENV_PATH).st_mode) != 0o600:
            return ""
        with open(ENV_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("TYPESAFE_API_KEY="):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if value:
                        return value
    except OSError:
        pass
    return ""


def _route_lock(thread_id):
    key = thread_id or "__anonymous__"
    with _route_locks_lock:
        return _route_locks.setdefault(key, threading.Lock())


def request_identity(headers, payload):
    """Stable Codex task and turn identity from the forwarded request headers."""
    metadata = {}
    raw = headers.get("x-codex-turn-metadata") or ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            metadata = parsed
    except (TypeError, ValueError):
        pass
    thread_id = (headers.get("thread-id") or metadata.get("thread_id")
                 or headers.get("session-id") or metadata.get("session_id")
                 or payload.get("prompt_cache_key"))
    root_turn_id = metadata.get("root_turn_id") or metadata.get("turn_id")
    parent_thread_id = (headers.get("x-codex-parent-thread-id")
                        or metadata.get("parent_thread_id"))
    is_subagent = bool(headers.get("x-openai-subagent") or parent_thread_id)
    return {
        "thread_id": str(thread_id or "anonymous"),
        "root_turn_id": str(root_turn_id or "unknown"),
        "parent_thread_id": str(parent_thread_id) if parent_thread_id else None,
        "kind": "subagent" if is_subagent else "main",
        "subagent_type": headers.get("x-openai-subagent"),
    }


def caller_secret():
    with open(CALLER_SECRET_PATH, encoding="utf-8") as fh:
        return fh.read().strip()


def call_jev(key, state, questions=None, timeout=4.0):
    body = json.dumps({"model": MODEL, "state": state,
                       "questions": policy.SUBAGENT_QUESTIONS if questions is None else questions}).encode()
    req = urllib.request.Request(
        API,
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_jev_routed(key, state, questions=None, timeout=4.0):
    """One System One call, on the direct TypeSafe API."""
    return call_jev(key, state, questions, timeout=timeout)


def validate_ask(body):
    """Check a POST /ask body. Returns (state, questions, error) — error is None when valid.

    Bounds are the whole point: the endpoint spends TypeSafe credits on loopback,
    so it accepts only a JSON-serialisable state under the size cap and a small
    set of well-formed typed questions.
    """
    if not isinstance(body, dict):
        return None, None, "json object expected"
    state = body.get("state")
    if not isinstance(state, (str, dict, list)):
        return None, None, "state must be a string, object or array"
    try:
        size = len(json.dumps(state, ensure_ascii=False))
    except (TypeError, ValueError):
        return None, None, "state is not JSON-serialisable"
    if size > ASK_MAX_STATE_CHARS:
        return None, None, f"state too large ({size} > {ASK_MAX_STATE_CHARS} chars)"
    questions = body.get("questions")
    if not isinstance(questions, dict) or not questions:
        return None, None, "questions must be a non-empty object"
    if len(questions) > ASK_MAX_QUESTIONS:
        return None, None, f"too many questions ({len(questions)} > {ASK_MAX_QUESTIONS})"
    for name, question in questions.items():
        if not isinstance(name, str) or not name:
            return None, None, "question names must be non-empty strings"
        if not isinstance(question, dict):
            return None, None, f"question {name} must be an object"
        qtype = question.get("type")
        if qtype not in ASK_TYPES:
            return None, None, f"question {name} has unsupported type {qtype!r}"
        if not isinstance(question.get("instructions"), (str, dict, list)):
            return None, None, f"question {name} needs instructions"
        criteria = question.get("criteria")
        if qtype == "choice" and (not isinstance(criteria, dict) or not criteria):
            return None, None, f"question {name} needs a non-empty criteria map"
        if qtype == "score" and not isinstance(criteria, list):
            return None, None, f"question {name} needs a criteria list"
    return state, questions, None


def _content_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") in ("input_text", "output_text", "text"):
            text = item.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def strip_envelopes(text):
    """Codex's own wrapper blocks, out of the text the judge reads.

    Whole blocks go: their bodies describe the harness, not the work, and they
    are by far the longest part of a turn. When a turn holds nothing else, the
    goal block's body is salvaged -- it carries the thread objective, and an
    empty task would push the call onto the caller's fail-open path. A catalog-
    or environment-only turn holds no request at all, so it keeps nothing.
    """
    if len(text) <= ENVELOPE_SCAN_CHARS:
        scanned = text
    else:
        scanned = text[:ENVELOPE_SCAN_CHARS] + "\n" + text[-ENVELOPE_SCAN_CHARS:]
    stripped = ENVELOPE_RX.sub("\n", scanned).strip()
    if stripped:
        return stripped
    goal = GOAL_BODY_RX.search(scanned)
    return goal.group(1).strip() if goal else ""


def clip_task(text):
    """Bound the task to Jev's calibrated budget, keeping head and tail."""
    text = text.strip()
    if len(text) <= TASK_CHARS:
        return text
    return text[:TASK_HEAD_CHARS] + TASK_CLIP_MARK + text[-TASK_TAIL_CHARS:]


def task_for_jev(text):
    """The current ask, out of Codex's envelopes, in <= TASK_CHARS characters.

    Empty means the turn carried no request (a catalog- or environment-only
    turn), which the caller reads as "no judgement to make here".
    """
    return clip_task(strip_envelopes(text))


def extract(payload):
    """Last user message (envelope-free, clipped) + last assistant message + small stats."""
    inp = payload.get("input")
    last_user = last_assistant = ""
    n_items = 0
    has_image = False
    tool_tail = False
    if isinstance(inp, str):
        last_user = inp
        n_items = 1
    elif isinstance(inp, list):
        n_items = len(inp)
        tail = inp[-6:]
        for item in tail:
            if isinstance(item, dict) and item.get("type") == "function_call_output":
                tool_tail = True
            if isinstance(item, dict) and isinstance(item.get("content"), list):
                for part in item["content"]:
                    if isinstance(part, dict) and part.get("type") in ("input_image", "image_url"):
                        has_image = True
        for item in reversed(inp):
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            if role == "user" and not last_user:
                last_user = _content_text(item.get("content"))
            elif role == "assistant" and not last_assistant:
                last_assistant = _content_text(item.get("content"))
            if last_user and last_assistant:
                break
    return task_for_jev(last_user), last_assistant.strip(), {
        "n_items": n_items,
        "has_image": has_image,
        "tool_history": tool_tail,
    }


def _output_text(output):
    """Best-effort text of a tool output item (str, list of parts, or dict)."""
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        parts = []
        for item in output:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "output", "content"):
                    value = item.get(key)
                    if isinstance(value, str):
                        parts.append(value)
                        break
        return "\n".join(parts)
    if isinstance(output, dict):
        for key in ("text", "output", "content"):
            value = output.get(key)
            if isinstance(value, str):
                return value
        return json.dumps(output)[:4000]
    return ""


def classify(payload):
    """What this model call is for, read off the input tail: user turn / tool step."""
    inp = payload.get("input")
    detail = {"step_type": "other", "digest": "", "errored": False, "n_items": 0}
    if isinstance(inp, str):
        detail["step_type"] = "user_turn"
        return detail
    if not isinstance(inp, list):
        return detail
    detail["n_items"] = len(inp)
    last = inp[-1] if inp else None
    if isinstance(last, dict):
        ltype = last.get("type")
        if ltype in ("function_call_output", "custom_tool_call_output"):
            text = _output_text(last.get("output"))
            detail["step_type"] = "tool_step"
            detail["digest"] = text.strip()[-DIGEST_CHARS:] if text else ""
            detail["errored"] = bool(ERROR_RX.search(text[-4000:]))
            call_id = last.get("call_id")
            if call_id:
                for item in reversed(inp[:-1]):
                    if (isinstance(item, dict) and item.get("call_id") == call_id
                            and item.get("type") in ("function_call", "custom_tool_call")):
                        detail["tool_call"] = {"name": str(item.get("name") or "")[:160]}
                        break
        elif last.get("role") == "user":
            detail["step_type"] = "user_turn"
    return detail


def jev_state(task, prev_assistant, signals, step):
    """The state sent to Jev: the current ask plus signals that do not grow.

    `n_items` is deliberately left out. It is the one number that scales with the
    thread, and the calibrated shapes (backtest, shadow replay) never carried it,
    so letting it travel would make the same last exchange judge differently in a
    long thread than in a short one — the opposite of per-call routing. It stays
    in the local decision log.
    """
    state = {
        "task": task,
        "signals": {k: v for k, v in signals.items() if k != "n_items"},
        "step": {"type": step["step_type"]},
    }
    if prev_assistant:
        state["previous_assistant"] = prev_assistant[-240:]
    if step["step_type"] == "tool_step":
        state["step"]["last_tool_output_tail"] = step["digest"]
        if step.get("tool_call"):
            state["step"]["tool_call"] = step["tool_call"]
    return state


def _jev_usage(result):
    raw = result.get("usage") or {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items()
            if k in ("input_tokens", "output_tokens", "inputTokens", "outputTokens")
            and isinstance(v, int) and not isinstance(v, bool) and v >= 0}


def resolve_route(identity, task, prev_assistant, signals, step, key=None, disabled=False):
    """Resolve one stable task route and persist it before the request is sent."""
    thread_id = identity["thread_id"]
    with _route_lock(thread_id):
        saved = _thread_state.get(thread_id)
        role = identity["kind"]
        base_state = jev_state(task, prev_assistant, signals, step)
        base_state["routing_role"] = role
        base_state["current_goal"] = task
        base_state["recent_assistant_intent"] = prev_assistant[-240:] if prev_assistant else ""
        base_state["inherited_next_action"] = prev_assistant[-240:] if prev_assistant else ""
        base_state["latest_tool_result"] = step.get("digest", "")
        if identity.get("subagent_type"):
            base_state["subagent_type"] = identity["subagent_type"]

        def record_child(model, effort):
            parent_id = identity.get("parent_thread_id")
            parent = _thread_state.get(parent_id) if parent_id else None
            parent_root = parent.get("root_turn_id") if parent else None
            if role == "subagent" and parent_id and parent_root:
                _thread_state.record_delegation(
                    thread_id, parent_id, parent_root, model, effort,
                    identity.get("subagent_type"),
                )
            return parent_root

        if role == "subagent" and saved:
            parent_root = record_child(saved["model"], saved["effort"])
            return {
                "model": saved["model"], "effort": saved["effort"],
                "speed": "default", "gate": "locked_subagent",
                "decision": None, "jev_usage": None, "jev_ms": None,
                "parent_root_turn_id": parent_root,
            }

        if (role == "main" and saved and identity["root_turn_id"] != "unknown"
                and saved.get("root_turn_id") == identity["root_turn_id"]):
            return {
                "model": saved["model"], "effort": saved["effort"],
                "speed": "default", "gate": "cached_main_turn",
                "decision": None, "jev_usage": None, "jev_ms": None,
                "parent_root_turn_id": None,
            }

        # A tool continuation with no trustworthy turn id must not trigger a fresh
        # decision merely because its payload is different.
        if role == "main" and saved and step.get("step_type") != "user_turn":
            return {
                "model": saved["model"], "effort": saved["effort"],
                "speed": "default", "gate": "continued_main_turn",
                "decision": None, "jev_usage": None, "jev_ms": None,
                "parent_root_turn_id": None,
            }

        main_model = (saved["model"] if saved and role == "main"
                      else policy.MAIN_MODEL)
        fallback_effort = (saved["effort"] if saved and role == "main"
                           else policy.MAIN_DEFAULT_EFFORT)
        sub_fallback = policy.SUBAGENT_ROUTES[policy.SUBAGENT_DEFAULT_ROUTE]
        decision = None
        usage = None
        elapsed = None
        gate = "disabled" if disabled else "no_key_or_task"
        model, effort = ((main_model, fallback_effort)
                         if role == "main" else sub_fallback)

        if not disabled and key and (task or step.get("digest") or signals.get("has_image")):
            started = time.time()
            try:
                if role == "main":
                    result = call_jev_routed(key, base_state, policy.MAIN_QUESTIONS)
                    decision = policy.main_decision_from_answers(result.get("answers"))
                else:
                    result = call_jev_routed(key, base_state, policy.SUBAGENT_QUESTIONS)
                    decision = policy.subagent_decision_from_answers(result.get("answers"))
                if role == "main":
                    # A policy upgrade changes new threads, not the upstream
                    # model already bound to this conversation.
                    model, effort = main_model, decision["effort"]
                else:
                    model, effort, _speed, _gate = policy.route(
                        decision["model"], decision["effort"]
                    )
                gate = decision["gate"]
                usage = _jev_usage(result)
            except Exception as exc:
                model, effort = ((main_model, fallback_effort)
                                 if role == "main" else sub_fallback)
                gate = f"jev_error:{type(exc).__name__}"
            elapsed = int((time.time() - started) * 1000)

        _thread_state.save(
            thread_id=thread_id,
            kind=role,
            model=model,
            effort=effort,
            root_turn_id=identity["root_turn_id"],
            parent_thread_id=identity.get("parent_thread_id"),
        )
        parent_root = record_child(model, effort)
        return {
            "model": model, "effort": effort, "speed": "default", "gate": gate,
            "decision": decision, "jev_usage": usage, "jev_ms": elapsed,
            "parent_root_turn_id": parent_root,
        }


def _debug_shape(payload):
    """Bounded request shape for wire debugging (jev-router.debug flag)."""
    inp = payload.get("input")
    items = inp if isinstance(inp, list) else []
    tail = []
    for item in items[-8:]:
        if isinstance(item, dict):
            tail.append(item.get("type") or item.get("role"))
    names = []
    for tool in (payload.get("tools") or [])[:10]:
        if isinstance(tool, dict):
            names.append(tool.get("name") or (tool.get("function") or {}).get("name"))
    return {
        "keys": sorted(payload.keys()),
        "model": payload.get("model"),
        "reasoning": payload.get("reasoning"),
        "include": payload.get("include"),
        "stream": payload.get("stream"),
        "store": payload.get("store"),
        "tool_choice": payload.get("tool_choice"),
        "parallel_tool_calls": payload.get("parallel_tool_calls"),
        "instructions_head": (payload.get("instructions") or "")[:200],
        "n_input": len(items),
        "tail": tail,
        "tools": names,
    }


ROUTE_GLYPHS = {
    "gpt-6-luna": ("luna", "⚡"),
    "gpt-6.1-sol": ("sol", "🧠"),
    "gpt-6-sol": ("sol", "🧠"),  # existing locked threads
    "gpt-5.6-luna": ("luna", "⚡"),     # existing locked threads
    "gpt-5.6-sol": ("sol", "🧠"),
    "gpt-6-astra": ("astra", "🚀"),      # frontier
    "gpt-5.6-terra": ("terra", "🌍"),
}
def route_label(model):
    """(short name, glyph) of a routed call."""
    short, glyph = ROUTE_GLYPHS.get(model, (None, None))
    if not short:
        leaf = (model or "?").split("/")[-1]
        short, glyph = leaf, "⚡"
    return short, glyph


def route_marker(model, effort):
    """Visible tag for a routed call, separators on both sides: ' · 🧠sol:low · '.

    The client concatenates reasoning summary parts with no separator, so the
    tag has to carry its own trailing one (" · ") or it glues to the next part.
    """
    short, glyph = route_label(model)
    return f" · {glyph} {short}" + (f":{effort}" if effort else "") + " · "


def apply_effective_route(payload, model, effort):
    """Overwrite Codex UI preferences with Jev's actual outbound route."""
    payload["model"] = model
    if effort:
        reasoning = payload.get("reasoning")
        reasoning = dict(reasoning) if isinstance(reasoning, dict) else {}
        reasoning["effort"] = effort
        payload["reasoning"] = reasoning
    payload["service_tier"] = "default"
    payload["stream"] = True
    return payload


def native_responses_path(path):
    """Map Jev's compact marker back to the native Responses endpoint."""
    normalized = path if path.startswith("/v1") else "/v1" + path
    if normalized.rstrip("/") == "/v1/responses/compact":
        return "/v1/responses"
    return normalized


DISPLAY_MODES = ("off", "per_turn", "per_message")


def route_display_mode():
    """Read the local presentation mode; an empty legacy sentinel means per-message."""
    try:
        with open(SIGNATURE_PATH, encoding="utf-8") as handle:
            value = handle.read(64).strip().lower()
    except OSError:
        return "off"
    if not value:
        return "per_message"
    return value if value in DISPLAY_MODES else "off"


def answer_signature(shown, role="Main"):
    """Leading route label derived from the request that is actually forwarded."""
    short, glyph = route_label(shown.get("model"))
    effort = shown.get("effort") or "non spécifié"
    return f"**Jev route · {role} · {short.title()} {effort}**\n\n"


def final_route_signature(shown):
    """Repeat the effective Main route where a completed answer stays visible."""
    return "\n\n" + answer_signature(shown).strip()


def delegation_summary(rows):
    """Compact, stable Main-answer footer for this parent root turn."""
    counts = Counter((row.get("model"), row.get("effort")) for row in rows)
    if not counts:
        return None
    ordered = []
    for (model, effort), count in counts.items():
        short, _glyph = route_label(model)
        suffix = f" ×{count}" if count > 1 else ""
        ordered.append(f"{short.title()} {effort}{suffix}")
    return "\n\n**Delegation · " + " · ".join(ordered) + "**"


EXACT_REPLY_RX = re.compile(
    r"^\s*(?:reply (?:with )?exactly|respond (?:with )?exactly|"
    r"output (?:only|exactly)|只回复|仅回复)", re.IGNORECASE)


def presentation_allowed(path, payload, identity, task=""):
    """Keep presentation metadata out of background and structured responses."""
    if identity.get("kind") != "main" or "/compact" in path or payload.get("background") is True:
        return False
    if EXACT_REPLY_RX.match(task):
        return False
    text = payload.get("text")
    text_format = text.get("format") if isinstance(text, dict) else None
    response_format = payload.get("response_format")
    if isinstance(text_format, dict) and text_format.get("type") not in (None, "text"):
        return False
    if isinstance(response_format, dict) and response_format.get("type") not in (None, "text"):
        return False
    return True


# Only our exact presentation forms, at the boundaries of assistant text.
# Retain the trailing form solely for old transcripts.
HEADER_RX = re.compile(
    r"\A(?:"
    r"\*\*Jev route · (?:Main|Sub-Agent) · [A-Za-z0-9._/-]+ "
    r"(?:low|medium|high|xhigh|max|non spécifié)\*\*"
    r"|\*\*(?:⚡|🧠|🚀|🌍|🐳|✨) [A-Za-z0-9._/-]+ · thinking: "
    r"(?:low|medium|high|xhigh|max|non spécifié)\*\*)\r?\n\r?\n")
SIGNATURE_RX = re.compile(
    r"\s*\n*—\s+(?:⚡|🧠|🚀|🌍|🐳|✨)\s+[A-Za-z0-9._/-]+"
    r"(?:\s+·\s+(?:low|medium|high|xhigh|max))?\s*$")
DELEGATION_RX = re.compile(
    r"\s*\n\n\*\*Delegation(?: · [A-Za-z0-9._/-]+ "
    r"(?:low|medium|high|xhigh|max)(?: ×\d+)?)+\*\*\s*$")
FINAL_ROUTE_RX = re.compile(
    r"\s*\n\n\*\*Jev route · Main · [A-Za-z0-9._/-]+ "
    r"(?:low|medium|high|xhigh|max|non spécifié)\*\*\s*$")


def strip_signatures(payload):
    """Remove route annotations before classification and forwarding, even if disabled."""
    items = payload.get("input")
    if not isinstance(items, list):
        return 0
    removed = 0
    for item in items:
        if not isinstance(item, dict) or item.get("role") != "assistant":
            continue
        content = item.get("content")
        if isinstance(content, str):
            cleaned = FINAL_ROUTE_RX.sub("", DELEGATION_RX.sub(
                "", SIGNATURE_RX.sub("", HEADER_RX.sub("", content))))
            if cleaned != content:
                item["content"] = cleaned
                removed += 1
            continue
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if not isinstance(text, str) or not text:
                continue
            cleaned = FINAL_ROUTE_RX.sub("", DELEGATION_RX.sub(
                "", SIGNATURE_RX.sub("", HEADER_RX.sub("", text))))
            if cleaned != text:
                block["text"] = cleaned
                removed += 1
    return removed


def usage_counts(usage):
    """Allowlist token counters; absent usage stays unknown, never zero."""
    if not isinstance(usage, dict):
        return None
    out = {}
    for name in ("input_tokens", "output_tokens", "total_tokens",
                 "cache_write_input_tokens"):
        value = usage.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out[name] = value
    for group, name in (("input_tokens_details", "cached_tokens"),
                        ("output_tokens_details", "reasoning_tokens")):
        details = usage.get(group)
        value = details.get(name) if isinstance(details, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out["cached_input_tokens" if name == "cached_tokens" else name] = value
    return out or None


class SummaryMarker:
    """Append the routed tag to reasoning summaries (the thread's thinking blocks).

    The last delta of each summary part is held back by one event so the tag can
    be appended in place to it and to the matching done events: no fabricated
    events, no sequence-number surgery, byte-exact pass-through everywhere else.

    A ``signature`` now means a leading route header on every assistant text
    message, including commentary and messages without a phase. The first text
    delta receives it immediately; done events and full items carry the same
    prefix. Tool arguments and reasoning content never receive this header.

    The same pass keeps a relayed stream's response id consistent. A relayed
    call crosses the local edge, which encrypts response ids, so the terminal
    event of the stream we receive carries a freshly encoded id; the Responses
    transform in front of the router reads that as a completion that renamed
    itself and replaces the whole turn with an error event. The id announced by
    `response.created` is the one that travels, so a terminal event is rewritten
    onto it before the block leaves.
    """

    def __init__(self, marker, signature=None, footer=None, signature_once=False):
        self.marker = marker
        self.signature = signature or None
        self.footer = footer or None
        self.signature_once = signature_once
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._buf = ""
        self._block = []
        self._held = None  # (key, block_lines)
        self._held_text = None  # (message key, block_lines) for final-answer suffixing
        self._headed = set()  # messages whose streamed text already received a header
        self._header_parts = {}  # first nonempty text part of each message
        self._signature_key = None
        self._final_messages = set()
        self._footed = set()
        self._response_id = None  # the id this stream's completion must repeat
        self.signature_emitted = False
        self.footer_emitted = False
        self.response_model = None
        self.usage = None
        self.terminal_type = None

    @staticmethod
    def _emit(lines):
        return "".join(line + "\n" for line in lines) + "\n"

    @staticmethod
    def _event_type(block):
        for line in block:
            if line.startswith("event: "):
                return line[7:].strip()
        return ""

    @staticmethod
    def _data(block):
        for line in block:
            if line.startswith("data: "):
                try:
                    return json.loads(line[6:])
                except ValueError:
                    return None
        return None

    @staticmethod
    def _rebuild(block, data):
        return [
            f"data: {json.dumps(data, ensure_ascii=False)}" if line.startswith("data: ") else line
            for line in block
        ]

    def _tag(self, value):
        if not isinstance(value, str) or not value or self.marker in value:
            return value
        return value + self.marker

    def _sign(self, value, key=None):
        """Prefix a full text representation once, preserving an empty output."""
        if not self.signature or not isinstance(value, str) or not value:
            return value
        if self.signature_once:
            if self._signature_key is None:
                self._signature_key = key
            if key != self._signature_key:
                return value
        self.signature_emitted = True
        return value if value.startswith(self.signature) else self.signature + value

    def _append_footer(self, value):
        if not self.footer or not isinstance(value, str) or not value:
            return value
        self.footer_emitted = True
        return value if value.endswith(self.footer) else value + self.footer

    @staticmethod
    def _message_key(data):
        return data.get("item_id") or ("output", data.get("output_index", 0))

    def _sign_done_block(self, block, add_footer=True):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        target = data.get("part") if isinstance(data.get("part"), dict) else data
        text = target.get("text")
        if isinstance(text, str) and text:
            key = self._message_key(data)
            index = data.get("content_index", 0)
            if self._header_parts.setdefault(key, index) == index:
                target["text"] = self._sign(text, key)
            if add_footer and key in self._final_messages:
                target["text"] = self._append_footer(target["text"])
        return self._rebuild(block, data)

    def _sign_message_item(self, item):
        """One header on the first nonempty text part of an assistant message."""
        if (not isinstance(item, dict) or item.get("type") != "message"
                or item.get("role") not in (None, "assistant")):
            return
        item_id = item.get("id")
        if item.get("phase") == "final_answer" and item_id:
            self._final_messages.add(item_id)
        for index, part in enumerate(item.get("content") or []):
            if (isinstance(part, dict) and part.get("type") == "output_text"
                    and isinstance(part.get("text"), str) and part["text"]):
                if self.signature:
                    part["text"] = self._sign(part["text"], item_id)
                    self._header_parts.setdefault(item_id, index)
                if item_id in self._final_messages and self.footer:
                    part["text"] = self._append_footer(part["text"])
                    self._footed.add(item_id)
                return

    def _flush_held(self, out):
        if self._held is not None:
            out.append(self._emit(self._held[1]))
            self._held = None

    def _flush_held_text(self, out, add_footer=False):
        if self._held_text is None:
            return
        key, block = self._held_text
        if add_footer and key in self._final_messages:
            data = self._data(block)
            if isinstance(data, dict):
                data["delta"] = self._append_footer(data.get("delta"))
                block = self._rebuild(block, data)
                self._footed.add(key)
        out.append(self._emit(block))
        self._held_text = None

    def _tag_delta_block(self, block):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        data["delta"] = self._tag(data.get("delta"))
        return self._rebuild(block, data)

    def _tag_done_block(self, block):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        if "text" in data:
            data["text"] = self._tag(data.get("text"))
        part = data.get("part")
        if isinstance(part, dict) and "text" in part:
            part["text"] = self._tag(part.get("text"))
        return self._rebuild(block, data)

    def _tag_item_block(self, block):
        data = self._data(block)
        if not isinstance(data, dict):
            return block
        item = data.get("item")
        if isinstance(item, dict) and item.get("type") == "reasoning":
            for part in item.get("summary") or []:
                if isinstance(part, dict) and "text" in part:
                    part["text"] = self._tag(part.get("text"))
        self._sign_message_item(item)
        response = data.get("response")
        if isinstance(response, dict):
            for item in response.get("output") or []:
                if isinstance(item, dict) and item.get("type") == "reasoning":
                    for part in item.get("summary") or []:
                        if isinstance(part, dict) and "text" in part:
                            part["text"] = self._tag(part.get("text"))
                self._sign_message_item(item)
        return self._rebuild(block, data)

    def _process_block(self, block):
        out = []
        data = self._data(block)
        if not isinstance(data, dict):
            self._flush_held(out)
            out.append(self._emit(block))
            return out
        dtype = data.get("type")
        if dtype == "response.created":
            response = data.get("response")
            if isinstance(response, dict) and isinstance(response.get("id"), str):
                self._response_id = response["id"]
        if (self.signature or self.footer) and dtype == "response.output_item.added":
            item = data.get("item")
            if isinstance(item, dict) and item.get("type") == "message":
                self._sign_message_item(item)
                if item.get("id") in self._header_parts:
                    self._headed.add(item["id"])
                self._flush_held(out)
                out.append(self._emit(self._rebuild(block, data)))
                return out
        if (self.signature or self.footer) and dtype == "response.output_text.delta":
            key = self._message_key(data)
            delta = data.get("delta")
            if self.signature and isinstance(delta, str) and delta and key not in self._headed:
                self._header_parts.setdefault(key, data.get("content_index", 0))
                data["delta"] = self._sign(delta, key)
                self._headed.add(key)
                block = self._rebuild(block, data)
            self._flush_held(out)
            if self.footer and key in self._final_messages:
                self._flush_held_text(out)
                self._held_text = (key, block)
                return out
            out.append(self._emit(block))
            return out
        if (self.signature or self.footer) and dtype in ("response.output_text.done", "response.content_part.done"):
            self._flush_held(out)
            self._flush_held_text(out, add_footer=True)
            out.append(self._emit(self._sign_done_block(block)))
            return out
        if (self.signature or self.footer) and dtype == "response.content_part.added":
            part = data.get("part") or {}
            if part.get("type") == "output_text" and part.get("text"):
                block = self._sign_done_block(block, add_footer=False)
                self._headed.add(self._message_key(data))
            self._flush_held(out)
            out.append(self._emit(block))
            return out
        if dtype == "response.reasoning_summary_text.delta":
            if self._held is not None:
                out.append(self._emit(self._held[1]))
            key = (data.get("item_id"), data.get("summary_index"))
            self._held = (key, block)
            return out
        if dtype == "response.reasoning_summary_text.done":
            if self._held is not None:
                key = (data.get("item_id"), data.get("summary_index"))
                held_block = self._held[1]
                if self._held[0] == key:
                    held_block = self._tag_delta_block(held_block)
                out.append(self._emit(held_block))
                self._held = None
            out.append(self._emit(self._tag_done_block(block)))
            return out
        if dtype == "response.reasoning_summary_part.done":
            if self._held is not None:
                key = (data.get("item_id"), data.get("summary_index"))
                held_block = self._held[1]
                if self._held[0] == key:
                    held_block = self._tag_delta_block(held_block)
                out.append(self._emit(held_block))
                self._held = None
            out.append(self._emit(self._tag_done_block(block)))
            return out
        if dtype == "response.output_item.done":
            item = data.get("item") or {}
            if item.get("type") == "reasoning":
                if self._held is not None:
                    held_block = self._held[1]
                    if self._held[0][0] == item.get("id"):
                        held_block = self._tag_delta_block(held_block)
                    out.append(self._emit(held_block))
                    self._held = None
                out.append(self._emit(self._tag_item_block(block)))
                return out
            if self.signature and item.get("type") == "message":
                self._flush_held(out)
                self._flush_held_text(out, add_footer=True)
                out.append(self._emit(self._tag_item_block(block)))
                return out
            if self.footer and item.get("type") == "message":
                self._flush_held(out)
                self._flush_held_text(out, add_footer=True)
                out.append(self._emit(self._tag_item_block(block)))
                return out
        if dtype in TERMINAL_EVENT_TYPES:
            response = data.get("response")
            self.terminal_type = dtype
            self.usage = usage_counts(response.get("usage")) if isinstance(response, dict) else None
            if isinstance(response, dict) and isinstance(response.get("model"), str):
                self.response_model = response["model"]
            if (
                self._response_id
                and isinstance(response, dict)
                and response.get("id") != self._response_id
            ):
                # Two encodings of one response id, not two responses: the
                # consumer in front of us only accepts a completion that repeats
                # the id it already saw.
                response["id"] = self._response_id
                block = self._rebuild(block, data)
            self._flush_held_text(out, add_footer=True)
            out.append(self._emit(self._tag_item_block(block)))
            return out
        self._flush_held(out)
        self._flush_held_text(out)
        out.append(self._emit(block))
        return out

    def feed(self, raw):
        self._buf += self._decoder.decode(raw)
        out = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.endswith("\r"):
                line = line[:-1]
            if line == "":
                if self._block:
                    out.extend(self._process_block(self._block))
                    self._block = []
                out.append("\n")
            else:
                self._block.append(line)
        return "".join(out)

    def flush(self):
        out = []
        self._flush_held(out)
        self._flush_held_text(out, add_footer=True)
        if self._block:
            out.append(self._emit(self._block))
            self._block = []
        out.append(self._buf)
        self._buf = ""
        return "".join(out)


def assemble_sse(raw):
    """Rebuild the final response object from an SSE stream (non-stream requests)."""
    final = None
    error = None
    items = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            event = json.loads(chunk)
        except ValueError:
            continue
        etype = event.get("type") if isinstance(event, dict) else None
        if etype == "response.output_item.done" and isinstance(event.get("item"), dict):
            items[event.get("output_index") or 0] = event["item"]
        elif etype == "response.completed":
            final = event.get("response")
        elif isinstance(etype, str) and etype in ("response.failed", "error"):
            error = event
    if final is not None:
        if not final.get("output") and items:
            final["output"] = [items[i] for i in sorted(items)]
        return final
    if error is not None:
        return {"error": error}
    return None


def log_line(record):
    try:
        with _log_lock:
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_test_corpus():
    """Load and validate the local human-labelled semantic corpus."""
    with open(TEST_CORPUS_PATH, encoding="utf-8") as handle:
        cases = json.load(handle)
    if not isinstance(cases, list) or not cases:
        raise ValueError("test corpus must be a non-empty list")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str):
            raise ValueError("each test case requires a string id")
        if case["id"] in seen:
            raise ValueError(f"duplicate test id: {case['id']}")
        seen.add(case["id"])
        if case.get("role") not in ("main", "subagent"):
            raise ValueError(f"invalid role for {case['id']}")
        if not isinstance(case.get("text"), str) or not case["text"].strip():
            raise ValueError(f"missing text for {case['id']}")
        expected = case.get("expect") or {}
        if (expected.get("model"), expected.get("effort")) not in policy.SUPPORTED_PAIRS:
            raise ValueError(f"unsupported expected route for {case['id']}")
    return cases


def exposed_test_cases():
    """Return corpus cases annotated against the currently enabled policy."""
    cases = load_test_corpus()
    for case in cases:
        expected = case["expect"]
        case["expect_enabled"] = policy.expected_route_enabled(
            case["role"], expected["model"], expected["effort"]
        )
    return cases


def test_case_state(case):
    """Build the same bounded semantic state used by the live coordinator."""
    previous = case.get("previous_assistant") or ""
    latest_tool = case.get("latest_tool_result") or ""
    step_type = case.get("step_type") or "user_turn"
    state = {
        "task": case["text"],
        "signals": case.get("signals") or {},
        "step": {"type": step_type},
        "routing_role": case["role"],
        "current_goal": case.get("current_goal") or case["text"],
        "recent_assistant_intent": previous,
        "inherited_next_action": case.get("inherited_next_action") or previous,
        "latest_tool_result": latest_tool,
    }
    if previous:
        state["previous_assistant"] = previous
    if latest_tool:
        state["step"]["last_tool_output_tail"] = latest_tool
    return state


def run_test_case(case, key):
    """Run one gold case through Jev and return browser-safe diagnostics."""
    role = case["role"]
    questions = policy.MAIN_QUESTIONS if role == "main" else policy.SUBAGENT_QUESTIONS
    parser = policy.main_decision_from_answers if role == "main" else policy.subagent_decision_from_answers
    started = time.perf_counter()
    answer = call_jev_routed(key, test_case_state(case), questions, timeout=ASK_TIMEOUT)
    decision = parser(answer.get("answers"))
    elapsed = round((time.perf_counter() - started) * 1000)
    expected = case["expect"]
    observed = {"model": decision["model"], "effort": decision["effort"]}
    return {
        "id": case["id"],
        "role": role,
        "principle": case.get("principle") or "",
        "expected": expected,
        "observed": observed,
        "pass": expected == observed,
        "confidence": decision.get("confidence"),
        "probabilities": decision.get("probabilities"),
        "ms": elapsed,
        "usage": _jev_usage(answer),
    }


class JevHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """Do not log tracebacks for browsers closing idle keep-alive sockets."""
        _kind, error, _traceback = sys.exc_info()
        if isinstance(error, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "jev-router/1.2"

    def log_message(self, *args):
        pass

    def _json(self, code, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _asset(self, filename):
        path = os.path.join(WEB_ROOT, filename)
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            return self._json(404, {"error": {"message": "dashboard asset not found"}})
        content_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if filename.endswith((".html", ".css", ".js")):
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _test_suite_run(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > TEST_SUITE_MAX_BYTES:
            return self._json(413, {"error": {"message": "test request too large"}})
        try:
            body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
        except ValueError:
            return self._json(400, {"error": {"message": "invalid json"}})
        if not isinstance(body, dict):
            return self._json(400, {"error": {"message": "json object expected"}})
        repeats = body.get("repeats", 1)
        if isinstance(repeats, bool) or not isinstance(repeats, int) or not 1 <= repeats <= TEST_SUITE_MAX_REPEATS:
            return self._json(400, {"error": {"message": "repeats must be an integer from 1 to 3"}})
        try:
            cases = exposed_test_cases()
        except (OSError, ValueError) as exc:
            return self._json(500, {"error": {"message": f"invalid test corpus: {exc}"}})
        requested = body.get("ids")
        if requested is not None:
            if (not isinstance(requested, list) or not requested
                    or any(not isinstance(item, str) for item in requested)):
                return self._json(400, {"error": {"message": "ids must be a non-empty string list"}})
            requested_set = set(requested)
            known = {case["id"] for case in cases}
            unknown = requested_set - known
            if unknown:
                return self._json(400, {"error": {"message": f"unknown test ids: {', '.join(sorted(unknown))}"}})
            cases = [case for case in cases if case["id"] in requested_set]
        disabled = [case["id"] for case in cases if not case["expect_enabled"]]
        if disabled:
            return self._json(400, {"error": {"message":
                f"test ids disabled by current policy: {', '.join(sorted(disabled))}"}})
        key = load_key()
        if not key:
            return self._json(503, {"error": {"message": "TYPESAFE_API_KEY is not configured"}})
        if not _test_suite_lock.acquire(blocking=False):
            return self._json(409, {"error": {"message": "a test suite run is already active"}})

        total = len(cases) * repeats
        passed = 0
        completed = 0
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def emit(event):
            self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()

        try:
            emit({"type": "start", "total": total, "cases": len(cases), "repeats": repeats,
                  "policy_version": policy.POLICY_VERSION})
            for repeat in range(1, repeats + 1):
                for case in cases:
                    try:
                        result = run_test_case(case, key)
                        passed += int(result["pass"])
                        event = {"type": "result", "repeat": repeat, "index": completed + 1,
                                 "total": total, **result}
                    except Exception as exc:
                        event = {"type": "result", "repeat": repeat, "index": completed + 1,
                                 "total": total, "id": case["id"], "role": case["role"],
                                 "principle": case.get("principle") or "", "pass": False,
                                 "error": f"{type(exc).__name__}: {exc}"[:300]}
                    completed += 1
                    emit(event)
            emit({"type": "complete", "total": total, "passed": passed,
                  "accuracy": passed / total if total else 0})
        finally:
            _test_suite_lock.release()

    def _ask(self):
        """Typed pass-through to System One for local callers (loopback only).

        No policy, no logging of the caller's state: the body is validated,
        forwarded as-is and only the typed answers come back.
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > ASK_MAX_BYTES:
            # Do not drain an oversized body: answer and close so a wrong or
            # hostile Content-Length cannot make the server buffer it.
            self.close_connection = True
            return self._json(413, {"error": {"message": f"body too large ({length} bytes)"}})
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            return self._json(400, {"error": {"message": "invalid json"}})
        state, questions, error = validate_ask(body)
        if error:
            return self._json(400, {"error": {"message": error}})
        key = load_key()
        if not key:
            return self._json(503, {"error": {"message": "TYPESAFE_API_KEY is not configured"}})
        t0 = time.time()
        try:
            answer = call_jev_routed(key, state, questions, timeout=ASK_TIMEOUT)
        except Exception as exc:
            return self._json(502, {"error": {"message": f"jev: {exc}"[:300]}})
        return self._json(200, {
            "model": answer.get("model"),
            "answers": answer.get("answers") or {},
            "usage": answer.get("usage") or {},
            "ms": int((time.time() - t0) * 1000),
        })

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in ("/test-suite", "/test-suite/index.html"):
            self._asset("index.html")
        elif path == "/test-suite/styles.css":
            self._asset("styles.css")
        elif path == "/test-suite/app.js":
            self._asset("app.js")
        elif path == "/test-suite/api/cases":
            try:
                cases = exposed_test_cases()
            except (OSError, ValueError) as exc:
                return self._json(500, {"error": {"message": f"invalid test corpus: {exc}"}})
            self._json(200, {"policy_version": policy.POLICY_VERSION,
                             "policy_revision": policy.policy_revision(), "cases": cases})
        elif path == "/test-suite/api/policy":
            self._json(200, policy.policy_payload())
        elif path in ("/v1/models", "/models"):
            self._json(200, {
                "object": "list",
                "data": [{
                    "id": "auto",
                    "object": "model",
                    "created": 1758000000,
                    "owned_by": "jev",
                    "name": DISPLAY_NAME,
                }],
            })
        elif path in ("/health", ""):
            self._json(200, {"ok": True, "service": "jev-router", "version": VERSION,
                             "policy_version": policy.POLICY_VERSION,
                             "policy_revision": policy.policy_revision(),
                             "policy_source": policy.policy_payload()["source"]})
        else:
            self._json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        try:
            self._post()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # fail-open at the response level only
            try:
                self._json(502, {"error": {"message": f"jev-router: {exc}"}})
            except Exception:
                pass

    def do_PUT(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path != "/test-suite/api/policy":
            return self._json(404, {"error": {"message": "not found"}})
        length = int(self.headers.get("Content-Length") or 0)
        if length > 32768:
            return self._json(413, {"error": {"message": "policy request too large"}})
        try:
            body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
        except ValueError:
            return self._json(400, {"error": {"message": "invalid json"}})
        if not isinstance(body, dict) or not isinstance(body.get("config"), dict):
            return self._json(400, {"error": {"message": "config object expected"}})
        if _test_suite_lock.locked():
            return self._json(409, {"error": {"message": "cannot change policy during an active test run"}})
        expected = body.get("expected_revision")
        with _policy_update_lock:
            if expected != policy.policy_revision():
                return self._json(409, {"error": {"message": "policy changed; reload before saving"}})
            try:
                policy.save_policy(body["config"])
            except (OSError, ValueError) as exc:
                return self._json(400, {"error": {"message": f"invalid policy: {exc}"[:300]}})
        self._json(200, policy.policy_payload())

    def _post(self):
        path = self.path.split("?", 1)[0]
        if path.rstrip("/") == "/test-suite/api/run":
            return self._test_suite_run()
        if path.rstrip("/") in ASK_PATHS:
            return self._ask()
        if "/responses" not in path:
            return self._json(404, {"error": {"message": f"unsupported path {path}"}})

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            return self._json(400, {"error": {"message": "invalid json"}})
        if not isinstance(payload, dict):
            return self._json(400, {"error": {"message": "json object expected"}})
        # Our own answer signatures never travel back upstream (see
        # strip_signatures): the model must not read its own route tag.
        stripped = strip_signatures(payload)

        t0 = time.time()
        debug = os.path.exists(DEBUG_PATH)
        if debug:
            try:
                with open(os.path.join(STATE, "jev-router-debug.jsonl"), "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(
                        {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                         "shape": _debug_shape(payload),
                         "identity_headers": forward_headers(self.headers)},
                        ensure_ascii=False) + "\n")
            except OSError:
                pass
        task, prev_assistant, signals = extract(payload)
        step = classify(payload)
        stream_requested = payload.get("stream") is True
        identity = request_identity(self.headers, payload)
        resolved = resolve_route(
            identity, task, prev_assistant, signals, step,
            key=load_key(), disabled=os.path.exists(OFF_PATH),
        )
        model, effort, speed, gate = (
            resolved["model"], resolved["effort"], resolved["speed"], resolved["gate"]
        )
        decision = resolved["decision"]
        jev_usage = resolved["jev_usage"]
        jev_ms = resolved["jev_ms"]
        tier = decision["model"] if decision else model
        depth = decision["effort"] if decision else effort
        conf = decision["confidence"] if decision else None

        would = None
        if os.path.exists(SHADOW_PATH):
            would = {"model": model, "effort": effort, "speed": speed, "gate": gate}
            gate = f"shadow({gate})"

        native_model = model
        dry_reason = None

        # Presentation is generated from the route actually sent upstream. It
        # is display-only and stripped before either Jev or the model sees the
        # history again.
        shown = {"model": model, "effort": effort or (payload.get("reasoning") or {}).get("effort")}
        marker = route_marker(shown["model"], shown["effort"])
        display_mode = route_display_mode()
        display_gate = "off"
        display_claim = None
        signature = None
        signature_once = False
        footer = None
        route_footer = None
        delegation_footer = None
        allowed = presentation_allowed(path, payload, identity, task)
        if allowed and display_mode == "per_message":
            signature = answer_signature(shown)
            display_gate = "per_message"
        elif allowed and display_mode == "per_turn":
            signature_once = True
            if identity["root_turn_id"] == "unknown":
                signature = answer_signature(shown)
                display_gate = "unknown_root_fallback"
            else:
                owner = self.headers.get("x-client-request-id") or str(uuid.uuid4())
                if _thread_state.claim_display(
                        identity["thread_id"], identity["root_turn_id"], owner):
                    signature = answer_signature(shown)
                    display_claim = (identity["thread_id"], identity["root_turn_id"], owner)
                    display_gate = "claimed"
                else:
                    display_gate = "already_claimed"
        elif display_mode != "off":
            display_gate = "suppressed"

        if allowed and display_mode != "off":
            route_footer = final_route_signature(shown)
            delegation_footer = delegation_summary(_thread_state.delegations_for(
                identity["thread_id"], identity["root_turn_id"]
            ))
            footer = route_footer + (delegation_footer or "")

        # Explicitly override UI effort/Fast preferences before native forwarding.
        apply_effective_route(payload, model, effort)

        # `/compact` is a Jev-facing marker added by Codex Router so this hop
        # keeps the task identity and suppresses presentation. The native
        # Responses transport has no such endpoint and must receive `/responses`.
        out_path = native_responses_path(path)
        self._attempts = []
        self._signature_emitted = False
        self._footer_emitted = False
        self._response_model = None
        try:
            status, out_kind, ctype, _quota_hit, unwritten, _resets_at = self._forward(
                payload, out_path, stream_requested, debug, marker, model,
                signature, footer, signature_once)
        finally:
            if display_claim is not None:
                _thread_state.finish_display(*display_claim, emitted=self._signature_emitted)
        retried = False
        fallback = None
        if unwritten is not None:
            # Quota and rate-limit failures are returned unchanged. The router
            # never switches an established task to another model.
            self.send_response(status)
            self.send_header("Content-Type", ctype or "application/json")
            self.send_header("Content-Length", str(len(unwritten)))
            self.end_headers()
            self.wfile.write(unwritten)

        log_line({
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "policy_version": policy.POLICY_VERSION,
            "route_probabilities": decision["probabilities"] if decision else None,
            "chosen_probability": decision["chosen_probability"] if decision else None,
            "jev_usage": jev_usage,
            "attempts": self._attempts,
            "gate": gate,
            "tier": tier,
            "conf": conf,
            "depth": depth,
            "model": model,
            "effort": effort,
            "speed": speed,
            "native": native_model,
            "dry": dry_reason,
            "retried": retried,
            "fallback": fallback,
            "thread_id": identity["thread_id"],
            "root_turn_id": identity["root_turn_id"],
            "parent_thread_id": identity["parent_thread_id"],
            "parent_root_turn_id": resolved.get("parent_root_turn_id"),
            "routing_role": identity["kind"],
            "display_mode": display_mode,
            "display_gate": display_gate,
            "route_header_emitted": self._signature_emitted,
            "route_footer_emitted": self._footer_emitted and bool(route_footer),
            "delegation_summary_emitted": self._footer_emitted and bool(delegation_footer),
            "response_model": self._response_model,
            "jev_ms": jev_ms,
            "total_ms": int((time.time() - t0) * 1000),
            "status": status,
            "stream": stream_requested,
            "out": out_kind,
            "uctype": ctype,
            "n_items": signals.get("n_items"),
            "img": signals.get("has_image"),
            "step": step["step_type"],
            "errored": step["errored"],
            "digest_len": len(step["digest"]),
            "stripped": stripped,
            "would": would,
            "task": task[:110],
            "request_path": path,
            "upstream_path": out_path,
        })

    def _forward(self, payload, out_path, stream_requested, debug, marker, model,
                 signature=None, footer=None, signature_once=False):
        """One relay attempt to the local caller edge, streamed straight back.

        Returns (status, out_kind, ctype, quota_hit, unwritten, resets_at).
        A native quota refusal is held only so its exact body can be relayed by
        the caller. No retry or model switch is permitted.
        """
        body = json.dumps(payload).encode("utf-8")
        conn = http.client.HTTPConnection(*ROUTER, timeout=900)
        status = 0
        out_kind = ""
        ctype = ""
        attempt = {"model": model, "effort": (payload.get("reasoning") or {}).get("effort"),
                   "speed": payload.get("service_tier"), "status": None,
                   "terminal_type": None, "usage": None}
        self._attempts.append(attempt)
        markerer = None
        try:
            upstream_headers = forward_headers(self.headers)
            upstream_headers.update({
                "Content-Type": "application/json", "Accept": "text/event-stream"
            })
            conn.request(
                "POST",
                f"/_codex-router/{caller_secret()}{out_path}",
                body=body,
                headers=upstream_headers,
            )
            resp = conn.getresponse()
            status = resp.status
            ctype = (resp.getheader("Content-Type") or "").strip()
            # The local caller edge sets NO Content-Type on SSE streams. For a
            # streaming request, a 200 response IS an SSE stream: force the
            # outgoing header, because the forwarder picks its parser from it
            # (text/event-stream → SSE relay, application/json → JSON parse).
            is_sse = ("text/event-stream" in ctype) or (status == 200 and stream_requested)
            out_kind = ""

            if is_sse and stream_requested:
                out_kind = "sse"
                cap = None
                if debug:
                    try:
                        cap = open(os.path.join(STATE, "jev-router-debug-stream.log"), "a", encoding="utf-8")
                        cap.write(f"\n===== {time.strftime('%H:%M:%S')} model={model} =====\n")
                    except OSError:
                        cap = None
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                markerer = SummaryMarker(marker, signature, footer, signature_once)
                while True:
                    chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                    if not chunk:
                        break
                    if cap is not None:
                        try:
                            cap.write(chunk.decode("utf-8", "replace"))
                            cap.flush()
                        except OSError:
                            cap = None
                    piece = markerer.feed(chunk).encode("utf-8")
                    if piece:
                        self.wfile.write(f"{len(piece):X}\r\n".encode("ascii") + piece + b"\r\n")
                        self.wfile.flush()
                piece = markerer.flush().encode("utf-8")
                if piece:
                    self.wfile.write(f"{len(piece):X}\r\n".encode("ascii") + piece + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
                if cap is not None:
                    cap.close()
            else:
                out_kind = "json"
                data = resp.read()
                out_ctype = ctype or "application/json"
                head = data[:64].lstrip()
                if status >= 400 and (status == 429 or QUOTA_RX.search(data.decode("utf-8", "replace"))):
                    return status, out_kind, ctype, True, data, None
                # The caller edge always streams; rebuild a proper single JSON
                # object for non-stream callers (compactions, litellm's
                # non-stream provider path) instead of forwarding raw SSE bytes.
                if status == 200 and (head.startswith(b"event:") or head.startswith(b"data:")):
                    assembled = assemble_sse(data)
                    if assembled is not None:
                        attempt["usage"] = usage_counts(assembled.get("usage"))
                        response_status = assembled.get("status")
                        if response_status in ("completed", "incomplete", "failed"):
                            attempt["terminal_type"] = f"response.{response_status}"
                        headerer = SummaryMarker("", signature, footer, signature_once)
                        for item in assembled.get("output") or []:
                            headerer._sign_message_item(item)
                        self._signature_emitted = headerer.signature_emitted
                        self._footer_emitted = headerer.footer_emitted
                        response_model = assembled.get("model")
                        if isinstance(response_model, str):
                            self._response_model = response_model
                        data = json.dumps(assembled).encode("utf-8")
                        out_ctype = "application/json"
                self.send_response(status)
                self.send_header("Content-Type", out_ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            return status, out_kind, ctype, False, None, None
        finally:
            attempt["status"] = status
            if markerer is not None:
                attempt["usage"] = markerer.usage
                attempt["terminal_type"] = markerer.terminal_type
                attempt["response_model"] = markerer.response_model
                self._signature_emitted = markerer.signature_emitted
                self._footer_emitted = markerer.footer_emitted
                self._response_model = markerer.response_model
            conn.close()


def main():
    server = JevHTTPServer(LISTEN, Handler)
    server.daemon_threads = True
    try:
        os.chmod(LOG_PATH, 0o600)
    except OSError:
        pass
    print(f"[jev-router] ready on {LISTEN[0]}:{LISTEN[1]}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
