from __future__ import annotations

import json

from conftest import SESSION_ID, TS, basic_records, meta_record, msg, token_count_event, write_rollout

from codex_cissor.edits import op_inject
from codex_cissor.rollout import load_rollout
from codex_cissor.sessions import fork_session, publish_fork


def _ordinals(path):
    return [json.loads(l).get("ordinal") for l in open(path, encoding="utf-8")]


def _session_with_ordinals(codex_home, tmp_path):
    recs = basic_records()
    for i, r in enumerate(recs):
        r["ordinal"] = i
    p = (
        codex_home
        / "sessions"
        / "2026"
        / "08"
        / "30"
        / f"rollout-2026-08-30T10-00-00-{SESSION_ID}.jsonl"
    )
    return write_rollout(p, recs)


def test_fork_preserves_meta_ordinal(codex_home, tmp_path):
    src = _session_with_ordinals(codex_home, tmp_path)
    result = fork_session(src, name="ordinal-fork")
    ords = _ordinals(result["path"])
    assert ords[0] == 0, "forked session_meta keeps the dialect ordinal"
    assert ords[1:] == list(range(1, len(ords))), "untouched records keep their ordinals"


def test_fork_without_ordinals_stays_clean(codex_home, tmp_path):
    p = (
        codex_home
        / "sessions"
        / "2026"
        / "08"
        / "30"
        / f"rollout-2026-08-30T10-00-00-{SESSION_ID}.jsonl"
    )
    write_rollout(p, basic_records())
    result = fork_session(p, name="plain-fork")
    assert all(o is None for o in _ordinals(result["path"]))


def test_inject_stamps_next_ordinal(codex_home, tmp_path):
    src = _session_with_ordinals(codex_home, tmp_path)
    doc = load_rollout(src)
    max_before = max(o for o in _ordinals(src) if o is not None)
    op_inject(doc, "dialect marker", label="dialect_test")
    doc.path.write_text(doc.to_jsonl(), encoding="utf-8", newline="\n")
    ords = [o for o in _ordinals(src) if o is not None]
    assert ords[-1] == max_before + 1
    assert len(ords) == len(set(ords))


def test_inject_on_ordinalless_file_adds_none(codex_home, tmp_path):
    p = (
        codex_home
        / "sessions"
        / "2026"
        / "08"
        / "30"
        / f"rollout-2026-08-30T10-00-00-{SESSION_ID}.jsonl"
    )
    write_rollout(p, basic_records())
    doc = load_rollout(p)
    op_inject(doc, "no dialect marker", label="dialect_test")
    doc.path.write_text(doc.to_jsonl(), encoding="utf-8", newline="\n")
    assert all(o is None for o in _ordinals(p))


def test_published_fork_is_fully_stamped(codex_home, tmp_path):
    src = _session_with_ordinals(codex_home, tmp_path)
    result = fork_session(src, name="publish-ordinal")
    doc = load_rollout(result["path"])
    op_inject(doc, "final marker", label="publish_test")
    doc.path.write_text(doc.to_jsonl(), encoding="utf-8", newline="\n")
    published = publish_fork(doc.path)
    ords = _ordinals(published["path"])
    assert ords[0] == 0
    assert ords[-1] is not None, "injected final record carries an ordinal"
    assert len(ords) == len(set(o for o in ords if o is not None)) + sum(1 for o in ords if o is None)
