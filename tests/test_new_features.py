import json
from pathlib import Path

import pytest

import codex_cissor.asks as asks_mod
import codex_cissor.styles as styles_mod
from conftest import SESSION_ID, write_rollout

import codex_cissor.sessions as sessions
from codex_cissor.activity import activity_path, log_event, read_events, stats
from codex_cissor.config import load_manifest
from codex_cissor.edits import apply_and_save, op_extract
from codex_cissor.export import render_transcript, write_chronicle_segment
from codex_cissor.rollout import load_rollout
from codex_cissor.selection import resolve_selection
from codex_cissor.validate import validate


def _sel(doc, scope="auto", **kw):
    items = doc.build_items(scope=scope)
    return resolve_selection(doc, items, **kw), items


def test_style_builtin_fallback(codex_home):
    assert styles_mod.get_style_prompt("short") == styles_mod.BUILTIN_STYLES["short"]
    assert styles_mod.style_file("short").exists() is False


def test_style_file_override(codex_home):
    p = styles_mod.materialize("short")
    assert p.exists()
    p.write_text("CUSTOM PROMPT OVERRIDE", encoding="utf-8")
    assert styles_mod.get_style_prompt("short") == "CUSTOM PROMPT OVERRIDE"
    styles_mod.reset_style("short")
    assert styles_mod.get_style_prompt("short") == styles_mod.BUILTIN_STYLES["short"]


def test_style_custom_and_unknown(codex_home):
    p = styles_mod.style_file("my-flavour")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("MY CUSTOM STYLE", encoding="utf-8")
    assert styles_mod.get_style_prompt("my-flavour") == "MY CUSTOM STYLE"
    assert "my-flavour" in styles_mod.available_styles()
    with pytest.raises(SystemExit):
        styles_mod.get_style_prompt("nope")


def test_scope_full_exposes_pre_compaction(compacted_session):
    doc = load_rollout(compacted_session)
    items_full = doc.build_items(scope="full")
    texts = [it.text for it in items_full]
    assert any("old request one" in t for t in texts)
    assert not any("summary of turns 1-2" in t for t in texts)
    assert all(it.scope == "record" for it in items_full)
    items_auto = doc.build_items()
    assert len(items_full) > len(items_auto)


def test_compaction_points(compacted_session):
    doc = load_rollout(compacted_session)
    pts = doc.compaction_points()
    assert len(pts) == 1
    pt = pts[0]
    assert pt["line"] == 9
    assert pt["hidden_items"] == 6
    assert pt["hidden_tokens"] > 0
    assert pt["replacement_items"] == 1


def test_extract_md_and_json(basic_session, tmp_path):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, item_spec="4-5")
    out_md = tmp_path / "span.md"
    op_extract(doc, sel.ordered_items(items), out_md, fmt="md", evict=False)
    text = out_md.read_text(encoding="utf-8")
    assert "shell" in text and "src/auth.py" in text

    out_json = tmp_path / "span.json"
    op_extract(doc, sel.ordered_items(items), out_json, fmt="json", evict=False)
    payloads = json.loads(out_json.read_text(encoding="utf-8"))
    assert payloads[0]["type"] == "function_call"
    assert payloads[0]["call_id"] == "call_aaa"


def test_extract_raw_roundtrip(basic_session, tmp_path):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, item_spec="2")
    out = tmp_path / "span.jsonl"
    op_extract(doc, sel.ordered_items(items), out, fmt="raw", evict=False)
    line = out.read_text(encoding="utf-8").strip()
    rec = json.loads(line)
    assert rec["type"] == "response_item"
    assert rec["payload"]["role"] == "user"


def test_extract_evict_leaves_pointer(basic_session, tmp_path):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, item_spec="4-5")
    out = tmp_path / "evicted.md"
    report = op_extract(doc, sel.ordered_items(items), out, fmt="md", evict=True, summary="Ran rg to find login code.", force=False)
    apply_and_save(doc, report)
    assert out.exists()
    doc2 = load_rollout(basic_session)
    assert [i for i in validate(doc2) if i.severity == "error"] == []
    texts = [it.text for it in doc2.build_items()]
    pointer = next(t for t in texts if "<context_evicted>" in t)
    assert str(out) in pointer
    assert "Ran rg to find login code." in pointer
    assert not any("call_aaa" in t for t in texts)
    assert any("login bug" in t for t in texts)


def test_extract_evict_requires_contiguous(basic_session, tmp_path):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, item_spec="4,8")
    with pytest.raises(SystemExit) as e:
        op_extract(doc, sel.ordered_items(items), tmp_path / "x.md", evict=True)
    assert "contiguous" in str(e.value)


