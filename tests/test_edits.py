import json
from pathlib import Path

from conftest import SESSION_ID, write_rollout

import pytest

import codex_cissor.sessions as sessions
from codex_cissor.config import load_manifest
from codex_cissor.edits import apply_and_save, op_drop, op_replace, op_trim_inputs, op_trim_outputs, op_uncompact
from codex_cissor.rollout import load_rollout
from codex_cissor.selection import resolve_selection
from codex_cissor.validate import validate


def _sel(doc, **kw):
    items = doc.build_items()
    return resolve_selection(doc, items, **kw), items


def test_drop_turns_keeps_pairs(basic_session):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, turns="2")
    report = op_drop(doc, sel.ordered_items(items))
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    issues = validate(doc2)
    assert [i for i in issues if i.severity == "error"] == []
    texts = [it.text for it in doc2.build_items()]
    assert not any("tests" in t and "write" in t for t in texts)
    assert any("login bug" in t for t in texts)
    assert (basic_session.parent / (basic_session.stem + ".jsonl.cxcm-bak")).exists() or basic_session.with_suffix(".jsonl.cxcm-bak").exists()


def test_drop_call_requires_output(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    call_item = next(it for it in items if it.type == "function_call")
    sel, _ = _sel(doc, item_spec=str(call_item.item_no))
    outs = {it.call_id for it in items if it.is_call_output}
    with pytest.raises(SystemExit) as e:
        op_drop(doc, [call_item])
    assert "orphan" in str(e.value)


def test_drop_with_call_auto_includes_output(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    call_item = next(it for it in items if it.type == "function_call" and it.call_id == "call_aaa")
    out_item = next(it for it in items if it.is_call_output and it.call_id == "call_aaa")
    sel, _ = _sel(doc, item_spec=f"{call_item.item_no}-{out_item.item_no}")
    report = op_drop(doc, sel.ordered_items(items))
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    assert [i for i in validate(doc2) if i.severity == "error"] == []
    remaining_cids = {it.call_id for it in doc2.build_items() if it.call_id}
    assert "call_aaa" not in remaining_cids


def test_drop_includes_attached_reasoning(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    call_item = next(it for it in items if it.type == "function_call" and it.call_id == "call_aaa")
    out_item = next(it for it in items if it.is_call_output and it.call_id == "call_aaa")
    sel, _ = _sel(doc, item_spec=f"{call_item.item_no}-{out_item.item_no}")
    report = op_drop(doc, sel.ordered_items(items))
    assert any("reasoning item" in n for n in report.notes)
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    kept = doc2.build_items()
    reasoning_before_call = [
        it for i, it in enumerate(kept)
        if it.type == "reasoning" and "user wants login fixed" in it.text
    ]
    assert not reasoning_before_call


def test_drop_cannot_remove_last_user_message(basic_session):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, all_items=True)
    with pytest.raises(SystemExit) as e:
        op_drop(doc, sel.ordered_items(items))
    assert "user message" in str(e.value)


def test_replace_with_summary(basic_session):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, turns="1")
    report = op_replace(doc, sel.ordered_items(items), "User asked to fix a login bug; it was a missing null check in src/auth.py; fixed.", style="short")
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    assert [i for i in validate(doc2) if i.severity == "error"] == []
    new_items = doc2.build_items()
    texts = [it.text for it in new_items]
    assert any("<context_summary>" in t and "null check" in t for t in texts)
    assert not any("rg login" in t for t in texts)
    assert any("tests" in t for t in texts)
    summary_item = next(it for it in new_items if "<context_summary>" in it.text)
    assert summary_item.role == "user"
    assert summary_item.turn_no == 1


def test_replace_all_turns(basic_session):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, all_items=True)
    report = op_replace(doc, sel.ordered_items(items), "Everything: login bug fixed, tests written.", style="short")
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    assert [i for i in validate(doc2) if i.severity == "error"] == []
    assert len(doc2.build_items()) == 1


def test_trim_outputs_stub(basic_session):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, item_spec="5")
    report = op_trim_outputs(doc, sel.ordered_items(items), keep_chars=10)
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    out_item = next(it for it in doc2.build_items() if it.is_call_output and it.call_id == "call_aaa")
    assert "elided" in out_item.text
    assert "src/auth.py" not in out_item.text
    call_item = next(it for it in doc2.build_items() if it.is_call and it.call_id == "call_aaa")
    assert call_item is not None


