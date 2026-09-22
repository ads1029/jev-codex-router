"""Validated, reloadable Jev routing policy."""
import copy
import json
import math
import os
import re
import hashlib
import threading
import time

LUNA = "gpt-5.6-luna"
TERRA = "gpt-5.6-terra"
SOL = "gpt-5.6-sol"
ASTRA = "gpt-6-astra"
TIERS = (LUNA, TERRA, SOL, ASTRA)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAIN_SUPPORTED_EFFORTS = ("low", "medium", "high", "xhigh")
SUBAGENT_SUPPORTED_PAIRS = {
    (LUNA, "high"), (LUNA, "xhigh"), (TERRA, "medium"),
    (SOL, "medium"), (SOL, "high"),
    (ASTRA, "low"), (ASTRA, "medium"),
}
SUPPORTED_PAIRS = {(SOL, effort) for effort in MAIN_SUPPORTED_EFFORTS} | SUBAGENT_SUPPORTED_PAIRS
DEFAULT_POLICY_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "config", "routing-policy.json"
)
POLICY_PATH = os.environ.get(
    "JEV_ROUTING_POLICY_PATH",
    os.path.join(os.path.expanduser("~"), ".codex", "codex-router", "jev-routing-policy.json"),
)
_POLICY_LOCK = threading.RLock()
MODEL_PROFILES = {
    LUNA: "Fast bounded reasoning and focused checks.",
    TERRA: "Repository exploration, reading, and routine implementation.",
    SOL: "Coordinator and autonomous multi-step implementation.",
    ASTRA: "Escalation diagnosis, architecture judgment, and independent review.",
}


def validate_policy(data):
    if not isinstance(data, dict) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", str(data.get("version", ""))):
        raise ValueError("policy version must be a short identifier")
    if set(data) != {"version", "main", "subagents"}:
        raise ValueError("unknown or missing top-level policy fields")
    main = data.get("main")
    if not isinstance(main, dict) or main.get("model") != SOL:
        raise ValueError("main.model must remain gpt-5.6-sol")
    if set(main) != {"model", "default_effort", "efforts"}:
        raise ValueError("unknown or missing main policy fields")
    efforts = main.get("efforts")
    if (not isinstance(efforts, dict) or not efforts
            or any(key not in EFFORTS or not isinstance(value, str) or not value.strip()
                   for key, value in efforts.items())):
        raise ValueError("main.efforts must contain described supported efforts")
    if main.get("default_effort") not in efforts:
        raise ValueError("main.default_effort must be enabled")
    if any(effort not in MAIN_SUPPORTED_EFFORTS for effort in efforts):
        raise ValueError("main effort is outside the supported capability set")
    subagents = data.get("subagents")
    routes = subagents.get("routes") if isinstance(subagents, dict) else None
    if not isinstance(subagents, dict) or set(subagents) != {"default_route", "routes"}:
        raise ValueError("unknown or missing subagents policy fields")
    if not isinstance(routes, dict) or not routes:
        raise ValueError("subagents.routes must be a non-empty object")
    pairs = set()
    for key, item in routes.items():
        if not re.fullmatch(r"[a-z0-9._-]+:[a-z]+", key) or not isinstance(item, dict):
            raise ValueError(f"invalid sub-agent route id: {key}")
        if set(item) != {"model", "effort", "description"}:
            raise ValueError(f"unknown or missing fields for {key}")
        if (item.get("model"), item.get("effort")) not in SUBAGENT_SUPPORTED_PAIRS:
            raise ValueError(f"unsupported sub-agent route: {key}")
        pair = (item["model"], item["effort"])
        if pair in pairs:
            raise ValueError(f"duplicate sub-agent model/effort pair: {key}")
        pairs.add(pair)
        if not isinstance(item.get("description"), str) or not item["description"].strip():
            raise ValueError(f"missing description for {key}")
    if subagents.get("default_route") not in routes:
        raise ValueError("subagents.default_route must be enabled")
    return copy.deepcopy(data)


def _questions(main_efforts, subagent_routes, descriptions):
    main_questions = {
    "main_effort": {
        "type": "choice",
        "instructions": {
            "question": "How much reasoning should the Sol coordinator use for this user turn?",
            "objective": "Choose the smallest sufficient effort for the configured Main model.",
            "evidence": (
                "Judge the active goal, request, recent assistant intent, next action and tool evidence. "
                "A short control request such as continue inherits the unfinished goal's difficulty."
            ),
            "boundaries": main_efforts,
        },
        "criteria": {effort: {"reasoning_effort": effort} for effort in main_efforts},
    }
    }
    subagent_questions = {
    "subagent_route": {
        "type": "choice",
        "instructions": {
            "question": "Which fixed model and effort best fit this bounded sub-agent task?",
            "objective": (
                "Choose sufficient capability for the whole delegated task. The route is locked "
                "for the sub-agent lifetime, including investigation, execution and verification."
            ),
            "routes": descriptions,
        },
        "criteria": {
            key: {"model": model, "reasoning_effort": effort}
            for key, (model, effort) in subagent_routes.items()
        },
    }
    }
    return main_questions, subagent_questions


