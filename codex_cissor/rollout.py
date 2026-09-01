from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

CALL_TYPES = {"function_call", "custom_tool_call", "local_shell_call"}
CALL_OUTPUT_TYPES = {"function_call_output", "custom_tool_call_output", "local_shell_call_output"}
SYNTHETIC_USER_PREFIXES = (
    "<environment_context>",
    "<user_instructions>",
    "<turn_context>",
    "<permissions",
    "<app-context",
    "<collaboration_mode",
    "<apps_instructions",
    "<plugins_instructions",
    "<skills_instructions",
    "<memories",
    "<recommended_plugins",
    "<skill_roots",
    "<cwd",
)


class RolloutError(Exception):
    pass


@dataclass
class Record:
    idx: int
    raw: dict

    @property
    def type(self) -> str:
        return self.raw.get("type", "")

    @property
    def payload(self) -> dict:
        return self.raw.get("payload") or {}


@dataclass
class Item:
    """One model-visible conversation item in the effective context."""

    item_no: int
    turn_no: int
    payload: dict
    record_idx: int | None = None
    compact_idx: int | None = None
    repl_idx: int | None = None
    text: str = ""
    tokens: int = 0

    @property
    def type(self) -> str:
        return self.payload.get("type", "")

    @property
    def role(self) -> str:
        return self.payload.get("role", "")

    @property
    def name(self) -> str:
        return self.payload.get("name", "")

    @property
    def call_id(self) -> str:
        return self.payload.get("call_id", "")

    @property
    def scope(self) -> str:
        return "compact" if self.compact_idx is not None else "record"

    @property
    def is_call(self) -> bool:
        return self.type in CALL_TYPES

    @property
    def is_call_output(self) -> bool:
        return self.type in CALL_OUTPUT_TYPES

    def preview(self, width: int = 60) -> str:
        t = " ".join(self.text.split())
        return t[:width] + ("…" if len(t) > width else "")


@dataclass
class ValidationIssue:
    severity: str
    message: str


@dataclass
class Rollout:
    path: Path
    records: list[Record] = field(default_factory=list)
    meta: dict | None = None
    load_warnings: list[str] = field(default_factory=list)

    @property
    def session_id(self) -> str:
        if self.meta:
            return self.meta.get("id") or self.meta.get("session_id") or ""
        return self.path.stem.rsplit("-", 1)[-1]

    @property
    def compacted_records(self) -> list[Record]:
        return [r for r in self.records if r.type == "compacted"]

    def build_items(self, encoding_name: str = "o200k_base", scope: str = "auto") -> list[Item]:
        from .tokens import count_text

        if scope not in ("auto", "post-compact", "full"):
            raise ValueError(f"unknown scope {scope!r}")
        compacted = self.compacted_records
        use_compact = bool(compacted) and scope in ("auto", "post-compact")
        items: list[Item] = []
        item_no = 0
        turn_no = 1
        turn_started = False

        def add(payload: dict, record_idx=None, compact_idx=None, repl_idx=None):
            nonlocal item_no, turn_no, turn_started
            text = item_text(payload)
            if payload.get("type") == "message" and payload.get("role") == "user":
                synthetic = text.lstrip().startswith(SYNTHETIC_USER_PREFIXES)
                if not synthetic:
                    if turn_started:
                        turn_no += 1
                    turn_started = True
            item_no += 1
            items.append(
                Item(
                    item_no=item_no,
                    turn_no=turn_no,
                    payload=payload,
                    record_idx=record_idx,
                    compact_idx=compact_idx,
                    repl_idx=repl_idx,
                    text=text,
                    tokens=count_text(text, encoding_name) + 4,
                )
            )

        if use_compact:
            last = compacted[-1]
            repl = last.payload.get("replacement_history") or []
            if last.payload.get("message"):
                add({"type": "message", "role": "user", "content": [{"type": "input_text", "text": last.payload["message"]}]}, compact_idx=last.idx, repl_idx=-1)
            for i, p in enumerate(repl):
                add(p, compact_idx=last.idx, repl_idx=i)
            start = last.idx + 1
        else:
            start = 0

        for r in self.records[start:]:
            if r.type == "response_item":
                add(r.payload, record_idx=r.idx)
        return items

    def compaction_points(self, encoding_name: str = "o200k_base") -> list[dict]:
        from .tokens import count_text

        out = []
        boundaries = [r.idx for r in self.compacted_records]
        for n, r in enumerate(self.compacted_records):
            prev = boundaries[n - 1] + 1 if n > 0 else 0
            hidden = [
                rec for rec in self.records[prev:r.idx]
                if rec.type == "response_item"
            ]
            out.append(
                {
                    "n": n + 1,
                    "line": r.idx + 1,
                    "timestamp": r.raw.get("timestamp", ""),
                    "message": (r.payload.get("message") or "")[:200],
                    "replacement_items": len(r.payload.get("replacement_history") or []),
                    "hidden_items": len(hidden),
                    "hidden_tokens": sum(count_text(item_text(rec.payload), encoding_name) + 4 for rec in hidden),
                }
            )
        return out

    def items_by_call_id(self, items: list[Item]) -> dict[str, list[Item]]:
        out: dict[str, list[Item]] = {}
        for it in items:
            if it.call_id:
                out.setdefault(it.call_id, []).append(it)
        return out

    def real_usage(self) -> dict | None:
        last = None
        for r in self.records:
            if r.type == "event_msg" and r.payload.get("type") == "token_count":
                info = r.payload.get("info") or {}
                if info.get("total_token_usage"):
                    last = info
        return last

    def to_jsonl(self) -> str:
        return "".join(json.dumps(r.raw, ensure_ascii=False) + "\n" for r in self.records)


