from __future__ import annotations

import pytest

from codex_cissor import webui


def test_state_lists_sessions(basic_session):
    state = webui.route("GET", "/api/state", {}, {})
    assert len(state["sessions"]) == 1
    assert state["sessions"][0]["id"].startswith("01234567")
    assert state["forks"] == []
    assert state["config"]["encoding"]


def test_fork_edit_doc_publish_flow(basic_session):
    fk = webui.route("POST", "/api/fork", {}, {"ref": "01234567", "name": "web-ui-fork"})
    fid = fk["id"]
    assert fk["status"] == "draft"

    rep = webui.route(
        "POST",
        "/api/edit",
        {},
        {"fork": fid, "op": "inject", "params": {"text": "web ui smoke", "label": "web_test"}},
    )
    assert "op=inject" in rep["report"]

    doc = webui.route("GET", "/api/doc", {"ref": [fid]}, {})
    assert doc["fork"] is not None
    assert doc["fork"]["name"] == "web-ui-fork"
    assert doc["fork"]["status"] == "draft"
    assert doc["fork"]["changed_items"], "injected item should be marked changed vs source"
    assert doc["items"][-1]["preview"].find("web ui smoke") != -1

    v = webui.route("GET", "/api/validate", {"ref": [fid]}, {})
    assert all(i["severity"] != "error" for i in v["issues"])

    pub = webui.route("POST", "/api/publish", {}, {"fork": fid})
    assert pub["id"] == fid
    assert "sessions" in pub["path"].replace("\\", "/")

    doc2 = webui.route("GET", "/api/doc", {"ref": [fid]}, {})
    assert doc2["fork"]["status"] == "published"


def test_edit_refuses_canonical_session(basic_session):
    with pytest.raises(SystemExit):
        webui.route("POST", "/api/edit", {}, {"fork": "01234567", "op": "drop", "selection": {"items": "3"}})


def test_content_endpoint(basic_session):
    c = webui.route("GET", "/api/content", {"ref": ["01234567"], "items": ["1-6"]}, {})
    texts = [i["text"] for i in c["items"]]
    assert any("login bug" in t for t in texts)