def test_extract_evict_from_text_anchor_inclusive(basic_session, tmp_path):
    doc = load_rollout(basic_session)
    sel, items = _sel(doc, from_text="please fix the login bug", to_text="I found the bug")
    assert sel.item_nos == [2, 3, 4, 5, 6, 7]
    out = tmp_path / "evicted2.md"
    report = op_extract(doc, sel.ordered_items(items), out, fmt="md", evict=True)
    apply_and_save(doc, report)
    doc2 = load_rollout(basic_session)
    assert [i for i in validate(doc2) if i.severity == "error"] == []
    texts = [it.text for it in doc2.build_items()]
    pointer = next(t for t in texts if "<context_evicted>" in t)
    assert "items 2-7" in pointer
    assert "please fix the login bug" not in " ".join(texts)


def test_render_transcript_content(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    md = render_transcript(doc, items)
    assert "# Codex session export" in md
    assert doc.session_id in md
    assert "## Turn 1" in md
    assert "**User**" in md
    assert "**Assistant**" in md
    assert "Tool call: shell" in md
    assert "Tool output" in md


def test_chronicle_segment_numbering(tmp_path):
    d = tmp_path / "chronicles"
    seg1, idx = write_chronicle_segment(d, "# Conversation chronicle: first one\n\nprose\n", "sess-1")
    seg2, idx2 = write_chronicle_segment(d, "# Conversation chronicle: second one\n\nprose\n### Event index\n\n- Items 1-2 (turn 1): a â€” b\n", "sess-2")
    assert seg1.name.startswith("0001-")
    assert seg2.name.startswith("0002-")
    index_text = idx2.read_text(encoding="utf-8")
    assert "first one" in index_text and "second one" in index_text
    assert "- Items 1-2 (turn 1): a â€” b" in index_text


def test_ask_store_lifecycle(codex_home, tmp_path):
    target_file = tmp_path / "big.json"
    target_file.write_text('{"items": [{"id": 1, "name": "widget"}, {"id": 2, "name": "gadget"}]}', encoding="utf-8")
    target = asks_mod.resolve_file_target(target_file)
    store = {"id": asks_mod._new_id(), "created": None, "model": "test-model", "target": target, "turns": []}
    asks_mod.save_store(store)
    loaded = asks_mod.load_ask(store["id"])
    assert loaded["id"] == store["id"]
    assert loaded["target"]["kind"] == "file"
    prefix = store["id"][:5]
    assert asks_mod.load_ask(prefix)["id"] == store["id"]
    content = asks_mod.collect_content(loaded["target"], {"encoding": "o200k_base"})
    assert "widget" in content
    assert asks_mod.list_asks()[0]["id"] == store["id"]


def test_ask_question_single_call(codex_home, tmp_path, monkeypatch):
    calls = []

    def fake_chat(cfg, model, messages):
        calls.append(messages)
        return "The schema has two fields: id and name."

    monkeypatch.setattr(asks_mod, "chat", fake_chat)
    target_file = tmp_path / "data.json"
    target_file.write_text('{"a": 1}', encoding="utf-8")
    store = {"id": "ax", "model": "m", "target": asks_mod.resolve_file_target(target_file), "turns": []}
    content = asks_mod.collect_content(store["target"], {"encoding": "o200k_base"})
    a1 = asks_mod.ask_question(store, content, "what is this?", {}, "m")
    assert a1 == "The schema has two fields: id and name."
    assert len(store["turns"]) == 1
    a2 = asks_mod.ask_question(store, content, "and now?", {}, "m")
    assert len(calls[1]) >= 4
    assert calls[1][1]["role"] == "user"
    assert calls[1][1]["content"] == "what is this?"
    assert calls[1][2]["content"] == a1


def test_ask_question_map_reduce(codex_home, tmp_path, monkeypatch):
    seen = []

    def fake_chat(cfg, model, messages):
        seen.append(messages[-1]["content"])
        if "FRAGMENT" in messages[-1]["content"] or "QUESTION TO ANSWER" in messages[-1]["content"]:
            return "relevant fragment facts"
        return "final grounded answer"

    monkeypatch.setattr(asks_mod, "chat", fake_chat)
    cfg = {"ask_max_input_tokens": 10, "chunk_tokens": 20, "encoding": "o200k_base"}
    content = "\n\n".join(f"paragraph {i} " + "x" * 200 for i in range(6))
    store = {"id": "ay", "model": "m", "target": {"kind": "file", "path": "x"}, "turns": []}
    answer = asks_mod.ask_question(store, content, "what?", cfg, "m")
    assert answer == "final grounded answer"
    map_calls = [c for c in seen if "QUESTION TO ANSWER" in c]
    assert len(map_calls) >= 2
    assert any("EXTRACTS" in c for c in seen)
    assert len(store["turns"]) == 1


def test_activity_log(codex_home):
    log_event("fork", session="s1", fork_id="f1", name="n")
    log_event("edit", session="s2", op="drop", items=[1, 2], tokens_before=100, tokens_after=50)
    events = read_events()
    assert len(events) == 2
    assert events[0]["kind"] == "fork"
    assert events[1]["op"] == "drop"
    filtered = read_events(session="s2")
    assert len(filtered) == 1 and filtered[0]["session"] == "s2"
    assert activity_path().exists()


def test_fork_logs_activity(basic_session, codex_home):
    result = sessions.fork_session(basic_session, name="logged-fork")
    events = read_events(kind=None) if False else read_events()
    fork_events = [e for e in events if e["kind"] == "fork"]
    assert fork_events and fork_events[-1]["fork_id"] == result["id"]


def test_fork_channel_and_dedupe(basic_session, codex_home):
    r1 = sessions.fork_session(basic_session, channel="diet")
    assert r1["channel"] == "diet"
    r2 = sessions.fork_session(basic_session, channel="diet")
    assert r2["channel"] == "diet"
    assert r2.get("warning") and "already exists" in r2["warning"]
    assert r1.get("warning") is None


def test_fork_channel_default_and_lineage(basic_session, codex_home):
    r1 = sessions.fork_session(basic_session, name="first")
    assert r1["channel"] == SESSION_ID
    r2 = sessions.fork_session(Path(r1["path"]), name="second")
    assert r2["channel"] == SESSION_ID
    assert r2["chain"] == [SESSION_ID, r1["id"]]
    manifest = load_manifest()
    assert manifest["forks"][r2["id"]]["parent_fork"] == r1["id"]


def test_log_filters_and_stats(codex_home):
    log_event("fork", session="s1", channel="c1", project="C:\\proj\\alpha")
    log_event("edit", session="s2", op="drop", tokens_before=100, tokens_after=40, channel="c1", project="C:\\proj\\alpha")
    log_event("ask", session="s3", channel="c2", project="C:\\proj\\beta")
    ev = read_events(channel="c1")
    assert len(ev) == 2
    evp = read_events(project="alpha")
    assert len(evp) == 2
    st = stats(read_events())
    assert st["events"] == 3
    assert st["by_kind"] == {"fork": 1, "edit": 1, "ask": 1}
    assert st["tokens_saved_total"] == 60
    assert sorted(st["channels"]) == ["c1", "c2"]


def test_export_excludes_developer_and_synthetic(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    md = render_transcript(doc, items)
    assert "<environment_context>" not in md
    assert "**User**" in md
    assert "**Assistant**" in md
    assert "excluded" in md
    md2 = render_transcript(doc, items, include_synthetic=True)
    assert "<environment_context>" in md2


def test_fork_creates_draft_outside_sessions_tree(basic_session, codex_home):
    result = sessions.fork_session(basic_session, name="my-fork")
    fork_path = Path(result["path"])
    assert codex_home / "cxcm" / "forks" in fork_path.parents
    assert fork_path.name == f"{result['id']}.jsonl"
    sessions_files = [p for p in (codex_home / "sessions").rglob("*.jsonl") if result["id"] in p.stem]
    assert sessions_files == []
    doc = load_rollout(fork_path)
    assert doc.session_id == result["id"]
    assert doc.session_id != SESSION_ID
    assert doc.meta["id"] == result["id"]
    issues = validate(doc)
    assert [i for i in issues if i.severity == "error"] == []
    manifest = load_manifest()
    entry = manifest["forks"][result["id"]]
    assert entry["status"] == "draft"
    assert entry["name"] == "my-fork"
    assert entry["source_id"] == SESSION_ID


def test_ask_rejects_pdf(tmp_path):
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"%PDF-1.7 fake")
    with pytest.raises(SystemExit) as e:
        asks_mod.resolve_file_target(p)
    assert "Convert" in str(e.value) or "convert" in str(e.value)


def test_publish_moves_validated_fork_into_sessions_tree(basic_session, codex_home):
    result = sessions.fork_session(basic_session, name="to-publish")
    draft = Path(result["path"])
    from codex_cissor.sessions import publish_fork

    published = publish_fork(draft)
    assert Path(published["path"]) == Path(published["path"])
    assert published["fork_id"] == result["id"]
    canonical = Path(published["path"])
    assert codex_home / "sessions" in canonical.parents
    assert canonical.stem.endswith(result["id"])
    assert canonical.exists()
    doc = load_rollout(canonical)
    assert doc.session_id == result["id"]
    assert [i for i in validate(doc) if i.severity == "error"] == []
    entry = load_manifest()["forks"][result["id"]]
    assert entry["status"] == "published"
    with pytest.raises(SystemExit) as e:
        publish_fork(draft)
    assert "already published" in str(e.value)
    republished = publish_fork(draft, republish=True)
    assert republished["path"] == str(canonical)


def test_publish_blocked_on_structural_errors(basic_session, codex_home):
    import json as jsonlib

    result = sessions.fork_session(basic_session, name="broken")
    draft = Path(result["path"])
    records = [jsonlib.loads(l) for l in draft.read_text(encoding="utf-8").splitlines() if l.strip()]
    records.append({"timestamp": "2026-08-30T10:00:00.000Z", "type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": "{}", "call_id": "call_orphan_pub"}})
    draft.write_text("".join(jsonlib.dumps(r) + "\n" for r in records), encoding="utf-8")
    from codex_cissor.sessions import publish_fork

    with pytest.raises(SystemExit) as e:
        publish_fork(draft)
    assert "structural problems" in str(e.value)


