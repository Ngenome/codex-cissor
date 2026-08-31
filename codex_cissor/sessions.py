from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import load_manifest, state_dir
from .rollout import Rollout, load_rollout

FORK_DEDUPE_SECONDS = 30 * 60


def fork_info_for(path: Path) -> dict:
    manifest = load_manifest()
    for fid, entry in manifest.get("forks", {}).items():
        if entry.get("fork_path") == str(path):
            return {"fork_id": fid, "channel": entry.get("channel"), "name": entry.get("name")}
    return {}


def codex_home() -> Path:
    return Path(__import__("os").environ.get("CODEX_HOME", Path.home() / ".codex"))


def sessions_root() -> Path:
    return codex_home() / "sessions"


def iter_rollouts() -> list[Path]:
    root = sessions_root()
    if not root.exists():
        return []
    files = [p for p in root.rglob("rollout-*.jsonl") if p.is_file()]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def _first_user_preview(path: Path, max_lines: int = 400) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i >= max_lines:
                    break
                try:
                    raw = json.loads(line)
                except Exception:
                    continue
                if raw.get("type") != "response_item":
                    continue
                p = raw.get("payload") or {}
                if p.get("type") == "message" and p.get("role") == "user":
                    texts = [
                        c.get("text", "")
                        for c in p.get("content") or []
                        if isinstance(c, dict) and isinstance(c.get("text"), str)
                    ]
                    text = "\n".join(texts).strip()
                    if text and not text.startswith(("<environment_context>", "<user_instructions>")):
                        return " ".join(text.split())[:100]
    except OSError:
        pass
    return ""


def session_summaries(limit: int | None = None) -> list[dict]:
    manifest = load_manifest()
    names = {fid: e.get("name", "") for fid, e in manifest.get("forks", {}).items()}
    out = []
    for p in iter_rollouts():
        if limit and len(out) >= limit:
            break
        stem = p.stem
        m = re.match(r"rollout-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-(.+)$", stem)
        ts = m.group(1).replace("-", ":", 2) if m else ""
        sid = m.group(2) if m else stem
        meta = {}
        try:
            with open(p, "r", encoding="utf-8") as f:
                first = f.readline()
            meta = (json.loads(first).get("payload") or {})
        except Exception:
            pass
        out.append(
            {
                "id": meta.get("id") or sid,
                "path": str(p),
                "timestamp": meta.get("timestamp") or ts,
                "cwd": meta.get("cwd", ""),
                "originator": meta.get("originator", ""),
                "cli_version": meta.get("cli_version", ""),
                "size_bytes": p.stat().st_size,
                "mtime": p.stat().st_mtime,
                "name": names.get(meta.get("id") or sid, ""),
                "preview": _first_user_preview(p),
            }
        )
    return out


def resolve_session(ref: str) -> Path:
    if ref in ("latest", "current", "."):
        files = iter_rollouts()
        if not files:
            raise SystemExit("no codex sessions found")
        return files[0]

    cand = Path(ref)
    if cand.suffix == ".jsonl" and cand.exists():
        return cand

    manifest = load_manifest()
    for fid, entry in manifest.get("forks", {}).items():
        if fid == ref or fid.startswith(ref) or entry.get("name") == ref:
            fp = Path(entry.get("fork_path", ""))
            if fp.exists():
                return fp

    files = iter_rollouts()
    for p in files:
        if p.stem.endswith(ref) or ref in p.stem:
            return p

    for p in files:
        doc = load_rollout(p)
        sid = doc.session_id
        if sid == ref or sid.startswith(ref):
            return p
    raise SystemExit(f"session not found: {ref!r} (tried manifest, filename ids, meta ids)")


