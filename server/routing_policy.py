"""Jev contracts for a stable Sol coordinator and task-scoped sub-agents."""
import math

POLICY_VERSION = "coordinator-v1"
LUNA = "gpt-5.6-luna"
TERRA = "gpt-5.6-terra"
SOL = "gpt-5.6-sol"
ASTRA = "gpt-6-astra"
TIERS = (LUNA, TERRA, SOL, ASTRA)
MODEL_PROFILES = {
    LUNA: "Fast bounded reasoning and focused checks.",
    TERRA: "Repository exploration, reading, and routine implementation.",
    SOL: "Coordinator and autonomous multi-step implementation.",
    ASTRA: "Escalation diagnosis, architecture judgment, and independent review.",
}
MAIN_EFFORTS = ("low", "medium", "high", "xhigh")
SUBAGENT_ROUTES = {
    "luna:high": (LUNA, "high"),
    "luna:xhigh": (LUNA, "xhigh"),
    "terra:medium": (TERRA, "medium"),
    "sol:medium": (SOL, "medium"),
    "sol:high": (SOL, "high"),
    "astra:low": (ASTRA, "low"),
    "astra:medium": (ASTRA, "medium"),
}
ROUTE_PAIRS = SUBAGENT_ROUTES
EFFORTS = ("low", "medium", "high", "xhigh", "max")

MAIN_QUESTIONS = {
    "main_effort": {
        "type": "choice",
        "instructions": {
            "question": "How much reasoning should the Sol coordinator use for this user turn?",
            "objective": "Choose the smallest sufficient effort. The model is always GPT-5.6 Sol.",
            "evidence": (
                "Judge the active goal, request, recent assistant intent, next action and tool evidence. "
                "A short control request such as continue inherits the unfinished goal's difficulty."
            ),
            "boundaries": {
                "low": "Settled path: execute, summarize, delegate, format or confirm; no new strategy.",
                "medium": "Routine judgment, a small plan, or ordinary code analysis.",
                "high": "Multi-step planning, difficult debugging, edge cases, or strict verification.",
                "xhigh": "High-risk or cross-system work with competing strategies and extended reasoning.",
            },
        },
        "criteria": {effort: {"reasoning_effort": effort} for effort in MAIN_EFFORTS},
    }
}

SUBAGENT_QUESTIONS = {
    "subagent_route": {
        "type": "choice",
        "instructions": {
            "question": "Which fixed model and effort best fit this bounded sub-agent task?",
            "objective": (
                "Choose sufficient capability for the whole delegated task. The route is locked "
                "for the sub-agent lifetime, including investigation, execution and verification."
            ),
            "routes": {
                "luna:high": "Narrow work requiring careful reasoning, checking, or synthesis.",
                "luna:xhigh": "Bounded but reasoning-deep work that does not need a stronger model.",
                "terra:medium": "Repository exploration, reading, routine implementation, or parallel investigation.",
                "sol:medium": "Multi-step implementation or autonomous judgment.",
                "sol:high": "Complex debugging, strict verification, or security review.",
                "astra:low": (
                    "Focused escalation or independent check with a settled diagnostic path."
                ),
                "astra:medium": (
                    "Escalation only: stalled diagnosis, architecture decision, contradictory evidence, "
                    "high-risk review, or an independent second opinion."
                ),
            },
        },
        "criteria": {
            key: {"model": model, "reasoning_effort": effort}
            for key, (model, effort) in SUBAGENT_ROUTES.items()
        },
    }
}

QUESTIONS = SUBAGENT_QUESTIONS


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
        "model": SOL, "effort": effort, "speed": "default", "gate": "main_decision",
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
    valid = tier == SOL and depth in MAIN_EFFORTS
    valid = valid or (tier, depth) in SUBAGENT_ROUTES.values()
    if not valid:
        raise ValueError("invalid model/effort route")
    return tier, depth, "default", "apply"
