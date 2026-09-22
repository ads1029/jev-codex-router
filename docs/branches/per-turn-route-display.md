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
Delegation · Terra medium ×2 · Astra medium ×1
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

- [ ] Branch created from the confirmed working state.
- [ ] Existing uncommitted coordinator/dashboard work captured without `.verification` artifacts or secrets.
- [ ] SQLite supports atomic per-turn display claims and durable delegation records.
- [ ] Main header appears once across commentary, tool continuation, retry, and final answer.
- [ ] Tool-only first response releases the claim so later visible text receives the header.
- [ ] Sub-Agent routes never appear as the Main route.
- [ ] Main final answer aggregates completed/observed Sub-Agent routes by model and effort.
- [ ] `off`, `per_turn`, and `per_message` modes are covered.
- [ ] Compaction and JSON/structured-output paths are not modified.
- [ ] Replayed presentation text is stripped before Jev and native model calls.
- [ ] Service restart, concurrent claim, parent/child isolation, and unknown identity behavior are tested.
- [ ] Unit tests, dry semantic corpus, health, Codex Router status, and doctor executed.
- [ ] Live Desktop-compatible SSE and non-stream behavior verified.
- [ ] Branch diff reviewed against this document with every applicable item checked.
- [ ] Feature branch merged into `main` with a clean repository state except documented local artifacts.

## Verification record

Pending implementation.
