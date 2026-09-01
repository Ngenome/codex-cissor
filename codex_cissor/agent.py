"""cissor agent: AI SDK for Python agent with the full cissor toolset.

The agent runs inside `cissor ui`'s HTTP server. `/api/chat` accepts an
AI SDK UI-message-stream request, runs the agent loop (model streaming +
tool execution) against OpenRouter, and streams the response back in the
AI SDK UI message stream protocol via `ai.ui.ai_sdk.to_sse`.
"""

from __future__ import annotations

import asyncio
import json
import os

import ai
from ai import Agent
from ai.models.core.model import Model
from ai.models.core.params import InferenceRequestParams
from ai.providers.openai.provider import OpenAICompatibleProvider
from ai.ui.ai_sdk import UIMessage, UI_MESSAGE_STREAM_HEADERS, to_messages, to_sse

from .config import load_config
from .summarize import _api_key
from .webui import (
    api_content,
    api_doc,
    api_edit,
    api_fork,
    api_publish,
    api_state,
    api_validate,
)

AGENT_SYSTEM = """You are the cissor agent: you edit Codex session context. The user talks to you inside the cissor web UI, and you have the full cissor toolset — the same operations as the CLI.

## How cissor works
- A "session" is a Codex rollout JSONL: user/assistant messages, reasoning, tool calls and outputs, with token counts per item. Items are numbered (`item_no`); turns group them.
- Canonical sessions are IMMUTABLE. Never attempt to edit one. To modify a session you must first `fork` it, then run ops against the fork id.
- Forks form channels and chains (fork of a fork). A fork becomes usable via `publish`, which copies it into the canonical sessions directory so `codex resume <fork_id>` picks it up.
- `publish` is blocked while validation reports errors; run `validate` first, fix issues, then publish.

## Discipline
- The user's current selection in the UI, when present, arrives in a system note ("CURRENT SELECTION"). Treat it as the default target — but read it with get_doc/get_content before operating.
- Be surgical: prefer targeted item selections over whole-turn or blanket operations. Warn the user before dropping large spans (>150k tokens or >60% of scope).
- After every edit, quote the op report and the new token count. When the work is done and the user asked for it, validate and publish, then report the publish path and the `codex resume <fork_id>` command.
- If a tool errors, read the error and adjust; do not repeat the same failing call more than twice.
- Be concise in replies; let tool results carry the detail. Cite item numbers when referring to context.
"""


# ---------------------------------------------------------------------------
# Tool executors (sync; wrapped into async tools below)
#


