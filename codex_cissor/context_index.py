"""Cached conversation index: per turn — title, summary, category, tags.

A model reads the whole conversation (single call when it fits the token
budget, turn-aligned chunks otherwise) and returns strict JSON that the web
UI renders as a colored, clickable turn map. The index is a sidecar cache in
the cissor state dir; session files are never touched.

Categories (colorable in the UI):
- user       real user messages (instructions, context)
- assistant  assistant messages + reasoning
- read       tool I/O that pulled external/environment info IN
- write      tool I/O of state-changing calls (LLM-originated; outputs are
             usually disposable — a summary represents them well)
- meta       synthetic context blocks (<environment_context>, token events...)
- mixed      turn holds several kinds (only from the model)
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import load_config, state_dir
from .rollout import Item, Rollout, load_rollout
from .sessions import resolve_session
from .summarize import SummarizeError, chat, estimate_tokens

CATEGORIES = ("user", "assistant", "read", "write", "meta", "mixed")

TAG_VOCAB = (
    "user-context",
    "user-decision",
    "key-result",
    "disposable-tool-output",
    "grounding-info",
    "environment-context",
    "error-output",
    "long-output",
    "planning",
)

_SCHEMA = {
    "type": "object",
    "properties": {
        "turns": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "turn": {"type": "integer"},
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["turn", "title", "summary", "category", "tags"],
            },
        }
    },
    "required": ["turns"],
}

_WRITE_RE = re.compile(
    r"apply_patch"
    r"|set-content|add-content|out-file|new-item|remove-item|copy-item|move-item|rename-item"
    r"|\brm\s+(-[a-z]+\s+)*['\"/]?\S"
    r"|\bgit\s+(commit|push|reset|rebase|merge|checkout\s+-b|branch\s+-[dD])\b"
    r"|\b(npm|pnpm|uv|pip)\s+(install|add|remove|uninstall|publish)\b"
    r"|\b(mkdir|touch|mv|cp)\s+\S"
    r"|\bdrop\s+table\b|insert\s+into|update\s+\w+\s+set\b",
    re.IGNORECASE,
)

CALL_NAME_WRITE_RE = re.compile(
    r"apply_patch|write|edit|create_file|str_replace|save|patch|delete|move|rename",
    re.IGNORECASE,
)


def _is_write_call(it: Item) -> bool:
    """Heuristic: did this tool call change state (vs read/inspect)?"""
    name = (it.name or "").lower()
    if CALL_NAME_WRITE_RE.search(name):
        return True
    return bool(_WRITE_RE.search(it.text or ""))


def _is_synthetic(it: Item) -> bool:
    if it.role == "user":
        text = (it.text or "").lstrip()
        if re.match(r"<[a-zA-Z_]+>", text):
            return True
    return False


def classify_item(it: Item, call_kinds: dict[str, str] | None = None) -> str:
    if it.is_call:
        return "write" if _is_write_call(it) else "read"
    if it.is_call_output:
        kind = (call_kinds or {}).get(it.call_id)
        if kind is None:
            kind = "write" if _is_write_call(it) else "read"
        return kind
    if it.type == "reasoning":
        return "assistant"
    if it.role == "assistant":
        return "assistant"
    if it.role == "user":
        return "meta" if _is_synthetic(it) else "user"
    return "meta"


def _pair_call_kinds(items: list[Item]) -> dict[str, str]:
    kinds: dict[str, str] = {}
    for it in items:
        if it.is_call:
            kinds[it.call_id] = "write" if _is_write_call(it) else "read"
    return kinds


def local_outline(items: list[Item]) -> dict:
    """Deterministic per-turn outline used before any model index exists."""
    kinds = _pair_call_kinds(items)
    turns: dict[int, dict] = {}
    for it in items:
        t = turns.setdefault(it.turn_no, {"turn": it.turn_no, "items": [], "tokens": 0, "categories": []})
        t["items"].append(it.item_no)
        t["tokens"] += it.tokens
        cat = classify_item(it, kinds)
        if cat not in t["categories"]:
            t["categories"].append(cat)
    order = {
        "user": 0,
        "assistant": 1,
        "read": 2,
        "write": 3,
        "meta": 4,
        "mixed": 5,
    }
    out = []
    for t in sorted(turns.values(), key=lambda t: t["turn"]):
        cats = sorted(t["categories"], key=lambda c: order.get(c, 9))
        t["category"] = cats[0] if len(cats) == 1 else "mixed"
        t["categories"] = cats
        out.append(t)
    return {"turns": out}


# ---------------------------------------------------------------------------
# Transcript rendering + generation


def _transcript(items: list[Item], char_cap: int) -> str:
    lines = []
    for it in items:
        text = (it.text or "").strip()
        if len(text) > char_cap:
            text = text[:char_cap] + f"\n[... {len(text) - char_cap} more chars]"
        kind = "message" if not (it.is_call or it.is_call_output) else ("tool call" if it.is_call else "tool output")
        label = it.role or it.type
        name = f" ({it.name})" if it.name else ""
        lines.append(f"[item {it.item_no} | turn {it.turn_no} | {label} | {kind}{name}]\n{text}")
    return "\n\n".join(lines)


def _system_prompt() -> str:
    return (
        "You build a compact index of a coding-agent (Codex) conversation so a human can see, "
        "at a glance, what each part holds and what is safe to evict.\n\n"
        "For EVERY turn present in the transcript, output one record:\n"
        '{"turn": <turn number>, "title": "<=8 words", "summary": "<=2 sentences, concrete", '
        '"category": "<one of user|assistant|read|write|meta|mixed>", "tags": ["..."]}\n\n'
        "Category rules:\n"
        "- user: the human's actual messages (instructions, answers, feedback).\n"
        "- assistant: the agent's messages/reasoning (plans, answers).\n"
        "- read: tool input/output that pulled information IN (file reads, search, listings, web).\n"
        "- write: tool input/output that CHANGED state (patches, file writes, installs, commits) — "
        "these outputs are usually DISPOSABLE because the content came from the model.\n"
        "- meta: synthetic context (<environment_context>, plugin lists, token events).\n"
        "- mixed: a turn genuinely holding several of the above.\n\n"
        f"Tag freely; prefer this vocabulary: {', '.join(TAG_VOCAB)}.\n"
        "Titles must be specific (name files/tools/topics). Summaries must state what happened "
        "and what the content was, not generic filler.\n\n"
        "Respond with STRICT JSON only — no prose, no code fences. Shape:\n"
        '{"turns": [ ... ]}\n'
        f"JSON schema: {json.dumps(_SCHEMA)}"
    )


def _user_prompt(transcript: str, focus: str, turn_lo: int, turn_hi: int) -> str:
    parts = [f"Transcript covers turns {turn_lo} to {turn_hi}. Index every turn in range."]
    if focus:
        parts.append(f"The user's current focus (bias tags/summaries toward it): {focus}")
    parts.append(transcript)
    return "\n\n".join(parts)


def _parse_turns(raw: str) -> list[dict]:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise SummarizeError(f"index output contained no JSON object: {text[:200]!r}")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        raise SummarizeError(f"index JSON parse failed: {e}: {text[:200]!r}") from None
    turns = data.get("turns")
    if not isinstance(turns, list):
        raise SummarizeError("index JSON missing 'turns' list")
    out = []
    for t in turns:
        try:
            cat = t.get("category", "mixed")
            out.append(
                {
                    "turn": int(t["turn"]),
                    "title": str(t.get("title", "")).strip(),
                    "summary": str(t.get("summary", "")).strip(),
                    "category": cat if cat in CATEGORIES else "mixed",
                    "tags": [str(x) for x in (t.get("tags") or [])][:6],
                }
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _chunk_by_turns(items: list[Item], budget_tokens: int, encoding_name: str) -> list[list[Item]]:
    chunks: list[list[Item]] = []
    current: list[Item] = []
    current_turn = None
    used = 0
    overhead = 40
    for it in items:
        if current_turn is not None and it.turn_no != current_turn and used > budget_tokens * 0.9:
            chunks.append(current)
            current, used = [], 0
        current.append(it)
        current_turn = it.turn_no
        used += it.tokens + overhead
    if current:
        chunks.append(current)
    return chunks or [items]


def _cache_path(session_id: str) -> Path:
    return state_dir() / "index" / f"{session_id}.json"


def load_cached(session_id: str) -> dict | None:
    p = _cache_path(session_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def index_state(ref: str) -> dict:
    """Cached index + deterministic outline for the UI (never calls a model)."""
    path = resolve_session(ref)
    doc = load_rollout(path)
    cfg = load_config()
    items = doc.build_items(cfg["encoding"], scope="full")
    cached = load_cached(doc.session_id)
    stale = True
    if cached:
        src = cached.get("source") or {}
        try:
            stale = src.get("mtime") != path.stat().st_mtime or src.get("size") != path.stat().st_size
        except OSError:
            stale = True
    return {"cached": cached is not None, "stale": stale, "index": cached, "outline": local_outline(items)}


def build_index(ref: str, focus: str = "") -> dict:
    """Generate (or regenerate) the conversation index with the configured model."""
    path = resolve_session(ref)
    doc = load_rollout(path)
    cfg = load_config()
    items = doc.build_items(cfg["encoding"], scope="full")
    if not items:
        raise SummarizeError("session has no items to index")

    model = cfg.get("index_model") or cfg["model"]
    api_base = cfg.get("index_api_base") or cfg.get("api_base")
    key_env = cfg.get("index_api_key_env") or cfg.get("api_key_env", "OPENROUTER_API_KEY")
    import os

    api_key = os.environ.get(key_env, "")
    if not api_key:
        # fall back to the repo .env (cissor ui is launched from the project root)
        env_file = Path.cwd() / ".env"
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line.startswith(f"{key_env}="):
                    api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    if not api_key:
        raise SummarizeError(f"no API key: set {key_env} for index generation")

    char_cap = int(cfg.get("index_item_char_cap") or 4000)
    budget = int(cfg.get("index_max_input_tokens") or 700_000)
    encoding = cfg["encoding"]

    turns_by_no: dict[int, dict] = {}
    chunks = _chunk_by_turns(items, budget, encoding)
    for chunk in chunks:
        transcript = _transcript(chunk, char_cap)
        # rough guard: transcript tokens + prompt overhead vs budget
        t_est = estimate_tokens_from_text(transcript, encoding)
        if t_est > budget:
            raise SummarizeError(
                f"transcript chunk is {t_est:,} tokens, over the {budget:,} budget — "
                "raise index_max_input_tokens or pick a smaller session"
            )
        lo = chunk[0].turn_no
        hi = chunk[-1].turn_no
        raw = chat(
            cfg,
            model,
            [
                {"role": "system", "content": _system_prompt()},
                {"role": "user", "content": _user_prompt(transcript, focus, lo, hi)},
            ],
            api_base=api_base,
            api_key=api_key,
        )
        for t in _parse_turns(raw):
            turns_by_no[t["turn"]] = t

    outline = local_outline(items)
    by_turn = {t["turn"]: t for t in outline["turns"]}
    turns = []
    for no in sorted(by_turn):
        meta = turns_by_no.get(no) or {
            "turn": no,
            "title": "",
            "summary": "",
            "category": by_turn[no]["category"],
            "tags": [],
        }
        meta.update(
            {
                "items": by_turn[no]["items"],
                "tokens": by_turn[no]["tokens"],
                "categories": by_turn[no]["categories"],
            }
        )
        turns.append(meta)

    st = path.stat()
    index = {
        "schema": 1,
        "session_id": doc.session_id,
        "model": model,
        "focus": focus,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "chunks": len(chunks),
        "source": {"path": str(path), "mtime": st.st_mtime, "size": st.st_size},
        "turns": turns,
    }
    cache = _cache_path(doc.session_id)
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(cache)
    return index


def estimate_tokens_from_text(text: str, encoding_name: str = "o200k_base") -> int:
    from .tokens import count_text

    try:
        return count_text(text, encoding_name)
    except Exception:
        return len(text) // 4
