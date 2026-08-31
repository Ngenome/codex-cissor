---
name: cissor
description: Codex session context management via the cissor CLI — inspect what is consuming a session's context window, fork-then-safely-edit sessions (never edit a live session), summarize or evict spans to free context, query pre-compaction history, export conversations to markdown archives, and ask questions about oversized files or session history via another LLM without loading them into your context. Use when the conversation is getting large and needs trimming/condensing/compacting, when the user asks what was discussed where in past sessions, when locating topics in session history, when archiving a conversation to markdown, when a file is too large to read fully and needs querying, or when forking/resuming codex sessions comes up.
---

# cissor — Codex context manager (package: codex-cissor)

`cissor` (globally installed CLI) inspects, forks, summarizes, and safely edits Codex
session rollouts in `~/.codex/sessions/`. Full reference: `cissor --help` or the
README in the codex-cissor repo (https://github.com/Ngenome/codex-cissor).

## Non-negotiable rules

1. **This is usually user-prompted.** Expect the user to ask for a trim/diet/cleanup —
   then execute, validate, and hand back the new session id. Agent-initiated context
   edits are the rare exception, not a habit.
2. **You cannot jump into a fork yourself.** After editing, keep working in the current
   session; the deliverable is the fork's session id, which the USER resumes with
   `codex resume <id>`. Moving into the fork is the human's move, not yours.
3. **Originals are immutable.** cissor never edits a canonical session in place — there
   is no override. Every change happens on a fork draft stored in
   `~/.codex/cxcm/forks/` (invisible to Codex until published). If the target is an
   original session, fork it first.
4. **Fork explicitly, then pass the id everywhere.** Forking is agent-invoked:
   `cissor fork <session>` returns a fork id, and EVERY edit/summarize/extract call
   must pass that id explicitly — `latest` is refused for edits. Multiple forks are
   fine when each is deliberate; related forks share a `channel` (default: source
   session id, inherited by fork-of-fork) and a repeat fork in the same channel
   within 30 min gets a warning pointing at the existing fork.
5. **Prefer eviction over lossy drops.** `extract --evict` moves a span to a file and
   leaves a `<context_evicted>` pointer (recovery preserved); `drop` is for junk.
   **Don't blanket-trim.** `trim-outputs --all` throws away detail — it is NOT the
   default move. Trim selectively (`--min-tokens`, targeted `--turns`/`--items`) and
   only remove outputs that are not important for the next session. Before removing
   anything, know what you are losing: the immutable original keeps everything
   (re-fork to recover), but the fork itself does not.
6. **Know the window.** Codex context windows default to 272k and are expandable to
   1M, but a hard max around ~682k triggers auto-compaction on its own — diet before
   you get there so compaction happens on your terms. Set the limit once (or ask the
   user): `cissor config set context_window_tokens 272000`; `cissor inspect` then reports
   % of window.
7. **Validate, then publish.** `cissor validate <fork-id>` must show no errors;
   `cissor publish <fork-id>` re-validates offline (no tokens spent) and only then
   copies the fork into the canonical sessions tree. Hand the user:
   `codex resume <published-id>`.
8. **Reports are context-cheap by design** — item lists print as ranges (`17-56`).
   Don't defeat this by dumping whole sessions. Token/char figures come from
   tiktoken and native string length — do not hand-roll counters.

Summaries accept custom prompts: `--prompt "…"` or `--prompt-file F` on `summarize`,
`edit replace`, and `extract --with-summary` (persistent flavors: `cissor styles`).
`inject` appends ONE message at the end — user role by default, `--role
developer|assistant` available — wrapped in `<label>` tags; no fake assistant turn
is added. Token/char figures come from
   tiktoken and native string length — do not hand-roll counters.

## Finding the session to operate on

- Your own session (self-diet): it is the newest one — `cissor list --limit 3` —
  unless a concurrent Codex session is running; then ask the user for the id.
- Any session: full/prefix id, fork name, `latest`, or file path.
- `cissor forks` shows registered forks, channels, and lineage chains.

## Workflows

### A. Self context diet (user asks: "your context is huge, trim it")

```
cissor fork latest --channel <task-slug>          # agent-invoked; returns the fork id (draft)
cissor inspect <fork-id>                          # where do tokens go?
cissor edit <fork-id> trim-outputs --all --keep-chars 300 --min-tokens 300
cissor extract <fork-id> --turns X-Y --out span.md --evict --with-summary
cissor edit <fork-id> replace --turns 1-30 --style index    # summarize old spans in place
cissor validate <fork-id>
cissor publish <fork-id>                          # offline validation gate; copies into sessions tree
# hand the published id to the user; THEY run: codex resume <id>
```

Drafts live in `~/.codex/cxcm/forks/` and are invisible to Codex until published.
`cissor publish <fork-id> --open` also launches `codex resume <id>` in the fork's
project directory for the user.

`--evict` archives the span to a file and leaves a pointer message; use it for
content worth recovering. `--with-summary` adds an LLM summary to the pointer.
Old turns that are pure noise: `cissor edit <fork> drop --turns X-Y`.

### B. Locating the past (what happened, where)

```
cissor history <session>                # compaction points + how much they hide
cissor index <session>                  # LLM event index (items A-B / turn T)
cissor index <session> --locate "pricing"   # search index, get turn ranges
cissor show <session> --items 40-56 --max-chars 1500   # read only that span
```

### C. Query without loading (oversized file or deep history)

```
cissor ask D:\data\huge.json "What are the top-level keys?"
cissor ask <session> --scope full "What did we decide about X early on?"
cissor ask <ask-id> "follow-up"         # stateful: continues that ask session
```

The target material is sent to the ask model, not into your context. Above the
token threshold it map-reduces with cited fragments. Text files only — convert
PDFs/binary first, then ask the converted file.

### D. Archival

```
cissor export <session> --out archive.md                      # clean transcript (User:/Assistant:)
cissor export <session> --strategy chronicle --chronicle-dir docs\chronicles
cissor export <session> --turns 3-9 --out span.md
```

Developer/system and synthetic user context are excluded by default
(`--include-developer` / `--include-synthetic` restores them).

## Context economy for you (the agent)

- Parse programmatically: `--json` on `list/inspect/history/validate/asks/index`.
- Scope reads: `--items`/`--turns` + `--max-chars` on `show`; never dump a session.
- Deep log dives: `cissor log --path` prints the log file path, then grep it with your
  shell tools. `cissor log --stats` gives compact aggregates (tokens saved, channels).
- Fork metadata you may need: `cissor forks --channel <ch>` shows lineage and op counts.

## Quick reference

| Goal | Command |
|---|---|
| Token breakdown | `cissor inspect <session> [--scope full]` |
| Where was X discussed | `cissor index <session> --locate X` |
| What do compactions hide | `cissor history <session>` |
| Free context, keep recovery | `cissor extract <fork> --turns A-B --out f.md --evict --with-summary` |
| Summarize old span in place | `cissor edit <fork> replace --turns A-B --style index` |
| Shrink tool outputs | `cissor edit <fork> trim-outputs --all --keep-chars 300 --min-tokens 300` |
| Ask a big file | `cissor ask <file-or-session> "question"` |
| Archive | `cissor export <session> --strategy chronicle --chronicle-dir docs\chronicles` |
| Sanity check | `cissor validate <fork-id>` |
| Finish a fork | `cissor publish <fork-id>` (then user runs `codex resume <id>`) |
| Grow a fork | `cissor edit <fork-id> inject --file notes.md` / `cissor edit <fork-id> transplant --from <other-session> --turns 3-9` |
| Custom summary flavor | `cissor summarize <session> --turns 2-8 --prompt "focus on pricing decisions"` |
| Activity trail | `cissor log [--stats|--path]` |
