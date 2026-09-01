"""Chain-awareness for paginated Codex threads (history_mode: paginated).

A long thread's rollout can span multiple files ("pages"). Page i's
session_meta carries ``history_base = {thread_id, end_ordinal_exclusive,
end_byte_offset}`` — the predecessor history the page continues from.
Ordinals continue across pages (small gaps occur), so the chain can be
reconstructed by walking base pointers and matching pages by ordinal range:

    page_newest.base = (thread B, cutoff C)
    predecessor page = the page whose ordinal range reaches up to C

The filename suffix id is NOT the base thread id — only session_meta is
authoritative. Some base threads resolve to no file on disk (missing roots);
that is tolerated and reported, Codex's own resume has the same property.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .rollout import Record, Rollout, load_rollout, new_session_meta
from .sessions import iter_rollouts


@dataclass
class ChainPage:
    path: Path
    doc: Rollout
    base_thread: str | None
    base_cutoff: int
    min_ordinal: int | None
    max_ordinal: int | None

    @property
    def label(self) -> str:
        return self.path.name


@dataclass
class Chain:
    pages: list[ChainPage] = field(default_factory=list)  # oldest -> newest
    notes: list[str] = field(default_factory=list)

    @property
    def newest(self) -> ChainPage:
        return self.pages[-1]

    def compaction_points(self) -> list[dict]:
        out = []
        for page in self.pages:
            for cp in page.doc.compaction_points():
                cp["page"] = page.path.name
                out.append(cp)
        return out

    def merged_records(self) -> tuple[list[Record], list[str]]:
        """Records of the whole chain, oldest -> newest, deduped by ordinal.

        Predecessor records beyond the successor's base cutoff are excluded
        (that is the cutoff's meaning); overlap within range keeps the OLDEST
        copy. Records without ordinals (legacy pages) are appended positionally.
        """
        notes: list[str] = []
        seen: set[int] = set()
        merged: list[Record] = []
        for i, page in enumerate(self.pages):
            next_cutoff = self.pages[i + 1].base_cutoff if i + 1 < len(self.pages) else None
            took = skipped = 0
            for r in page.doc.records:
                o = r.raw.get("ordinal")
                if not isinstance(o, int):
                    merged.append(r)  # legacy record: keep positionally
                    continue
                if o in seen:
                    skipped += 1
                    continue
                if next_cutoff is not None and o >= next_cutoff and i + 1 < len(self.pages):
                    # beyond what the successor actually continued from
                    skipped += 1
                    continue
                seen.add(o)
                merged.append(r)
                took += 1
            if skipped:
                notes.append(f"{page.path.name}: skipped {skipped} duplicate/beyond-cutoff record(s)")
        # order by ordinal where possible (legacy records keep relative order)
        def sort_key(r: Record):
            o = r.raw.get("ordinal")
            return (0, o, 0) if isinstance(o, int) else (1, 0, r.idx)

        merged.sort(key=sort_key)
        gaps = []
        ordinals = [r.raw.get("ordinal") for r in merged if isinstance(r.raw.get("ordinal"), int)]
        for a, b in zip(ordinals, ordinals[1:]):
            if b - a > 1:
                gaps.append(f"{a}->{b}")
        if gaps:
            notes.append(f"ordinal gaps in chain (records not present on disk): {', '.join(gaps[:8])}")
        return merged, notes


def _page_meta(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json_first_payload(f.readline())
    except OSError:
        return {}


def json_first_payload(line: str) -> dict:
    import json

    try:
        return json.loads(line).get("payload") or {}
    except Exception:
        return {}


def _page_facts(path: Path) -> ChainPage | None:
    try:
        doc = load_rollout(path)
    except Exception:
        return None
    meta = doc.meta or {}
    hb = meta.get("history_base") or {}
    ordinals = [
        r.raw.get("ordinal") for r in doc.records if isinstance(r.raw.get("ordinal"), int)
    ]
    return ChainPage(
        path=path,
        doc=doc,
        base_thread=hb.get("thread_id"),
        base_cutoff=int(hb.get("end_ordinal_exclusive") or 0),
        min_ordinal=min(ordinals) if ordinals else None,
        max_ordinal=max(ordinals) if ordinals else None,
    )


def _all_pages() -> list[ChainPage]:
    """Every rollout on disk except cissor's own fork/published copies."""
    from .config import load_manifest

    excluded = set()
    try:
        for e in load_manifest().get("forks", {}).values():
            for key in ("fork_path", "published_path"):
                if e.get(key):
                    excluded.add(Path(e[key]).resolve())
    except Exception:
        pass
    pages = []
    for p in iter_rollouts():
        try:
            if p.resolve() in excluded:
                continue
        except OSError:
            pass
        fp = _page_facts(p)
        if fp is not None:
            pages.append(fp)
    return pages


def _page_thread_id(pg: ChainPage) -> str:
    meta = pg.doc.meta or {}
    return str(meta.get("id") or meta.get("session_id") or "")


def resolve_chain(ref: str, max_pages: int = 32) -> Chain:
    """Walk history_base pointers backwards, oldest page first.

    The start page is chosen by META id match (never filename containment —
    published fork copies share the filename prefix). Predecessors are picked
    by tightest coverage of the base cutoff, so branch pages that merely
    overlap the cutoff region don't hijack the chain.
    """
    pages = _all_pages()

    ref_str = str(ref)
    starts = [
        pg
        for pg in pages
        if ref_str in (pg.doc.session_id, _page_thread_id(pg))
        or pg.doc.session_id.startswith(ref_str)
        or _page_thread_id(pg).startswith(ref_str)
    ]
    if starts:
        start = max(starts, key=lambda pg: pg.max_ordinal or 0)
    else:
        from .sessions import resolve_session

        start = _page_facts(resolve_session(ref_str))
        if start is None:
            raise SystemExit(f"could not load session for chain walk: {ref!r}")
        for pg in pages:
            if pg.path == start.path:
                start = pg
                break

    chain = Chain(pages=[start])
    if start.base_thread is None:
        if len(starts) <= 1:
            chain.notes.append("session has no history_base — single-page thread")
        return chain

    seen_paths = {start.path}
    current = start
    while current.base_thread and len(chain.pages) < max_pages:
        base_id = current.base_thread
        cutoff = current.base_cutoff
        candidates = [
            pg
            for pg in pages
            if pg.path not in seen_paths and pg.max_ordinal is not None and (pg.min_ordinal or 0) < cutoff
        ]
        if not candidates:
            chain.notes.append(
                f"chain root: no predecessor page on disk for base thread {base_id} "
                f"(cutoff {cutoff}) — history before this point is unavailable"
            )
            break
        # tightest page that reaches the cutoff, else the closest below it
        covering = [pg for pg in candidates if pg.max_ordinal >= cutoff]
        pred = (
            min(covering, key=lambda pg: (pg.max_ordinal or 0) - cutoff)
            if covering
            else max(candidates, key=lambda pg: pg.max_ordinal or 0)
        )
        if not covering:
            chain.notes.append(
                f"gap: best predecessor {pred.path.name} reaches ordinal {pred.max_ordinal}, "
                f"below the base cutoff {cutoff} — records in between are missing on disk"
            )
        chain.pages.insert(0, pred)
        chain.notes.append(f"linked: {pred.path.name} -> {current.path.name} (cutoff {cutoff})")
        seen_paths.add(pred.path)
        current = pred
    return chain


def _archive_md(records: list[Record], out: Path, header: str) -> None:
    """Readable transcript of the records a flatten dropped."""
    from .rollout import item_text

    lines = [f"# Flattened-away records", "", header, "", f"{len(records)} record(s) archived {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')} — cissor flatten", ""]
    for r in records:
        p = r.payload or {}
        ts = (r.raw.get("timestamp") or "")[:19]
        o = r.raw.get("ordinal")
        kind = p.get("type", r.type)
        role = p.get("role", "")
        name = p.get("name", "")
        label = kind + (f" ({role})" if role else "") + (f" [{name}]" if name else "")
        lines.append(f"## ordinal {o} · {ts} · {label}")
        lines.append("")
        text = item_text(p)
        if not text:
            text = f"`({kind}: no text payload)`"
        if len(text) > 20000:
            text = text[:20000] + f"\n\n[... {len(text) - 20000} more chars]"
        lines.append(text)
        lines.append("")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")


def flatten_doc(
    ref: str,
    from_compaction: int | str | None = None,
    archive: Path | None = None,
) -> tuple[Rollout, list[str]]:
    """Build a single-page Rollout spanning the whole chain.

    from_compaction: None = keep everything; 'last' or N (1-based,
    chronological across the chain) = keep only that compaction record
    (its replacement summary) and everything after it.
    """
    chain = resolve_chain(ref)
    merged, notes = chain.merged_records()
    all_notes = list(chain.notes) + notes

    newest = chain.newest
    flat = Rollout(path=newest.doc.path)
    # one flat file, one meta: strip every page's own meta record
    body = [r for r in merged if r.type != "session_meta"]
    dropped: list[Record] = []

    if from_compaction is not None:
        cps = [r for r in body if r.type == "compacted"]
        if not cps:
            raise SystemExit("chain has no compaction points to flatten from")
        if from_compaction == "last":
            target = cps[-1]
        else:
            n = int(from_compaction)
            if not (1 <= n <= len(cps)):
                raise SystemExit(f"compaction #{n} out of range (chain has {len(cps)})")
            target = cps[n - 1]
        t_ord = target.raw.get("ordinal")
        kept, dropped = [], []
        for r in body:
            o = r.raw.get("ordinal")
            if isinstance(o, int) and t_ord is not None and o < t_ord:
                dropped.append(r)
            else:
                kept.append(r)
        body = kept
        all_notes.append(
            f"flattened from compaction @ ordinal {t_ord}: kept {len(body)} of {len(merged)} chain records "
            f"({len(dropped)} archived)"
        )
        if archive is not None and dropped:
            _archive_md(
                dropped,
                archive,
                header=(
                    f"Dropped by `cissor fork {ref} --flatten --from-compaction {from_compaction}` — "
                    "hidden pre-compaction history of thread " + str(newest.doc.session_id)
                ),
            )
            all_notes.append(f"archived dropped records: {archive}")

    flat.records = [Record(idx=i, raw=dict(r.raw)) for i, r in enumerate(body)]
    flat.meta = newest.doc.meta
    flat.load_warnings = []

    # fresh meta: new thread id, chain pointers dropped so resume reads THIS file only
    meta_source = newest.doc.records[0].raw if newest.doc.records else {}
    new_id = str(uuid.uuid4())
    raw_meta = new_session_meta(
        newest.doc.meta, new_id, (newest.doc.meta or {}).get("timestamp", "")
    )
    raw_meta["payload"].pop("history_base", None)
    raw_meta["payload"]["flattened_from"] = newest.doc.session_id
    for k, v in meta_source.items():
        if k not in ("timestamp", "type", "payload", "ordinal", "history_base"):
            raw_meta.setdefault(k, v)
    all_ords = [r.raw["ordinal"] for r in flat.records if isinstance(r.raw.get("ordinal"), int)]
    if all_ords:
        lo = min(all_ords)
        raw_meta["ordinal"] = lo - 1 if lo > 0 else max(all_ords) + 1
    flat.records.insert(0, Record(idx=0, raw=raw_meta))
    for i, r in enumerate(flat.records):
        r.idx = i
    flat.meta = raw_meta["payload"]
    return flat, all_notes
