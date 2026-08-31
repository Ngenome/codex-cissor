import pytest
from conftest import SESSION_ID

from codex_cissor.rollout import load_rollout
from codex_cissor.selection import resolve_selection


def test_select_by_turns(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    sel = resolve_selection(doc, items, turns="2")
    got = sel.ordered_items(items)
    assert got
    assert all(it.turn_no == 2 for it in got)
    assert any("tests" in it.text for it in got)


def test_select_by_turn_range_mixed(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    sel = resolve_selection(doc, items, turns="1,2")
    assert len(sel.item_nos) == len(items)


def test_select_by_items(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    sel = resolve_selection(doc, items, item_spec="5-7")
    assert sel.item_nos == [5, 6, 7]


def test_select_from_text(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    sel = resolve_selection(doc, items, from_text="now write tests")
    got = sel.ordered_items(items)
    assert got[0].text == "thanks, now write tests"
    assert got[-1].item_no == items[-1].item_no


def test_select_to_text(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    sel = resolve_selection(doc, items, to_text="I found the bug")
    got = sel.ordered_items(items)
    assert got[-1].text.startswith("I found the bug")
    assert got[0].item_no == 1


def test_from_to_text_bounds_a_span(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    sel = resolve_selection(doc, items, from_text="please fix the login bug", to_text="I found the bug")
    assert sel.item_nos == [2, 3, 4, 5, 6, 7]


def test_from_after_to_error(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    with pytest.raises(SystemExit):
        resolve_selection(doc, items, from_text="now write tests", to_text="please fix the login bug")


def test_select_bounds_error(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    with pytest.raises(SystemExit):
        resolve_selection(doc, items, item_spec="999")


def test_select_empty_error(basic_session):
    doc = load_rollout(basic_session)
    items = doc.build_items()
    with pytest.raises(SystemExit):
        resolve_selection(doc, items)