def item_text(payload: dict) -> str:
    t = payload.get("type", "")
    if t == "message":
        parts = []
        for c in payload.get("content") or []:
            if isinstance(c, dict) and isinstance(c.get("text"), str):
                parts.append(c["text"])
        return "\n".join(parts)
    if t == "reasoning":
        return "\n".join(s.get("text", "") for s in payload.get("summary") or [] if isinstance(s, dict))
    if t in CALL_TYPES:
        arg = payload.get("arguments")
        if not isinstance(arg, str):
            arg = payload.get("input", "")
        if not isinstance(arg, str):
            arg = json.dumps(arg, ensure_ascii=False)
        return f"{payload.get('name', '')} {arg}"
    if t in CALL_OUTPUT_TYPES:
        out = payload.get("output")
        if not isinstance(out, str):
            out = json.dumps(out, ensure_ascii=False)
        return out
    return json.dumps(payload, ensure_ascii=False)


def load_rollout(path: Path | str) -> Rollout:
    path = Path(path)
    doc = Rollout(path=path)
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f):
            line = line.strip()
            if not line:
                doc.load_warnings.append(f"line {i + 1}: blank line")
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as e:
                raise RolloutError(f"{path}: line {i + 1} is not valid JSON: {e}")
            if not isinstance(raw, dict) or "type" not in raw:
                doc.load_warnings.append(f"line {i + 1}: record missing 'type', kept as-is")
                doc.records.append(Record(idx=len(doc.records), raw=raw if isinstance(raw, dict) else {"type": "unknown", "payload": raw}))
                continue
            doc.records.append(Record(idx=len(doc.records), raw=raw))
            if raw["type"] == "session_meta" and doc.meta is None:
                doc.meta = raw.get("payload") or {}
    if not doc.records:
        raise RolloutError(f"{path}: empty rollout file")
    if doc.meta is None:
        doc.load_warnings.append("no session_meta record found")
    return doc


def atomic_write(path: Path, content: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(tmp, path)


def new_session_meta(source_meta: dict | None, new_id: str, timestamp: str) -> dict:
    payload = dict(source_meta or {})
    payload["session_id"] = new_id
    payload["id"] = new_id
    payload["timestamp"] = timestamp
    return {"timestamp": timestamp, "type": "session_meta", "payload": payload}


def stamped_record(doc: "Rollout", raw: dict) -> Record:
    """Create a new Record matching the source file's record dialect.

    Newer Codex builds write a monotonic ``ordinal`` on every rollout record
    and refuse to resume sessions whose records lack it ("final paginated
    rollout record is missing an ordinal"). When the file uses ordinals,
    new records get max(existing)+1 — gaps from dropped/edited records are
    fine, uniqueness is what matters.
    """
    ordinals = [
        r.raw.get("ordinal") for r in doc.records if isinstance(r.raw.get("ordinal"), int)
    ]
    if ordinals:
        raw["ordinal"] = max(ordinals) + 1
    return Record(idx=0, raw=raw)
