# Model and effort usage (`model_usage.py`)

`scripts/model_usage.py` reads native Claude Code, Codex and AgY logs without changing them.
By default, `save` keeps one row per session in `~/.local/state/session-docs/model-usage.jsonl`.
Override the location with `--out` or `MODEL_USAGE_OUT` to reuse an existing history, including a
previous `docs/sessions/model-usage.jsonl`. Keep the history and raw reports private. They can include
session IDs, titles, local paths and part of the first AgY prompt.

## Recording metadata in a session document

`meta --apply` writes two bullets into the document's metadata block under the H1 (or creates the block):

```markdown
- 模型：claude-opus-5-5
- 推理強度：high
```

```bash
uv run --no-project <skill-dir>/scripts/model_usage.py meta --apply <document.md>
uv run --no-project <skill-dir>/scripts/model_usage.py save
```

- `meta` finds the running session from `CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID`. Without either (for
  example AgY), pass `--tool agy|codex|claude`: it then takes the latest session of that tool that started in
  the current directory, and fails rather than guess when there is none. `--session ID` picks one explicitly.
  It prints the chosen session on stderr; check it matches before relying on the bullets.
- The values cover the session so far. If the model or effort changed, the bullets list each one with its
  count (`high×40、medium×5`). Subagents are not included.
- Existing 模型 / 推理強度 bullets are never overwritten: each run adds a new pair after the last existing one
  (a note that already holds an earlier step's model gets the current session's model as a second pair).
  A pair identical to one already present is skipped; if the session's counts changed since the last run, a
  new pair is added rather than the old one edited.
- Do not copy token numbers into the document unless the user asks.

## Usage reports

Reports merge the saved history file with live transcripts, so purged sessions still appear:

```bash
uv run --no-project <skill-dir>/scripts/model_usage.py [summary|sessions|roles] [--tool claude|codex|agy] [--since YYYY-MM-DD] [--main-only] [--json]
```

- `roles` groups subagent sessions by role, model and effort. Claude gets the role from the subagent metadata
  file. Codex uses either the rollout's session metadata or `source.subagent.thread_spawn`.
- No packages are needed. Sandbox cache errors follow the `UV_CACHE_DIR` rule in `SKILL.md`.
- Units differ: Claude counts API responses, Codex counts turns, AgY counts generations. AgY has no token data
  (its protobuf schema is undocumented), so its token columns show `-`.
- Codex `guardian` sessions (the automatic permission reviewer) are excluded unless `--include-guardian`
  is given.
- Codex compresses older sessions to `.jsonl.zst`. They are read through the `zstd` command; without it the
  script warns on stderr and skips them, so Codex history is incomplete.
- AgY fields were found by inspecting real data; if a report shows many `unknown` efforts, the format changed.