def _slim_session(s: dict) -> dict:
    return {
        "id": s["id"],
        "title": s.get("title") or s.get("name") or "",
        "name": s.get("name") or "",
        "preview": s.get("preview") or "",
        "size_kb": max(1, s["size_bytes"] // 1024),
        "timestamp": s.get("timestamp", ""),
        "cwd": s.get("cwd", ""),
    }


def _slim_fork(f: dict) -> dict:
    return {
        "id": f["id"],
        "name": f.get("name") or "",
        "channel": f.get("channel") or "",
        "source_id": f.get("source_id") or "",
        "status": f.get("status") or "draft",
        "chain": [c[:8] for c in (f.get("chain") or [])],
        "ops": [f"{o.get('op')}@{o.get('at', '')[:19]}" for o in (f.get("ops") or [])][-5:],
    }


def _t_list_sessions() -> dict:
    state = api_state()
    return {"sessions": [_slim_session(s) for s in state["sessions"]]}


def _t_list_forks() -> dict:
    state = api_state()
    return {"forks": [_slim_fork(f) for f in state["forks"]]}


def _t_get_doc(ref: str, scope: str = "auto") -> dict:
    d = api_doc(ref or "", scope)
    return {
        "session_id": d["session_id"],
        "file": d["file"],
        "cwd": d["cwd"],
        "scope": d["scope"],
        "compacted": d["compacted"],
        "total_tokens": d["total_tokens"],
        "window": d.get("window"),
        "fork": (
            {k: d["fork"][k] for k in ("id", "name", "channel", "status", "source_id", "chain", "ops")}
            if d.get("fork")
            else None
        ),
        "items": d["items"],
    }


def _t_get_content(ref: str, items: str, max_chars: int = 20000) -> dict:
    return api_content(ref or "", items or "", int(max_chars))


def _t_fork(ref: str, name: str | None = None, channel: str | None = None) -> dict:
    return api_fork({"ref": ref, "name": name, "channel": channel})


def _t_edit(fork: str, op: str, selection: dict | None = None, params: dict | None = None, scope: str = "auto") -> dict:
    return api_edit(
        {
            "fork": fork,
            "op": op,
            "scope": scope,
            "selection": selection or {},
            "params": params or {},
        }
    )


def _t_validate(ref: str) -> dict:
    return api_validate(ref or "")


def _t_publish(fork: str, republish: bool = False) -> dict:
    return api_publish({"fork": fork, "republish": republish})


def _t_list_styles() -> dict:
    return {"styles": api_state()["styles"]}


# ---------------------------------------------------------------------------
# Tools (async wrappers; sync executors run in a worker thread)
#


async def _run(fn, *args):
    """Run a sync op in a worker thread; refusals become model-readable errors."""
    try:
        return await asyncio.to_thread(fn, *args)
    except SystemExit as e:
        raise RuntimeError(e.code if isinstance(e.code, str) else "operation refused") from None


@ai.tool
async def list_sessions() -> dict:
    """List Codex sessions with ids, names, and first-message previews."""
    return await _run(_t_list_sessions)


@ai.tool
async def list_forks() -> dict:
    """List cissor forks (drafts) with names, channels, lineage, and recent ops."""
    return await _run(_t_list_forks)


@ai.tool
async def get_doc(ref: str, scope: str = "auto") -> dict:
    """Item table for a session or fork: item numbers, turns, types, roles, token counts, previews. Read this before proposing edit ops. scope: auto (post-compaction context) or full."""
    return await _run(_t_get_doc, ref, scope)


@ai.tool
async def get_content(ref: str, items: str, max_chars: int = 20000) -> dict:
    """Full text of specific items of a session/fork. items is a spec like '3' or '3-5,9'. max_chars caps each item's text."""
    return await _run(_t_get_content, ref, items, max_chars)


@ai.tool
async def fork(ref: str, name: str | None = None, channel: str | None = None) -> dict:
    """Create an editable draft fork of a session (canonical sessions are never edited in place). Returns the new fork id. For paginated threads (history_base in meta), pass flatten=true to merge the whole chain into one single-page draft; flatten + from_compaction='last' keeps only the most recent compaction summary and everything after it (a lean resume point)."""
    return await _run(_t_fork, ref, name, channel)


@ai.tool
async def edit(
    fork: str,
    op: str,
    selection: dict | None = None,
    params: dict | None = None,
    scope: str = "auto",
) -> dict:
    """Run an edit op on a fork draft. op: drop | replace | trim-inputs | trim-outputs | inject | uncompact | evict | heal. selection: {"items": "3-5,9"} or {"turns": "2-4"} or {"all": true}. params per op: replace {summary_text?, style?}; trim-inputs/trim-outputs {keep_chars?, min_tokens?}; inject {text, role?, label?}; uncompact {which?: last|all}; evict {out?, with_summary?, style?, force?}; heal {compact?: <1-based compaction point, default last>, count?: <trailing items to remove, default 10>, force?} — trims the last N items right before a compaction boundary (pair-complete). Canonical sessions are refused."""
    return await _run(_t_edit, fork, op, selection, params, scope)


@ai.tool
async def validate(ref: str) -> dict:
    """Validate a session/fork; returns issues with severities. Publish requires no errors."""
    return await _run(_t_validate, ref)


@ai.tool
async def publish(fork: str, republish: bool = False) -> dict:
    """Publish a validated fork: copies it into the canonical sessions dir so codex resume <fork_id> uses it. Blocked while validation has errors."""
    return await _run(_t_publish, fork, republish)


@ai.tool
async def list_styles() -> dict:
    """List available summary styles for replace/evict ops."""
    return await _run(_t_list_styles)


TOOLS = [
    list_sessions,
    list_forks,
    get_doc,
    get_content,
    fork,
    edit,
    validate,
    publish,
    list_styles,
]


# ---------------------------------------------------------------------------
# Model + agent construction
#


def api_key(cfg: dict) -> str:
    return _api_key(cfg)


def build_model(cfg: dict) -> Model:
    """Model routed through an OpenAI-compatible provider (OpenRouter by default)."""
    provider = OpenAICompatibleProvider(
        name="openrouter",
        default_base_url=cfg.get("api_base", "https://openrouter.ai/api/v1").rstrip("/"),
        api_key_env=cfg.get("api_key_env", "OPENROUTER_API_KEY"),
        headers={
            "HTTP-Referer": "https://github.com/Ngenome/codex-cissor",
            "X-Title": "codex-cissor",
        },
    )
    return Model(id=cfg["model"], provider=provider)


def build_agent() -> Agent:
    return Agent(tools=TOOLS)


# ---------------------------------------------------------------------------
# System prompt with live selection context
#


def system_prompt(body: dict) -> str:
    parts = [AGENT_SYSTEM]
    cfg = load_config()
    parts.append(f"Model config: model={cfg.get('model')}, encoding={cfg.get('encoding')}.")
    ref = body.get("ref") or ""
    if ref:
        note = [f"CURRENT SELECTION: the user has session/fork {ref!r} open in the editor."]
        try:
            d = api_doc(ref, "auto")
            fork = d.get("fork")
            note.append(
                f"It is session {d['session_id'][:8]} ({d['file']}), {d['total_tokens']:,} tokens in scope={d['scope']}, "
                f"fork={'yes (' + fork['name'] + ', ' + fork['status'] + ')' if fork else 'no (canonical, read-only)'}"
                + (f"; user-facing title: {d['title']!r}" if d.get("title") else "")
            )
            table = json.dumps(d["items"][:60], ensure_ascii=False)
            note.append("Item table: " + table)
            if len(d["items"]) > 60:
                note.append(f"(+{len(d['items']) - 60} more items; call get_doc for the rest)")
        except Exception as e:
            note.append(f"(could not load doc: {type(e).__name__}: {e})")
        parts.append("\n".join(note))
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# The chat pipeline: UI messages -> agent events -> SSE strings
#


def _check_api_key(cfg: dict) -> None:
    env = cfg.get("api_key_env", "OPENROUTER_API_KEY")
    if not os.environ.get(env, ""):
        # Fall back to a .env file in the working directory (cissor ui is
        # usually launched from the project root alongside .env).
        env_file = os.path.join(os.getcwd(), ".env")
        if os.path.exists(env_file):
            for line in open(env_file, "r", encoding="utf-8-sig"):
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    if not os.environ.get(env, ""):
        raise RuntimeError(
            f"no API key: set the {env} environment variable (or point api_key_env in cissor config at another env var)"
        )


async def chat_stream(body: dict):
    """Async generator of SSE strings for one /api/chat request."""
    cfg = load_config()
    _check_api_key(cfg)

    ui_msgs = [UIMessage.model_validate(m) for m in (body.get("messages") or [])]
    msgs, _approvals = to_messages(ui_msgs)
    msgs.insert(0, ai.system_message(system_prompt(body)))

    model = build_model(cfg)
    agent = build_agent()
    params = InferenceRequestParams().with_temperature(0.2)
    async with agent.run(model, msgs, params=params) as stream:
        async for sse in to_sse(stream):
            yield sse


def run_chat_stream(body: dict, write) -> None:
    """Bridge the async agent stream into a sync HTTP handler.

    `write(sse_string)` is called per SSE frame; socket errors propagate
    (which cancels the agent run).
    """

    async def _drive() -> None:
        async for sse in chat_stream(body):
            await asyncio.to_thread(write, sse)

    asyncio.run(_drive())