def apply_policy(data):
    global _POLICY, POLICY_VERSION, MAIN_MODEL, MAIN_EFFORTS, MAIN_DEFAULT_EFFORT
    global SUBAGENT_ROUTES, SUBAGENT_DEFAULT_ROUTE, ROUTE_PAIRS
    global MAIN_QUESTIONS, SUBAGENT_QUESTIONS, QUESTIONS
    checked = validate_policy(data)
    main = checked["main"]
    items = checked["subagents"]["routes"]
    main_efforts = tuple(main["efforts"])
    subagent_routes = {key: (item["model"], item["effort"]) for key, item in items.items()}
    main_questions, sub_questions = _questions(
        main["efforts"], subagent_routes,
        {key: item["description"] for key, item in items.items()},
    )
    with _POLICY_LOCK:
        _POLICY = checked
        POLICY_VERSION = checked["version"]
        MAIN_MODEL = main["model"]
        MAIN_EFFORTS = main_efforts
        MAIN_DEFAULT_EFFORT = main["default_effort"]
        SUBAGENT_ROUTES = subagent_routes
        SUBAGENT_DEFAULT_ROUTE = checked["subagents"]["default_route"]
        ROUTE_PAIRS = SUBAGENT_ROUTES
        MAIN_QUESTIONS = main_questions
        SUBAGENT_QUESTIONS = sub_questions
        QUESTIONS = SUBAGENT_QUESTIONS
    return policy_document()


def load_policy(path=None):
    path = path or POLICY_PATH
    source = path if os.path.exists(path) else DEFAULT_POLICY_PATH
    with open(source, encoding="utf-8") as handle:
        return apply_policy(json.load(handle))


def policy_document():
    with _POLICY_LOCK:
        return copy.deepcopy(_POLICY)


def policy_revision():
    canonical = json.dumps(policy_document(), ensure_ascii=False,
                           sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def policy_payload():
    return {
        "config": policy_document(),
        "revision": policy_revision(),
        "source": "user_file" if os.path.exists(POLICY_PATH) else "default",
        "path": POLICY_PATH,
        "main_supported_efforts": list(MAIN_SUPPORTED_EFFORTS),
        "subagent_supported_pairs": [
            {"model": model, "effort": effort}
            for model, effort in sorted(SUBAGENT_SUPPORTED_PAIRS)
        ],
    }


def save_policy(data, path=None):
    path = path or POLICY_PATH
    checked = validate_policy(data)
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    stamp = f"{time.strftime('%Y%m%dT%H%M%S')}-{os.getpid()}-{time.time_ns()}"
    if os.path.exists(path):
        backup = f"{path}.backup-{stamp}"
        with open(path, "rb") as source, open(backup, "xb") as target:
            target.write(source.read())
        os.chmod(backup, 0o600)
    temporary = f"{path}.tmp-{os.getpid()}-{threading.get_ident()}"
    with open(temporary, "x", encoding="utf-8") as handle:
        json.dump(checked, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    return apply_policy(checked)


load_policy()


def _answer(answers, name, choices):
    answer = answers.get(name) if isinstance(answers, dict) else None
    if not isinstance(answer, dict):
        raise ValueError(f"missing {name} decision")
    choice = answer.get("choice")
    if not isinstance(choice, str) or choice not in choices:
        raise ValueError(f"unknown {name} choice")
    probabilities = answer.get("probabilities")
    if probabilities is not None:
        if not isinstance(probabilities, dict) or set(probabilities) != set(choices):
            raise ValueError("incomplete route distribution")
        values = list(probabilities.values())
        if any(isinstance(p, bool) or not isinstance(p, (int, float))
               or not math.isfinite(p) or not 0 <= p <= 1 for p in values):
            raise ValueError("invalid route probabilities")
        if abs(sum(values) - 1) > 0.02 or probabilities[choice] < max(values) - 1e-6:
            raise ValueError("inconsistent route distribution")
    confidence = answer.get("confidence")
    if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        confidence = None
    return choice, confidence, probabilities


def main_decision_from_answers(answers):
    effort, confidence, probabilities = _answer(answers, "main_effort", MAIN_EFFORTS)
    return {
        "model": MAIN_MODEL, "effort": effort, "speed": "default", "gate": "main_decision",
        "confidence": confidence, "probabilities": probabilities,
        "chosen_probability": probabilities.get(effort) if probabilities else None,
        "policy_version": POLICY_VERSION,
    }


def subagent_decision_from_answers(answers):
    choice, confidence, probabilities = _answer(answers, "subagent_route", SUBAGENT_ROUTES)
    model, effort = SUBAGENT_ROUTES[choice]
    return {
        "model": model, "effort": effort, "speed": "default", "gate": "subagent_decision",
        "confidence": confidence, "probabilities": probabilities,
        "chosen_probability": probabilities.get(choice) if probabilities else None,
        "policy_version": POLICY_VERSION,
    }


def decision_from_answers(answers):
    """Compatibility entry point: validate a sub-agent route."""
    return subagent_decision_from_answers(answers)


def route(tier, depth, conf=None, step=None):
    """Accept only routes exposed by the coordinator policy."""
    valid = tier == MAIN_MODEL and depth in MAIN_EFFORTS
    valid = valid or (tier, depth) in SUBAGENT_ROUTES.values()
    if not valid:
        raise ValueError("invalid model/effort route")
    return tier, depth, "default", "apply"


def expected_route_enabled(role, model, effort):
    """Return whether a corpus expectation is enabled by the active policy."""
    if role == "main":
        return model == MAIN_MODEL and effort in MAIN_EFFORTS
    if role == "subagent":
        return (model, effort) in SUBAGENT_ROUTES.values()
    return False
