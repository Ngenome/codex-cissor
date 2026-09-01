from __future__ import annotations

import json

import pytest

from codex_cissor import context_index as ci
from codex_cissor.rollout import load_rollout


def _items(basic_session):
    doc = load_rollout(basic_session)
    return doc, doc.build_items("o200k_base", scope="full")


def test_write_calls_classified_as_write(basic_session):
    _, items = _items(basic_session)
    kinds = ci._pair_call_kinds(items)
    # apply_patch call (call_bbb) is a write; shell/rg call (call_aaa) is a read
    assert kinds["call_bbb"] == "write"
    assert kinds["call_aaa"] == "read"


def test_classify_user_assistant_meta(basic_session):
    _, items = _items(basic_session)
    kinds = ci._pair_call_kinds(items)
    by_no = {it.item_no: it for it in items}
    # item 2 = "please fix the login bug" (real user), item 1 = <environment_context>
    assert ci.classify_item(by_no[2], kinds) == "user"
    assert ci.classify_item(by_no[1], kinds) == "meta"
    assert ci.classify_item(by_no[3], kinds) == "assistant"  # reasoning
    assert ci.classify_item(by_no[4], kinds) == "read"  # rg call
    assert ci.classify_item(by_no[10], kinds) == "write"  # apply_patch call


def test_local_outline_groups_turns(basic_session):
    _, items = _items(basic_session)
    outline = ci.local_outline(items)
    assert outline["turns"], "expected turns"
    nos = [n for t in outline["turns"] for n in t["items"]]
    assert nos == sorted(nos)
    assert sum(t["tokens"] for t in outline["turns"]) > 0


def test_parse_turns_tolerates_fences_and_bad_rows():
    raw = '```json\n{"turns": [{"turn": 1, "title": "t", "summary": "s", "category": "user", "tags": []}, {"bogus": true}, {"turn": "x"}]}\n```'
    turns = ci._parse_turns(raw)
    assert len(turns) == 1
    assert turns[0]["category"] == "user"


def test_parse_turns_rejects_non_json():
    with pytest.raises(ci.SummarizeError):
        ci._parse_turns("I cannot do that")


def test_build_index_with_stubbed_chat(basic_session, codex_home, monkeypatch):
    _, items = _items(basic_session)
    turns_present = sorted({it.turn_no for it in items})

    def fake_chat(cfg, model, messages, max_retries=3, *, api_base=None, api_key=None):
        return json.dumps(
            {
                "turns": [
                    {
                        "turn": t,
                        "title": f"turn {t} title",
                        "summary": f"turn {t} summary",
                        "category": "mixed",
                        "tags": ["key-result"],
                    }
                    for t in turns_present
                ]
            }
        )

    monkeypatch.setattr(ci, "chat", fake_chat)
    monkeypatch.setattr(ci, "estimate_tokens_from_text", lambda text, enc="o200k_base": 10)

    index = ci.build_index(str(basic_session))
    assert index["session_id"] == load_rollout(basic_session).session_id
    got_turns = {t["turn"] for t in index["turns"]}
    assert got_turns == set(turns_present)
    t1 = next(t for t in index["turns"] if t["turn"] == turns_present[0])
    assert t1["title"] == "turn 1 title"
    assert t1["items"], "turn record carries its item numbers"
    # cache persisted
    cached = ci.load_cached(index["session_id"])
    assert cached is not None and cached["turns"][0]["summary"] == "turn 1 summary"


def test_index_state_flags_missing_and_stale(basic_session, codex_home, monkeypatch):
    _, items = _items(basic_session)
    monkeypatch.setattr(ci, "chat", lambda *a, **k: '{"turns": []}')
    monkeypatch.setattr(ci, "estimate_tokens_from_text", lambda text, enc="o200k_base": 10)

    state = ci.index_state(str(basic_session))
    assert state["cached"] is False and state["stale"] is True
    assert state["outline"]["turns"]

    ci.build_index(str(basic_session))
    state = ci.index_state(str(basic_session))
    assert state["cached"] is True and state["stale"] is False
