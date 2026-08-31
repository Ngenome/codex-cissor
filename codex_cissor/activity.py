from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .config import state_dir


def activity_path() -> Path:
    return state_dir() / "activity.jsonl"


def log_event(kind: str, session=None, **fields) -> None:
    p = activity_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind}
    if session is not None:
        rec["session"] = str(session)
    for k, v in fields.items():
        if v is not None:
            rec[k] = v
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def read_events(limit: int = 50, session: str | None = None, channel: str | None = None, project: str | None = None) -> list[dict]:
    p = activity_path()
    if not p.exists():
        return []
    out: list[dict] = []
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if session and session not in (rec.get("session") or ""):
                continue
            if channel and channel != rec.get("channel") and channel not in str(rec.get("chain") or ""):
                continue
            if project and project not in (rec.get("project") or ""):
                continue
            out.append(rec)
    return out[-limit:]


def stats(events: list[dict]) -> dict:
    from collections import Counter

    by_kind = Counter(e.get("kind", "?") for e in events)
    saved = sum(
        (e.get("tokens_before") or 0) - (e.get("tokens_after") or 0)
        for e in events
        if e.get("kind") == "edit"
    )
    return {
        "events": len(events),
        "by_kind": dict(by_kind),
        "tokens_saved_total": saved,
        "sessions_touched": len({e.get("session") for e in events if e.get("session")}),
        "channels": sorted({e["channel"] for e in events if e.get("channel")}),
        "first_ts": events[0].get("ts") if events else None,
        "last_ts": events[-1].get("ts") if events else None,
    }
