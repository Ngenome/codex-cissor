from __future__ import annotations

import json

import pytest

from conftest import compacted_session, write_rollout  # noqa: F401
from codex_cissor.pagination import flatten_doc, resolve_chain
from codex_cissor.rollout import load_rollout
from codex_cissor.sessions import fork_session
from codex_cissor.validate import validate

AID = "0aaaaaaa-0000-0000-0000-000000000001"
BID = "0bbbbbbb-0000-0000-0000-000000000002"


def _page(codex_home, day, ts, thread_id, base, cutoff, ord_start, compact_at=None):
    """A paginated page: meta (+history_base), 4 records, optional compaction."""
    recs = [
        {
            "timestamp": ts,
            "ordinal": ord_start,
            "type": "session_meta",
            "payload": {
                "session_id": thread_id,
                "id": thread_id,
                "timestamp": ts,
                "cwd": "/tmp/p",
                "history_base": {"thread_id": base, "end_ordinal_exclusive": cutoff} if base else None,
            },
        }
    ]
    if recs[0]["payload"]["history_base"] is None:
        del recs[0]["payload"]["history_base"]
    ords = []
    for i in range(1, 5):
        o = ord_start + i
        ords.append(o)
        recs.append(
            {
                "timestamp": ts,
                "ordinal": o,
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": f"page {day} msg {i}"}]},
            }
        )
    if compact_at is not None:
        recs.append(
            {
                "timestamp": ts,
                "ordinal": compact_at,
                "type": "compacted",
                "payload": {
                    "message": f"summary of page {day}",
                    "replacement_history": [
                        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": f"compact summary {day}"}]}
                    ],
                },
            }
        )
    p = codex_home / "sessions" / "2026" / "09" / day / f"rollout-2026-09-{day}T00-00-00-{thread_id}.jsonl"
    write_rollout(p, recs)
    return p


@pytest.fixture
def chain_pages(codex_home):
    """Two pages: B continues A (cutoff 100); B holds a compaction."""
    page_a = _page(codex_home, "01", "2026-09-01T00:00:00Z", AID, None, None, 10, compact_at=None)
    page_b = _page(codex_home, "02", "2026-09-02T00:00:00Z", BID, AID, 100, 90, compact_at=95)
    return page_a, page_b


def test_resolve_chain_walks_history_base(chain_pages):
    page_a, page_b = chain_pages
    chain = resolve_chain(str(page_b))
    assert [pg.doc.session_id for pg in chain.pages] == [AID, BID]


def test_chain_compaction_points_across_pages(chain_pages):
    page_a, page_b = chain_pages
    chain = resolve_chain(str(page_b))
    cps = chain.compaction_points()
    assert len(cps) == 1  # the one on page B
    assert cps[0]["page"] == page_b.name


def test_flatten_merges_chain_and_clears_history_base(chain_pages, codex_home):
    page_a, page_b = chain_pages
    flat, notes = flatten_doc(str(page_b))
    assert flat.session_id != "0bbbbbbb-0000-0000-0000-000000000002", "flatten creates a new session id"
    meta_payload = flat.records[0].payload
    assert "history_base" not in meta_payload
    assert meta_payload.get("flattened_from") == "0bbbbbbb-0000-0000-0000-000000000002"
    ords = [r.raw.get("ordinal") for r in flat.records if isinstance(r.raw.get("ordinal"), int)]
    assert len(ords) == len(set(ords)), "no duplicate ordinals in the flat file"
    # meta(1) + A's 4 messages + B's 4 messages + compaction (page metas stripped)
    assert len(flat.records) == 10


def test_flatten_from_compaction_last(chain_pages, codex_home):
    page_a, page_b = chain_pages
    flat, notes = flatten_doc(str(page_b), from_compaction="last")
    types = [r.type for r in flat.records]
    assert "compacted" in types
    # everything BEFORE the compaction ordinal is dropped
    comp_ordinal = next(r.raw["ordinal"] for r in flat.records if r.type == "compacted")
    assert all(r.raw.get("ordinal", 0) >= comp_ordinal for r in flat.records[1:])
    assert flat.records[0].type == "session_meta"


def test_flatten_from_compaction_archives_dropped(tmp_path, chain_pages):
    page_a, page_b = chain_pages
    out = tmp_path / "dropped.md"
    flat, notes = flatten_doc(str(page_b), from_compaction="last", archive=out)
    assert out.exists()
    text = out.read_text(encoding="utf-8")
    assert "Flattened-away records" in text
    assert "ordinal 11" in text, "page A's dropped messages are in the archive"
    assert any("archived dropped records" in n for n in notes)


def test_flattened_fork_publishes_clean(chain_pages, codex_home):
    page_a, page_b = chain_pages
    result = fork_session(page_b, name="flat-fork", flatten=True)
    fork_doc = load_rollout(result["path"])
    assert "history_base" not in (fork_doc.meta or {})
    issues = [i for i in validate(fork_doc) if i.severity == "error"]
    assert issues == []
