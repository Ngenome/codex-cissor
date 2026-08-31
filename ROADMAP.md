# codex-cissor Roadmap (CLI: `cissor`)

Captured from brainstorming on 2026-08-31. Current shipping surface: inspect / show /
summarize / fork / edit (drop, replace, trim-outputs, trim-inputs, uncompact) / validate / config.

## 1. `cissor export` — conversation → Markdown (archival)

- Render a session (or selection) to Markdown with metadata header (session id, cwd,
  model, dates, compaction points), turn headings, message/tool-call/tool-output blocks.
- Scope flags: `--scope full|post-compact` (see §5), `--include-tool-outputs`,
  `--include-reasoning`.
- Output strategies:
  - `transcript` — plain chronological transcript (default)
  - `chronicle` — the conversation-chronicle skill format (see §6)
  - `index-only` — just the event index
- `--out DIR` writes `INDEX.md` + numbered segments (`0001-YYYY-MM-DD-HHMM-title.md`)
  when using chronicle strategy; otherwise a single `.md`.

## 2. `cissor ask` — sessioned QA against oversized targets ("search using another LLM")

Goal: answer questions about a target the agent must NOT load into its own context
(giant JSON, log dump, or a whole session — including pre-compaction history).

- `cissor ask <target> "question"` where target = session ref, selection, or **any file path**.
- Model choice separate from summarizer: `ask_model` config (large-context model,
  e.g. a 1M-context provider via OpenRouter).
- If target fits the model window → send whole content + question in one call.
- Else → chunked map-reduce: per-chunk extraction keyed to the question, then reduce
  into a grounded answer (cite chunk/item ranges where possible).
- **Stateful**: answer prints with an `ask id`; turns stored in
  `~/.codex/cxcm/asks/<id>.json` (target ref + content hash for cache, Q/A turns).
  Follow-ups: `cissor ask <ask-id> "follow up"` reuses the ingested target.
- Agent use case: "what is the schema of this 900K JSON?" without reading it.

## 3. `cissor extract` — surgery: store a portion of context into a file

- `cissor extract <session> --turns X-Y --out dump.md [--format md|json|raw]`
- `json` = the actual response_item payloads (re-importable later);
  `md` = readable; `raw` = original JSONL lines.
- Killer combo: `--replace-with-pointer` → extracts the span to a file AND replaces it
  in the fork with a one-line pointer note ("archived at <path>, N tokens, was turns
  X-Y") — context eviction with a recovery pointer instead of lossy summary.
- Then optionally drop/replace the span as usual.

## 4. User-editable style prompts

- Move built-in style prompts (chronicle / index / short / key-points, plus `ask`
  map/reduce prompts) out of code into `~/.codex/cxcm/styles/<name>.md`.
- First run materializes defaults; edits persist across upgrades; `--style` accepts
  any file in that dir; `cissor styles list|show|edit|reset <name>`; custom styles free.
- Built-ins remain compiled-in as fallback/reset source.

## 5. History beyond compaction

- `--scope full` on selection flags: number ALL response items in the file
  (pre-compaction included), not just the effective window. Default stays post-compact.
- `cissor history <session>` — list compaction points (line, timestamp, summary preview,
  items hidden) so the agent can see what is recoverable.
- Combined with `ask`: query pre-compaction content without restoring it
  (`cissor ask <session> --scope full "what did we decide about X early on?"`).

## 6. `cissor index` — LLM-generated event index for fast location

- `cissor index <session> [--scope ...]` → per-turn-range event index ("turns 5-9:
  <event> — <one-line description>"), written to INDEX.md-compatible format.
- Where it writes: `--out docs/chronicles/` (chronicle-skill layout, numbered segments
  + master INDEX.md), or cissor state for pure lookup use.
- `cissor index <session> --locate "needle"` → returns matching turn ranges so the agent
  can then `show`/`extract` exactly those turns.
- Chronicle skill integration: the skill (pasted in chat, agent-invoked, manual prose)
  defines the durable format. cissor can GENERATE the same artifacts directly from
  rollout files (more reliable — full data, exact turn boundaries):
  - `export --strategy chronicle` = backfill a chronicle for an old session;
  - `index` = maintain the INDEX.md event-index layer;
  - event-index items become the navigation layer; state section generated from the
    last turns + assistant summaries.

## Sequencing suggestion

1. §4 styles-as-files (small, unlocks tuning everything else)
2. §1 export + §3 extract (shared rendering code, immediate archival value)
3. §5 scope=full + history listing (prereq for clean §6)
4. §6 index (+ chronicle generation)
5. §2 ask (biggest new machinery: session store, chunked QA, caching)