def test_trim_inputs_stub(basic_session):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, item_spec="4")
    report = op_trim_inputs(doc, sel.ordered_items(items), keep_chars=5)
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    call_item = next(it for it in doc2.build_items() if it.is_call and it.call_id == "call_aaa")
    assert "elided" in call_item.text
    out_item = next(it for it in doc2.build_items() if it.is_call_output and it.call_id == "call_aaa")
    assert "src/auth.py" in out_item.text


def test_uncompact_restores_history(compacted_session):
    doc = load_rollout(compacted_session)
    before = len(doc.build_items())
    report = op_uncompact(doc, which="last")
    apply_and_save(doc, report)
    doc2 = load_rollout(compacted_session)
    after_items = doc2.build_items()
    assert len(after_items) > before
    texts = [it.text for it in after_items]
    assert any("old request one" in t for t in texts)
    assert not any("summary of turns 1-2" in t for t in texts)
    assert [i for i in validate(doc2) if i.severity == "error"] == []


def test_edit_items_inside_compaction_payload(compacted_session):
    doc = load_rollout(compacted_session)
    sel, items = _sel(doc, item_spec="1")
    report = op_drop(doc, sel.ordered_items(items))
    apply_and_save(doc, report)
    doc2 = load_rollout(compacted_session)
    compacted_rec = doc2.compacted_records[0]
    assert compacted_rec.raw["payload"]["replacement_history"] == []
    assert len(doc2.compacted_records) == 1
    assert len(doc2.build_items()) == 5


def test_fork_creates_new_resumable_session(basic_session, codex_home):
    result = sessions.fork_session(basic_session, name="my-fork")
    fork_path = result["path"]
    doc = load_rollout(fork_path)
    assert doc.session_id == result["id"]
    assert doc.session_id != SESSION_ID
    assert doc.meta["id"] == result["id"]
    issues = validate(doc)
    assert [i for i in issues if i.severity == "error"] == []
    stem = Path(fork_path).stem
    assert stem.endswith(result["id"])
    manifest = load_manifest()
    assert result["id"] in manifest["forks"]
    assert manifest["forks"][result["id"]]["name"] == "my-fork"
    assert manifest["forks"][result["id"]]["source_id"] == SESSION_ID


def test_preexisting_errors_do_not_block_edits(codex_home):
    sid = "0aaaaaaa-0000-0000-0000-000000000003"
    records = [
        {"timestamp": "2026-08-30T10:00:00.000Z", "type": "session_meta", "payload": {"id": sid, "session_id": sid}},
        {"timestamp": "2026-08-30T10:00:01.000Z", "type": "response_item", "payload": {"type": "function_call", "name": "wait", "arguments": "{}", "call_id": "call_orphan"}},
        {"timestamp": "2026-08-30T10:00:02.000Z", "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "do the thing"}]}},
        {"timestamp": "2026-08-30T10:00:03.000Z", "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}},
    ]
    p = codex_home / "sessions" / "2026" / "08" / "30" / f"rollout-2026-08-30T13-00-00-{sid}.jsonl"
    write_rollout(p, records)
    doc = load_rollout(p)
    sel, items = _sel(doc, item_spec="3")
    report = op_drop(doc, sel.ordered_items(items))
    apply_and_save(doc, report)
    doc2 = load_rollout(p)
    assert len(doc2.build_items()) == 2


def test_resolve_by_name_and_prefix(basic_session, codex_home):
    result = sessions.fork_session(basic_session, name="fix-thing")
    resolved = sessions.resolve_session("fix-thing")
    assert resolved == Path(result["path"])
    resolved2 = sessions.resolve_session(result["id"][:8])
    assert resolved2 == Path(result["path"])


def _ns(session, force=False):
    import argparse

    return argparse.Namespace(session=session, force=force)


def test_edit_refuses_latest_and_non_forks_always(basic_session, codex_home):
    from codex_cissor.cli import _require_editable_target

    with pytest.raises(SystemExit) as e:
        _require_editable_target(_ns("latest"))
    assert "explicit fork id" in str(e.value)
    with pytest.raises(SystemExit) as e:
        _require_editable_target(_ns(str(basic_session), force=True))
    assert "never edits canonical sessions" in str(e.value)
    with pytest.raises(SystemExit) as e:
        _require_editable_target(_ns(str(basic_session)))
    assert "never edits canonical sessions" in str(e.value)


def test_edit_accepts_fork_id(basic_session, codex_home):
    from codex_cissor.cli import _require_editable_target

    result = sessions.fork_session(basic_session, name="edittarget")
    resolved = _require_editable_target(_ns(result["id"][:8]))
    assert Path(resolved) == Path(result["path"])
