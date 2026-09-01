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


def test_heal_op_via_route(compacted_session):
    fk = webui.route("POST", "/api/fork", {}, {"ref": "0aaaaaaa", "name": "heal-fork"})
    rep = webui.route("POST", "/api/edit", {}, {"fork": fk["id"], "op": "heal", "params": {"count": 2}})
    assert "op=heal" in rep["report"]
    assert rep["tokens_after"] < rep.get("tokens_before", rep["tokens_after"] + 1)


def test_content_endpoint(basic_session):
    c = webui.route("GET", "/api/content", {"ref": ["01234567"], "items": ["1-6"]}, {})
    texts = [i["text"] for i in c["items"]]
    assert any("login bug" in t for t in texts)


# ---------------------------------------------------------------------------
# FastAPI app layer (origin guard, chat endpoint)
#


@pytest.fixture
def client(basic_session, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("CISSOR_API_KEY_ENV", raising=False)
    # Keep the .env fallback in agent._check_api_key from finding the
    # developer's real key when pytest runs from the repo root.
    monkeypatch.chdir(tmp_path)
    return TestClient(webui.make_app(), base_url="http://127.0.0.1")


def test_origin_guard_rejects_foreign_post(client, basic_session):
    r = client.post(
        "/api/fork",
        json={"ref": "01234567"},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    assert "origin" in r.json()["error"]


def test_origin_guard_allows_same_origin_post(client, basic_session):
    r = client.post("/api/fork", json={"ref": "01234567", "name": "t"}, headers={"Origin": "http://127.0.0.1:80"})
    assert r.status_code == 200


def test_host_guard_rejects_rebinding(client, basic_session):
    r = client.get("/api/state", headers={"Host": "evil.example"})
    assert r.status_code == 403


def test_chat_requires_api_key(client, basic_session):
    r = client.post("/api/chat", json={"messages": [{"id": "1", "role": "user", "parts": [{"type": "text", "text": "hi"}]}]})
    assert r.status_code == 400
    assert "no API key" in r.json()["error"]
