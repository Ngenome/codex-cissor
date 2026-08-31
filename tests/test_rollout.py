from conftest import SESSION_ID, basic_records, compacted, msg, write_rollout

from codex_cissor.rollout import load_rollout
from codex_cissor.validate import validate


def test_load_basic(basic_session):
    doc = load_rollout(basic_session)
    assert doc.session_id == SESSION_ID
    assert doc.meta["cwd"] == "C:\\tmp\\proj"
    assert doc.compacted_records == []


def test_build_items_turns_and_synthetic(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    user_turn_starts = [it.item_no for it in items if it.type == "message" and it.role == "user"]
    assert len(items) == 12
    turns = sorted({it.turn_no for it in items})
    assert turns == [1, 2]
    env_item = next(it for it in items if "<environment_context>" in it.text)
    assert env_item.turn_no == 1
    second_user = user_turn_starts[-1]
    assert next(it for it in items if it.item_no == second_user).turn_no == 2


def test_tokens_estimated(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    assert all(it.tokens > 0 for it in items)
    assert sum(it.tokens for it in items) > 100


def test_real_usage(basic_session):
    doc = load_rollout(basic_session)
    real = doc.real_usage()
    assert real["total_token_usage"]["input_tokens"] == 42000


def test_compacted_effective_scope(compacted_session):
    doc = load_rollout(compacted_session)
    items = doc.build_items()
    texts = [it.text for it in items]
    assert not any("old request one" in t for t in texts)
    assert any("summary of turns 1-2" in t for t in texts)
    assert any("new request after compaction" in t for t in texts)
    assert len(doc.compacted_records) == 1


def test_compacted_pairs_intact(compacted_session):
    doc = load_rollout(compacted_session)
    issues = validate(doc)
    errors = [i for i in issues if i.severity == "error"]
    assert errors == []


def test_no_compaction_full_scope(basic_session):
    doc = load_rollout(basic_session)
    issues = validate(doc)
    assert [i for i in issues if i.severity == "error"] == []


def test_validate_detects_orphan_output(basic_session):
    doc = load_rollout(basic_session)
    doc.records = [r for r in doc.records if not (r.type == "response_item" and r.payload.get("call_id") == "call_aaa" and r.payload.get("type") == "function_call")]
    issues = validate(doc)
    assert any("output" in i.message and "no call" in i.message for i in issues if i.severity == "error")


def test_roundtrip_stability(basic_session, tmp_path):
    doc = load_rollout(basic_session)
    out = tmp_path / "roundtrip.jsonl"
    out.write_text(doc.to_jsonl(), encoding="utf-8")
    doc2 = load_rollout(out)
    assert len(doc2.records) == len(doc.records)
    assert doc2.to_jsonl() == doc.to_jsonl()


def test_multi_compaction_uses_last(codex_home):
    sid = "0aaaaaaa-0000-0000-0000-000000000002"
    records = [
        {"timestamp": "2026-08-30T10:00:00.000Z", "type": "session_meta", "payload": {"id": sid, "session_id": sid}},
        msg("user", "ancient history"),
        compacted("first summary", [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "summary one"}]}]),
        msg("user", "middle history"),
        compacted("second summary", [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "summary two"}]}]),
        msg("user", "current work"),
        msg("assistant", "ok"),
    ]
    p = codex_home / "sessions" / "2026" / "08" / "30" / f"rollout-2026-08-30T12-00-00-{sid}.jsonl"
    write_rollout(p, records)
    doc = load_rollout(p)
    items = doc.build_items()
    texts = [it.text for it in items]
    assert any("summary two" in t for t in texts)
    assert not any("summary one" in t or "ancient history" in t or "middle history" in t for t in texts)
