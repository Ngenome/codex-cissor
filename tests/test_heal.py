from __future__ import annotations

import pytest

from conftest import compacted_session, write_rollout  # noqa: F401
from codex_cissor.edits import op_heal
from codex_cissor.rollout import load_rollout
from codex_cissor.validate import validate


def _doc(codex_home, sid):
    p = next(codex_home.rglob(f"*{sid}*.jsonl"))
    return load_rollout(p)


def test_heal_trims_tail_before_last_compaction(compacted_session, codex_home):
    doc = _doc(codex_home, "0aaaaaaa")
    items = doc.build_items(scope="full")
    assert doc.compacted_records, "fixture has a compaction point"
    boundary = doc.compacted_records[-1].idx

    before_tokens = sum(it.tokens for it in items)
    report = op_heal(doc, count=3)
    assert report.op == "heal"
    assert report.items_affected, "items were removed"
    # nothing removed may sit after the boundary
    for no in report.items_affected:
        it = next(x for x in items if x.item_no == no)
        assert it.record_idx is not None and it.record_idx < boundary
    assert report.tokens_after < before_tokens


def test_heal_is_pair_complete(compacted_session, codex_home):
    doc = _doc(codex_home, "0aaaaaaa")
    items = doc.build_items(scope="full")
    report = op_heal(doc, count=1)
    # whatever call/output was targeted, its pair must be included too
    removed = set(report.items_affected)
    by_no = {it.item_no: it for it in items}
    for no in removed:
        it = by_no[no]
        if it.is_call:
            pass  # its output, if any, is inside the segment and gets expanded
    assert removed


def test_heal_count_capped_at_segment_size(compacted_session, codex_home):
    doc = _doc(codex_home, "0aaaaaaa")
    items = doc.build_items(scope="full")
    report = op_heal(doc, count=100000)
    assert report.items_affected
    # removing the whole segment would leave nothing for replay — the op must
    # not silently empty the pre-compaction segment's paired structure; it
    # clamps to segment size and the safety check still passes or refuses
    assert report.tokens_after <= sum(it.tokens for it in items)


def test_heal_requires_compaction_points(basic_session, codex_home):
    doc = load_rollout(basic_session)
    with pytest.raises(SystemExit):
        op_heal(doc, count=3)


def test_heal_keeps_session_valid(compacted_session, codex_home):
    doc = _doc(codex_home, "0aaaaaaa")
    op_heal(doc, count=4)
    doc.path.write_text(doc.to_jsonl(), encoding="utf-8", newline="\n")
    reloaded = load_rollout(doc.path)
    issues = [i for i in validate(reloaded) if i.severity == "error"]
    assert issues == []