def test_default_fork_name_uses_first_user_preview(basic_session, codex_home):
    result = sessions.fork_session(basic_session)
    assert result["name"] == "please-fix-the-login-bug-fork"


def test_transplant_appends_complete_pairs(basic_session, codex_home):
    from codex_cissor.edits import op_transplant

    src_doc = load_rollout(basic_session)
    src_items = src_doc.build_items()
    sel = resolve_selection(src_doc, src_items, turns="2")
    dst_result = sessions.fork_session(basic_session, name="dst")
    dst_doc = load_rollout(Path(dst_result["path"]))
    before = len(dst_doc.build_items())
    report = op_transplant(dst_doc, sel.ordered_items(src_items), source_label="src")
    apply_and_save(dst_doc, report)
    dst2 = load_rollout(Path(dst_result["path"]))
    after_items = dst2.build_items()
    assert len(after_items) == before + 4
    assert [i for i in validate(dst2) if i.severity == "error"] == []
    last4 = after_items[-4:]
    assert any(it.is_call and "apply_patch" in it.text for it in last4)
    assert any(it.is_call_output for it in last4)


def test_transplant_renames_colliding_call_ids(basic_session, codex_home):
    from codex_cissor.edits import op_transplant

    src_doc = load_rollout(basic_session)
    src_items = src_doc.build_items()
    sel = resolve_selection(src_doc, src_items, turns="1-2")
    dst_result = sessions.fork_session(basic_session, name="dst2")
    dst_doc = load_rollout(Path(dst_result["path"]))
    report = op_transplant(dst_doc, sel.ordered_items(src_items), source_label="src")
    assert any("colliding call_id" in n for n in report.notes)
    apply_and_save(dst_doc, report)
    dst2 = load_rollout(Path(dst_result["path"]))
    pairs = {}
    for it in dst2.build_items():
        if it.call_id:
            pairs.setdefault(it.call_id, set()).add(it.type)
    for cid, types in pairs.items():
        if "function_call" in types:
            assert "function_call_output" in types
    assert [i for i in validate(dst2) if i.severity == "error"] == []


