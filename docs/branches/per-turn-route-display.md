# Per-turn route display

Branch: `codex/per-turn-route-display`

## Goal

Make routing visible without asking the model to self-report:

- Prefix the first non-empty Main assistant text in each user root turn with the route actually sent upstream.
- Keep Sub-Agent routes separate from the Main label.
- Append a compact delegation summary to the Main final answer after Sub-Agents have been observed.
- Preserve structured logs as the source of truth; presentation text is never parsed for statistics or replayed upstream.

## Display contract

Main header:

```text
Jev route · Main · Sol high
```

Final delegation summary when the turn created Sub-Agents:

```text
Delegation · Terra medium ×2 · Astra medium
```

Rules:

- Display mode supports `off`, `per_turn`, and legacy `per_message`; default deployment mode is `per_turn`.
- `per_turn` is keyed by `(thread_id, root_turn_id)` and persisted in SQLite.
- A tool-only response does not consume the header; the next response with non-empty Main text may display it.
- Background compaction and strict structured-output calls receive no presentation text.
- Sub-Agent responses are not prefixed into content returned to Main. Their routes are recorded by parent/root identity and summarized only in Main final text.
- Headers and summaries are stripped before classification and upstream replay.
- “Route” means the model and effort sent in the upstream request. Provider-reported model is logged separately when available; missing confirmation remains unknown.

## Acceptance checklist

- [x] Branch created from the confirmed working state.
- [x] Existing uncommitted coordinator/dashboard work captured without `.verification` artifacts or secrets.
- [x] SQLite supports atomic per-turn display claims and durable delegation records.
- [x] Main header appears once across commentary, tool continuation, retry, and final answer.
- [x] Tool-only first response releases the claim so later visible text receives the header.
- [x] Sub-Agent routes never appear as the Main route.
- [x] Main final answer aggregates completed/observed Sub-Agent routes by model and effort.
- [x] `off`, `per_turn`, and `per_message` modes are covered.
- [x] Compaction and JSON/structured-output paths are not modified.
- [x] Replayed presentation text is stripped before Jev and native model calls.
- [x] Service restart, stale-claim recovery, concurrent claim, parent/child isolation, and unknown identity behavior are tested.
- [x] Unit tests, dry semantic corpus, health, Codex Router status, and doctor executed.
- [x] Desktop-compatible SSE behavior verified live; non-stream reconstruction verified by unit test.
- [x] Branch diff reviewed against this document with every applicable pre-merge item checked.
- [x] Feature branch merged into `main` with a clean repository state except documented local artifacts.

## Verification record

- Unit suite: 72 tests passed.
- Syntax: Python compilation, shell parsing, and `git diff --check` passed.
- Semantic corpus: all 16 dry-run cases loaded with their expected route.
- Service: launchd reinstall and `GET /health` passed; display mode is `per_turn`, mode-file permissions are `0600`.
- Router: `jev/auto` is the managed default and the background services are running.
- Live Main route: Codex CLI returned `Jev route · Main · Sol low` followed by the requested answer.
- Live delegation: one real child was persisted as `gpt-6-astra@low`; the Main final answer ended with `Delegation · Astra low`, while child responses had no Main header.
- Structured log: records request `model/effort`, provider `response_model`, display gate, header emission, delegation emission, and parent root-turn identity.
- Non-stream: SSE assembly plus the same response mutator produced one header and one final-answer delegation footer.
- Doctor: all router/Jev checks passed except the existing host prerequisite `Node.js v22.12.0; 22.19 or newer required` (exit 1). This does not affect the running Python Jev service, but remains an environment maintenance item.
- Negative integration attempt retained: a handcrafted Responses request without the native Codex caller envelope returned HTTP 502; no success was inferred from it.
- Merge: `codex/per-turn-route-display` was merged locally into `main` as `9ade420`; the 72-test suite, dry corpus, service reinstall, health check, and Router status all passed again from `main`.
