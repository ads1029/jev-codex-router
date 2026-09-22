# Jev Router agent instructions

## Safety

- Never print, log, commit, or transmit the TypeSafe key, router caller secret, or ChatGPT tokens.
- Bind only to `127.0.0.1`; never expose either local router publicly.
- Back up `~/.codex/config.toml` and `~/.codex/AGENTS.md` before changes.
- Use Codex Router CLI for managed configuration. `user-models.json` and `generic-providers.json` are documented user-owned state; never hand-edit generated `litellm.yaml` or managed TOML blocks.
- Preserve unrelated Codex settings, models, profiles, and authentication.

## Required contract

- Main thread is always `gpt-5.6-sol`; its enabled subset of `low|medium|high|xhigh` comes from the validated routing policy and Jev selects once per `root_turn_id`.
- Sub-Agents lock on first request to an enabled routing-policy template within: Luna high/xhigh, Terra medium, Sol medium/high, Astra low/medium.
- Astra is an escalation Sub-Agent only. Jev routes an already-created Sub-Agent; it never creates one.
- Existing routes never change on Jev error or native quota failure. No external model fallback.
- TypeSafe key is read only from mode-0600 `~/.jev.env`.

## Verification

Run before reporting completion:

```sh
python3 -m unittest discover -s server -p 'test_*.py'
python3 poc/route_poc.py --dry
curl -s http://127.0.0.1:4321/health
~/.local/share/codex-router/bin/model-router codex status
~/.local/share/codex-router/bin/model-router codex doctor
```

Confirm `jev/auto` exists in the merged catalog, is visible, and is the router default. A live Jev classification requires a valid key; absence of the key is a documented partial verification, not a reason to invent or request its value in chat. Codex Desktop must be fully restarted by the user to load global config changes.