def test_inject_appends_message_turn(basic_session, codex_home, tmp_path):
    from codex_cissor.edits import op_inject

    result = sessions.fork_session(basic_session, name="inject-dst")
    doc = load_rollout(Path(result["path"]))
    note = tmp_path / "notes.md"
    note.write_text("Project decisions:\n- use sqlite for storage\n- deploy on friday", encoding="utf-8")
    report = op_inject(doc, note.read_text(encoding="utf-8"), role="user", label="project_notes")
    apply_and_save(doc, report)
    doc2 = load_rollout(Path(result["path"]))
    items = doc2.build_items()
    last = items[-1]
    assert last.type == "message" and last.role == "user"
    assert "<project_notes>" in last.text and "sqlite" in last.text
    assert last.turn_no == items[-2].turn_no + 1
    assert [i for i in validate(doc2) if i.severity == "error"] == []


def test_summarize_custom_prompt_override(basic_session, monkeypatch):
    import codex_cissor.summarize as summ

    seen = {}

    def fake_chat(cfg, model, messages):
        seen["user"] = messages[-1]["content"]
        return "ok"

    monkeypatch.setattr(summ, "chat", fake_chat)
    doc = load_rollout(basic_session)
    items = doc.build_items()
    summ.summarize_items({}, "m", "short", items, style_prompt="MY CUSTOM PROMPT XYZ")
    assert "MY CUSTOM PROMPT XYZ" in seen["user"]


def test_skill_install_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    from codex_cissor.cli import main

    assert main(["skill", "install"]) == 0
    dest = tmp_path / "skills" / "cissor" / "SKILL.md"
    assert dest.exists()
    text = dest.read_text(encoding="utf-8")
    assert text.startswith("---") and "cissor" in text
    assert main(["skill", "install"]) == 0
    out = capsys.readouterr().out
    assert "already installed" in out
    assert main(["skill", "print"]) == 0
    assert capsys.readouterr().out.startswith("---")
    assert main(["skill", "path"]) == 0
    assert "install:" in capsys.readouterr().out