def slugify(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return s[:max_len].rstrip("-") or "session"


def forks_dir() -> Path:
    return codex_home() / "cxcm" / "forks"


def fork_session(src: Path, name: str | None = None, suffix: str | None = None, channel: str | None = None, allow_duplicate: bool = False) -> dict:
    doc = load_rollout(src)
    source_id = doc.session_id
    manifest = load_manifest()
    forks = manifest.setdefault("forks", {})
    parent = forks.get(source_id)

    if channel is None:
        channel = (parent or {}).get("channel") or source_id
    if parent is not None:
        chain = list(parent.get("chain") or []) + [source_id]
        parent_fork = source_id
    else:
        chain = [source_id]
        parent_fork = None

    recent = []
    for fid, entry in forks.items():
        if entry.get("channel") == channel:
            fp = Path(entry.get("fork_path", ""))
            if fp.exists() and time.time() - fp.stat().st_mtime < FORK_DEDUPE_SECONDS:
                recent.append((fid, entry))
    warning = None
    if recent and not allow_duplicate:
        listing = "; ".join(f"{fid[:8]} ({entry.get('name', '')})" for fid, entry in recent[:3])
        warning = (
            f"a recent fork already exists for channel {channel!r}: {listing} — "
            f"consider editing that one instead of creating another"
        )

    new_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    ts_iso = now.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    if name:
        display = name
    elif suffix:
        base = derive_base_name(src) or slugify(_first_user_preview(src)) or source_id[:8]
        display = f"{base}-{slugify(suffix)}"
    else:
        base = derive_base_name(src) or slugify(_first_user_preview(src)) or source_id[:8]
        display = f"{base}-fork"

    from .rollout import new_session_meta

    doc.records[0] = type(doc.records[0])(idx=0, raw=new_session_meta(doc.meta, new_id, ts_iso))
    for i, r in enumerate(doc.records):
        r.idx = i

    dest_dir = forks_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{new_id}.jsonl"
    dest.write_text(doc.to_jsonl(), encoding="utf-8", newline="\n")

    entry = {
        "name": display,
        "source_id": source_id,
        "source_path": str(src),
        "fork_path": str(dest),
        "forked_at": ts_iso,
        "ops": [],
        "channel": channel,
        "parent_fork": parent_fork,
        "chain": chain,
        "status": "draft",
    }
    forks[new_id] = entry
    from .config import save_manifest

    save_manifest(manifest)
    from .activity import log_event

    log_event("fork", session=source_id, fork_id=new_id, name=display, path=str(dest), channel=channel, chain=chain, project=(doc.meta or {}).get("cwd"))
    result = {"id": new_id, "name": display, "path": str(dest), "source_id": source_id, "channel": channel, "chain": chain, "status": "draft"}
    if warning:
        result["warning"] = warning
    return result


def derive_base_name(src: Path) -> str:
    manifest = load_manifest()
    for fid, entry in manifest.get("forks", {}).items():
        if entry.get("fork_path") == str(src):
            return entry.get("name", "")
    return ""


def publish_fork(fork_ref_path: Path, republish: bool = False) -> dict:
    manifest = load_manifest()
    forks = manifest.get("forks", {})
    entry = None
    fid = None
    for key, e in forks.items():
        if e.get("fork_path") == str(fork_ref_path):
            entry = e
            fid = key
            break
    if entry is None:
        raise SystemExit("not a registered cissor fork")
    if entry.get("status") == "published" and entry.get("published_path") and Path(entry["published_path"]).exists() and not republish:
        raise SystemExit(
            f"fork {fid[:8]} was already published: {entry['published_path']}. "
            f"Resume it with: codex resume {fid}"
        )

    from .validate import validate

    doc = load_rollout(fork_ref_path)
    issues = validate(doc)
    errors = [i for i in issues if i.severity == "error"]
    if errors:
        raise SystemExit(
            "publish blocked — the fork has structural problems (fix with edit or discard):\n  "
            + "\n  ".join(e.message for e in errors)
        )

    now = datetime.now(timezone.utc)
    dest_dir = sessions_root() / f"{now.year}" / f"{now.month:02d}" / f"{now.day:02d}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"rollout-{now.strftime('%Y-%m-%dT%H-%M-%S')}-{doc.session_id}.jsonl"
    dest.write_text(doc.to_jsonl(), encoding="utf-8", newline="\n")

    entry["status"] = "published"
    entry["published_path"] = str(dest)
    entry["published_at"] = now.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    from .config import save_manifest

    save_manifest(manifest)
    from .activity import log_event

    log_event("publish", session=doc.session_id, fork_id=fid, name=entry.get("name"), path=str(dest), project=(doc.meta or {}).get("cwd"))
    return {"id": doc.session_id, "path": str(dest), "fork_id": fid, "warnings": [i.message for i in issues if i.severity != "error"]}


def log_op(session_ref: Path | str, op: str, details: dict) -> None:
    manifest = load_manifest()
    ref_path = str(Path(session_ref)) if isinstance(session_ref, Path) else None
    for fid, entry in manifest.get("forks", {}).items():
        matched = fid == session_ref or entry.get("name") == session_ref
        if not matched and ref_path is not None:
            matched = Path(entry.get("fork_path", "")) == Path(ref_path)
        if matched:
            entry.setdefault("ops", []).append({"op": op, "at": datetime.now(timezone.utc).isoformat(), **details})
            from .config import save_manifest

            save_manifest(manifest)
            return
