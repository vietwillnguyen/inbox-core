# Evidence

Scored summaries of real-model runs belong here: numbers, category names, case ids and redacted error reasons only, never keys, message text or raw provider responses.

Results from one real client are recorded: [Vietnam Hearts, 2026-12-06](vietnam-hearts-2026-12-06.md), on 114 cases with `openrouter/google/gemini-3.5-flash-lite`.
Both gates passed (executive recall 100%, groundedness 90.0% and 92.0%), after configuration changes, and it covers one client.
The test suite itself still uses fakes only.

To record another run, with `inbox-core[litellm]` installed and `GEMINI_API_KEY` set in the environment:

```sh
uv run python -m inbox_core.evals triage \
    --config src/inbox_core/examples/tool_library/client.toml \
    --golden src/inbox_core/examples/tool_library/golden.toml \
    --require-every-language --out docs/evidence/triage-gemini-flash-lite.json

uv run python -m inbox_core.evals groundedness \
    --config src/inbox_core/examples/tool_library/client.toml \
    --golden src/inbox_core/examples/tool_library/golden.toml \
    --knowledge src/inbox_core/examples/tool_library/knowledge.md \
    --out docs/evidence/groundedness-gemini-flash-lite.json
```

Read the JSON before committing it.
