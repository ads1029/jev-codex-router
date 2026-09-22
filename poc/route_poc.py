#!/usr/bin/env python3
"""Jev Codex Router — semantic routing policy probe.

The task corpus may contain both main-thread turns and delegated sub-agent
tasks. A live run compares the complete model/effort route against the gold
label; --dry validates the corpus and request shapes without spending credits.

Usage: python3 route_poc.py [--dry] [--tasks tasks.json] [--model jev-latest]
Key lookup: mode-0600 ~/.jev.env only.
"""
import argparse, json, os, stat, sys, time, urllib.error, urllib.request

API = "https://api.typesafe.ai/v1/systemone"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
from routing_policy import (
    MAIN_QUESTIONS, MODEL_PROFILES, POLICY_VERSION, SUBAGENT_QUESTIONS,
    decision_from_answers, main_decision_from_answers, route,
    subagent_decision_from_answers,
)

CANDIDATES = MODEL_PROFILES


def route_for(tier, depth):
    return route(tier, depth)[:3]


def questions(role="subagent"):
    return MAIN_QUESTIONS if role == "main" else SUBAGENT_QUESTIONS


def parse_decision(role, answers):
    parser = main_decision_from_answers if role == "main" else subagent_decision_from_answers
    return parser(answers)


def expected_pair(task):
    expected = task.get("expect")
    if not isinstance(expected, dict):
        raise ValueError("expect must contain model and effort")
    model, effort = expected.get("model"), expected.get("effort")
    route(model, effort)
    return model, effort


def task_state(task):
    role = task.get("role")
    if role not in ("main", "subagent"):
        raise ValueError("role must be main or subagent")
    text = task.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    previous = task.get("previous_assistant", "")
    latest_tool = task.get("latest_tool_result", "")
    step_type = task.get("step_type", "user_turn")
    state = {
        "task": text,
        "signals": task.get("signals", {}),
        "step": {"type": step_type},
        "routing_role": role,
        "current_goal": task.get("current_goal", text),
        "recent_assistant_intent": previous,
        "inherited_next_action": task.get("inherited_next_action", previous),
        "latest_tool_result": latest_tool,
    }
    if previous:
        state["previous_assistant"] = previous
    if latest_tool:
        state["step"]["last_tool_output_tail"] = latest_tool
    return role, state


def load_key():
    """Read the key only from a protected ~/.jev.env file."""
    path = os.path.expanduser("~/.jev.env")
    try:
        if stat.S_IMODE(os.stat(path).st_mode) != 0o600:
            return ""
        for line in open(path, encoding="utf-8"):
            if line.strip().startswith("TYPESAFE_API_KEY="):
                return line.split("=", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ""

def post_json(url, key, body, attempts=3):
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                         headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 529, 503) and i < attempts - 1:
                time.sleep(0.5 * 2 ** i)
                continue
            raise RuntimeError(f"HTTP {e.code}; no routing decision.")
        except Exception as e:
            if i < attempts - 1:
                time.sleep(0.5 * 2 ** i)
                continue
            raise RuntimeError(f"connection failed: {e!r}")

def run(args):
    tasks = json.load(open(args.tasks, encoding="utf-8"))
    key = load_key()
    if not args.dry and not key:
        print("!! TYPESAFE_API_KEY not found in mode-0600 ~/.jev.env. Use --dry to validate payloads.")
        return 2
    results = []
    for t in tasks:
        try:
            role, state = task_state(t)
            expected = expected_pair(t)
        except ValueError as exc:
            print(f"#{t.get('id', '?'):>3}  INVALID FIXTURE: {exc}")
            return 2
        q = questions(role)
        body = {"model": args.model, "state": state, "questions": q}
        if args.dry:
            print(f"[dry] #{t['id']} {role:<8} expect={expected[0]}@{expected[1]}: {t['text'][:58]}")
            continue
        started = time.perf_counter()
        try:
            resp = post_json(API, key, body)
            ans = resp.get("answers", {})
            decision = parse_decision(role, ans)
            model, effort, speed = (decision["model"], decision["effort"], decision["speed"])
            confidence = decision["confidence"]
            ms = round((time.perf_counter() - started) * 1000)
            usage = resp.get("usage", {}) or {}
            results.append({"id": t["id"], "tier": model, "conf": confidence, "policy_version": POLICY_VERSION,
                            "depth": effort, "model": model, "effort": effort, "speed": speed,
                            "role": role, "expect": expected, "ms": ms,
                            "in_tok": usage.get("input_tokens") or usage.get("inputTokens")})
            observed = (model, effort)
            flag = "" if expected == observed else f"  (expected: {expected[0]}@{expected[1]})"
            print(f"#{t['id']:>3}  {role:<8} {model:<14} conf={confidence} -> @{effort} [{speed}]  {ms} ms{flag}")
        except Exception as e:
            print(f"#{t['id']:>3}  ERROR: {e}")
    if results:
        import statistics
        total_tok = sum((r["in_tok"] or 0) for r in results)
        lat = [r["ms"] for r in results]
        agree = sum(1 for r in results if tuple(r["expect"]) == (r["model"], r["effort"]))
        print("-" * 96)
        print(f"{len(results)} tasks · median latency {statistics.median(lat):.0f} ms · {total_tok} tokens in (≈ ${total_tok/1e6*0.042:.5f}) · full-route agreement {agree}/{len(results)}")
    return 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--tasks", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "tasks.json"))
    ap.add_argument("--model", default="jev-latest")
    return run(ap.parse_args())

if __name__ == "__main__":
    sys.exit(main())
