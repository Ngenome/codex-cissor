from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
import re

from .rollout import Rollout, Item
from .summarize import _transcript, summarize_items
from .styles import get_style_prompt


def _fmt_ts(ts: str) -> str:
    return (ts or "").replace("T", " ")[:19]


def render_transcript(
    doc: Rollout,
    items: list[Item],
    include_outputs: bool = True,
    include_reasoning: bool = False,
    max_item_chars: int = 0,
    include_developer: bool = False,
    include_synthetic: bool = False,
) -> str:
    from .rollout import SYNTHETIC_USER_PREFIXES

    def keep(it: Item) -> bool:
        if it.type == "message":
            if it.role == "developer" and not include_developer:
                return False
            if it.role == "user" and it.text.lstrip().startswith(SYNTHETIC_USER_PREFIXES) and not include_synthetic:
                return False
        elif it.type == "reasoning":
            return include_reasoning
        elif it.type.endswith("_call_output"):
            return include_outputs
        return True

    kept = [it for it in items if keep(it)]
    excluded = len(items) - len(kept)
    scope_note = "effective (post-compaction)" if doc.compacted_records else "entire file"
    lines = [
        "# Codex session export",
        "",
        f"- session id: `{doc.session_id}`",
        f"- file: `{doc.path}`",
        f"- cwd: `{(doc.meta or {}).get('cwd', '')}`",
        f"- originator: {(doc.meta or {}).get('originator', '')}  cli: {(doc.meta or {}).get('cli_version', '')}",
        f"- model: {(doc.meta or {}).get('model_provider', '')}",
        f"- scope: {scope_note} ({len(kept)} of {len(items)} items shown, ~{sum(it.tokens for it in kept):,} tokens est)",
        f"- exported: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
    ]
    if excluded:
        lines.append(
            f"- excluded: {excluded} item(s) — developer/system context and synthetic user context are omitted "
            "by default (pass --include-developer / --include-synthetic to include)"
        )
    lines.append("")

    def label(it: Item) -> str:
        if it.type == "message":
            role = {"user": "User", "assistant": "Assistant", "developer": "Developer"}.get(it.role, it.role or "Message")
            return f"**{role}** (item {it.item_no}):"
        if it.type == "reasoning":
            return f"**Reasoning** (item {it.item_no}):"
        if it.type.endswith("_call"):
            return f"**Tool call: {it.name}** (item {it.item_no}):"
        if it.type.endswith("_call_output"):
            return f"**Tool output** (item {it.item_no}):"
        return f"**{it.type}** (item {it.item_no}):"

    cur_turn = None
    for it in kept:
        if it.turn_no != cur_turn:
            cur_turn = it.turn_no
            lines.append(f"\n## Turn {it.turn_no}\n")
        t = it.type
        if t in ("message", "reasoning"):
            lines.append(label(it))
            lines.append("")
            lines.append(_clip(it.text, max_item_chars))
        elif t.endswith("_call"):
            lines.append(label(it))
            lines.append("")
            lines.append("```")
            lines.append(_clip(it.text, max_item_chars))
            lines.append("```")
        elif t.endswith("_call_output"):
            lines.append(label(it))
            lines.append("")
            lines.append("```")
            lines.append(_clip(it.text, max_item_chars))
            lines.append("```")
        else:
            lines.append(label(it))
            lines.append("")
            lines.append(_clip(it.text, max_item_chars))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _clip(text: str, max_chars: int) -> str:
    if max_chars and len(text) > max_chars:
        return text[:max_chars] + f"\n[... {len(text) - max_chars} more chars]"
    return text


def render_chronicle(cfg: dict, model: str, doc: Rollout, items: list[Item]) -> str:
    body = summarize_items(cfg, model, "export-chronicle", items)
    first = items[0].preview(80) if items else "(empty)"
    last = items[-1].preview(80) if items else "(empty)"
    header = [
        "# Conversation chronicle: " + _title_from(body),
        "",
        f"Created: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M %Z')}",
        f"Source scope: codex session `{doc.session_id}` ({doc.path.name})",
        f"Coverage: item {items[0].item_no} \"{first}\" through item {items[-1].item_no} \"{last}\"",
        "Predecessor: none",
        "Participants: the user, the assistant",
        "",
    ]
    return "\n".join(header) + body


def _title_from(body: str) -> str:
    m = re.search(r"#\s*Conversation chronicle:\s*(.+)", body)
    if m:
        return m.group(1).strip()
    return "codex session"


def render_index_only(cfg: dict, model: str, doc: Rollout, items: list[Item]) -> str:
    return summarize_items(cfg, model, "index", items)


CHRONICLE_INDEX_HEADER = """# Conversation chronicle index

The entries below are in authoritative chronological order. Read this complete
index before writing or continuing a chronicle.
"""


def write_chronicle_segment(chronicle_dir: Path, content_md: str, session_id: str) -> tuple[Path, Path]:
    chronicle_dir = Path(chronicle_dir)
    chronicle_dir.mkdir(parents=True, exist_ok=True)
    index_path = chronicle_dir / "INDEX.md"

    next_seq = 1
    if index_path.exists():
        for m in re.finditer(r"^## (\d{4}) —", index_path.read_text(encoding="utf-8"), re.M):
            next_seq = max(next_seq, int(m.group(1)) + 1)

    now = datetime.now(timezone.utc)
    title = _title_from(content_md)
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", title.lower()).strip("-")[:40] or "chronicle"
    stem = f"{next_seq:04d}-{now.strftime('%Y-%m-%d-%H%M')}-{slug}"
    segment_path = chronicle_dir / f"{stem}.md"
    segment_path.write_text(content_md, encoding="utf-8")

    ev_idx = content_md.find("### Event index")
    state_idx = content_md.find("## State at the end")
    if ev_idx >= 0:
        end = state_idx if state_idx > ev_idx else len(content_md)
        event_index = content_md[ev_idx + len("### Event index"):end].strip()
    else:
        event_index = "(no event index generated — see segment)"

    block = [
        "",
        f"## {next_seq:04d} — {title}",
        "",
        f"File: `{segment_path.name}`",
        f"Source: codex session `{session_id}`",
        "",
        "### Event index",
        "",
        event_index,
        "",
    ]
    if index_path.exists():
        with open(index_path, "a", encoding="utf-8") as f:
            f.write("\n".join(block))
    else:
        index_path.write_text(CHRONICLE_INDEX_HEADER + "\n".join(block), encoding="utf-8")
    return segment_path, index_path
