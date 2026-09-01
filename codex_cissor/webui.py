from __future__ import annotations

import json
import threading
import webbrowser
from importlib import resources

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .activity import read_events
from .config import load_config, load_manifest
from .edits import (
    apply_and_save,
    op_drop,
    op_extract,
    op_heal,
    op_inject,
    op_replace,
    op_trim_inputs,
    op_trim_outputs,
    op_uncompact,
)
from .rollout import load_rollout
from .selection import resolve_selection
from .sessions import (
    _codex_titles,
    fork_info_for,
    fork_session,
    publish_fork,
    resolve_session,
    session_summaries,
)
from .styles import available_styles
from .summarize import summarize_items
from .validate import validate


def _err(msg: str) -> dict:
    return {"error": msg}


def _selection(doc, items, body: dict):
    sel = body.get("selection") or {}
    return resolve_selection(
        doc,
        items,
        turns=sel.get("turns"),
        item_spec=sel.get("items"),
        from_text=sel.get("from_text"),
        to_text=sel.get("to_text"),
        turn_from_text=sel.get("turn_from_text"),
        turn_to_text=sel.get("turn_to_text"),
        all_items=sel.get("all", False),
    )


def _load_editable_fork(ref: str):
    path = resolve_session(ref)
    info = fork_info_for(path)
    if not info:
        raise SystemExit(
            f"{path.name} is not a registered fork — the web UI never edits canonical sessions; fork it first"
        )
    doc = load_rollout(path)
    return doc, info


def _item_row(it) -> dict:
    return {
        "no": it.item_no,
        "turn": it.turn_no,
        "type": it.type,
        "role": it.role,
        "name": it.name,
        "tokens": it.tokens,
        "preview": it.preview(160),
        "is_call": it.is_call,
        "is_call_output": it.is_call_output,
    }


def api_state() -> dict:
    cfg = load_config()
    manifest = load_manifest()
    forks = []
    for fid, e in manifest.get("forks", {}).items():
        forks.append(
            {
                "id": fid,
                "name": e.get("name", ""),
                "channel": e.get("channel", ""),
                "source_id": e.get("source_id", ""),
                "parent_fork": e.get("parent_fork"),
                "chain": e.get("chain", []),
                "status": e.get("status", "draft"),
                "forked_at": e.get("forked_at", ""),
                "ops": e.get("ops", []),
                "published_path": e.get("published_path"),
            }
        )
    forks.sort(key=lambda f: f["forked_at"], reverse=True)
    return {
        "sessions": session_summaries(limit=100),
        "forks": forks,
        "config": {
            "model": cfg.get("model"),
            "encoding": cfg.get("encoding"),
            "context_window_tokens": cfg.get("context_window_tokens"),
        },
        "styles": sorted(available_styles().keys()),
    }


def api_doc(ref: str, scope: str = "auto") -> dict:
    path = resolve_session(ref)
    doc = load_rollout(path)
    cfg = load_config()
    items = doc.build_items(cfg["encoding"], scope=scope)
    fork_info = fork_info_for(path)
    out = {
        "ref": ref,
        "session_id": doc.session_id,
        "file": path.name,
        "cwd": (doc.meta or {}).get("cwd", ""),
        "scope": scope,
        "compacted": len(doc.compacted_records),
        "items": [_item_row(it) for it in items],
        "total_tokens": sum(it.tokens for it in items),
        "real_usage": doc.real_usage(),
        "fork": None,
    }
    win = int(cfg.get("context_window_tokens") or 0)
    if win:
        out["window"] = {"limit": win, "pct": out["total_tokens"] * 100 // win}
    if fork_info:
        manifest = load_manifest()
        entry = manifest.get("forks", {}).get(fork_info["fork_id"], {})
        src_hashes = None
        if entry.get("source_id"):
            try:
                src_path = resolve_session(entry["source_id"])
                src_doc = load_rollout(src_path)
                src_items = src_doc.build_items(cfg["encoding"], scope="full")
                src_hashes = {it.item_no: it.preview(160) for it in src_items}
            except Exception:
                src_hashes = None
        fork_item_nos = {it.item_no for it in items}
        changed = []
        if src_hashes is not None:
            src_by_no = src_hashes
            cur_by_no = {it.item_no: it.preview(160) for it in items}
            src_max = max(src_by_no) if src_by_no else 0
            for no in sorted(fork_item_nos):
                if no > src_max or src_by_no.get(no) != cur_by_no.get(no):
                    changed.append(no)
        out["fork"] = {
            "id": fork_info["fork_id"],
            "fork_id": fork_info["fork_id"],
            "name": entry.get("name", ""),
            "channel": entry.get("channel", ""),
            "source_id": entry.get("source_id", ""),
            "parent_fork": entry.get("parent_fork"),
            "chain": entry.get("chain", []),
            "status": entry.get("status", "draft"),
            "forked_at": entry.get("forked_at", ""),
            "published_path": entry.get("published_path"),
            "ops": entry.get("ops", []),
            "changed_items": changed,
        }
    title = (out["fork"].get("name") if out["fork"] else "") or _codex_titles().get(doc.session_id, "")
    out["title"] = title
    return out


def api_content(ref: str, item_spec: str, max_chars: int = 20000) -> dict:
    path = resolve_session(ref)
    doc = load_rollout(path)
    cfg = load_config()
    items = doc.build_items(cfg["encoding"], scope="full")
    nos = set()
    for part in item_spec.split(","):
        part = part.strip()
        if "-" in part:
            a, _, b = part.partition("-")
            nos.update(range(int(a), int(b) + 1))
        elif part:
            nos.add(int(part))
    out = []
    for it in items:
        if it.item_no in nos:
            text = it.text if hasattr(it, "text") else it.preview(100000)
            if max_chars and len(text) > max_chars:
                text = text[:max_chars] + f"\n[... {len(text) - max_chars} more chars]"
            out.append(
                {
                    "no": it.item_no,
                    "turn": it.turn_no,
                    "type": it.type,
                    "role": it.role,
                    "name": it.name,
                    "tokens": it.tokens,
                    "text": text,
                }
            )
    return {"items": out}


def api_fork(body: dict) -> dict:
    path = resolve_session(body.get("ref", ""))
    return fork_session(
        path,
        name=body.get("name") or None,
        suffix=body.get("suffix") or None,
        channel=body.get("channel") or None,
        flatten=bool(body.get("flatten")),
        from_compaction=body.get("from_compaction"),
        archive=body.get("archive"),
    )


def api_edit(body: dict) -> dict:
    ref = body.get("fork") or ""
    doc, info = _load_editable_fork(ref)
    cfg = load_config()
    scope = body.get("scope", "auto")
    op = body.get("op", "")
    params = body.get("params") or {}
    sel_body = dict(body)
    sel_body["selection"] = body.get("selection") or {}
    if op == "inject":
        text = params.get("text") or ""
        if not text.strip():
            raise SystemExit("inject requires text")
        report = op_inject(doc, text, role=params.get("role", "user"), label=params.get("label", "injected_context"), scope=scope)
    elif op == "uncompact":
        report = op_uncompact(doc, which=params.get("which", "last"), scope=scope)
    elif op == "heal":
        report = op_heal(
            doc,
            before_compact=int(params.get("compact") or 0),
            count=int(params.get("count") or 10),
            force=bool(params.get("force")),
        )
    else:
        items = doc.build_items(cfg["encoding"], scope=scope)
        sel = _selection(doc, items, sel_body)
        ordered = sel.ordered_items(items)
        if not ordered and op != "replace":
            raise SystemExit("empty selection")
        if op == "drop":
            report = op_drop(doc, ordered, scope=scope)
        elif op == "trim-outputs":
            keep = int(params.get("keep_chars", 400))
            min_tok = int(params.get("min_tokens") or 0)
            if min_tok:
                ordered = [it for it in ordered if it.tokens >= min_tok]
            report = op_trim_outputs(doc, ordered, keep_chars=keep, scope=scope)
        elif op == "trim-inputs":
            keep = int(params.get("keep_chars", 400))
            min_tok = int(params.get("min_tokens") or 0)
            if min_tok:
                ordered = [it for it in ordered if it.tokens >= min_tok]
            report = op_trim_inputs(doc, ordered, keep_chars=keep, scope=scope)
        elif op == "replace":
            summary = params.get("summary_text") or ""
            style = params.get("style") or "index"
            if not summary.strip():
                summary = summarize_items(cfg, cfg["model"], style, ordered, cfg["encoding"])
            else:
                style = params.get("style") or "custom"
            report = op_replace(doc, ordered, summary, style=style, scope=scope)
        elif op == "evict":
            out = params.get("out") or "evicted-span.md"
            from pathlib import Path as _P

            span_tokens = sum(it.tokens for it in ordered)
            scope_tokens = sum(it.tokens for it in items) or 1
            if not params.get("force") and (span_tokens > 150_000 or span_tokens > 0.6 * scope_tokens):
                raise SystemExit("eviction looks over-broad (>60% of scope or >150k tokens); pass force=true to proceed")
            summary = ""
            if params.get("with_summary"):
                summary = summarize_items(cfg, cfg["model"], params.get("style") or "key-points", ordered, cfg["encoding"])
            report = op_extract(doc, ordered, _P(out), fmt="md", evict=True, summary=summary, force=True, scope=scope)
        else:
            raise SystemExit(f"unknown op: {op!r}")
    apply_and_save(doc, report, session_ref=str(doc.path))
    return {"report": report.summary(), "tokens_after": report.tokens_after}


def api_publish(body: dict) -> dict:
    ref = body.get("fork") or ""
    path = resolve_session(ref)
    info = fork_info_for(path)
    if not info:
        raise SystemExit("not a registered fork")
    return publish_fork(path, republish=bool(body.get("republish")))


def api_validate(ref: str) -> dict:
    path = resolve_session(ref)
    doc = load_rollout(path)
    issues = [i.__dict__ for i in validate(doc)]
    return {"session": doc.session_id, "issues": issues}


def api_index_state(ref: str) -> dict:
    from .context_index import index_state

    return index_state(ref)


def api_index_generate(body: dict) -> dict:
    from .context_index import build_index

    return build_index(body.get("ref", ""), focus=body.get("focus") or "")


def api_log(limit: int = 60) -> dict:
    return {"events": read_events(limit=limit)}


def route(method: str, path: str, query: dict, body: dict):
    if method == "GET":
        if path == "/api/state":
            return api_state()
        if path == "/api/doc":
            return api_doc(query.get("ref", [""])[0], query.get("scope", ["auto"])[0])
        if path == "/api/content":
            return api_content(query.get("ref", [""])[0], query.get("items", [""])[0], int(query.get("max_chars", ["20000"])[0]))
        if path == "/api/validate":
            return api_validate(query.get("ref", [""])[0])
        if path == "/api/index":
            return api_index_state(query.get("ref", [""])[0])
        if path == "/api/log":
            return api_log(int(query.get("limit", ["60"])[0]))
    elif method == "POST":
        if path == "/api/fork":
            return api_fork(body)
        if path == "/api/edit":
            return api_edit(body)
        if path == "/api/publish":
            return api_publish(body)
        if path == "/api/index/generate":
            return api_index_generate(body)
    raise SystemExit(f"no route: {method} {path}")


# ---------------------------------------------------------------------------
# FastAPI app (serves the same route() layer plus the streaming agent chat)
#

def _err_response(status: int, msg: str) -> JSONResponse:
    return JSONResponse(status_code=status, content=_err(msg), headers={"Cache-Control": "no-store"})


def make_app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def csrf_guard(request: Request, call_next):
        # Localhost hardening: DNS-rebinding protection (Host must be
        # loopback) and cross-site request forgery protection (Origin on
        # state-changing requests must be our own origin).
        loopback = {"127.0.0.1", "localhost", "::1"}
        url_host = request.url.hostname or ""
        port = request.url.port or (443 if request.url.scheme == "https" else 80)
        if url_host not in loopback:
            return _err_response(403, f"host not allowed: {url_host}")
        origin = request.headers.get("origin")
        if origin and request.method != "GET":
            if origin.rstrip("/") not in {
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
            }:
                return _err_response(403, f"origin not allowed: {origin}")
        try:
            return await call_next(request)
        except SystemExit as e:
            return _err_response(400, e.code if isinstance(e.code, str) else "bad request")
        except Exception as e:
            return _err_response(500, f"{type(e).__name__}: {e}")

    async def _body(request: Request) -> dict:
        try:
            return await request.json()
        except Exception:
            return {}

    @app.get("/api/state")
    def _state():
        return JSONResponse(api_state(), headers={"Cache-Control": "no-store"})

    @app.get("/api/doc")
    def _doc(ref: str = "", scope: str = "auto"):
        return JSONResponse(api_doc(ref, scope), headers={"Cache-Control": "no-store"})

    @app.get("/api/content")
    def _content(ref: str = "", items: str = "", max_chars: int = 20000):
        return JSONResponse(api_content(ref, items, max_chars), headers={"Cache-Control": "no-store"})

    @app.get("/api/validate")
    def _validate(ref: str = ""):
        return JSONResponse(api_validate(ref), headers={"Cache-Control": "no-store"})

    @app.get("/api/index")
    def _index_state(ref: str = ""):
        return JSONResponse(api_index_state(ref), headers={"Cache-Control": "no-store"})

    @app.post("/api/index/generate")
    async def _index_generate(request: Request):
        import asyncio

        body = await _body(request)
        # model call can take a while; keep the event loop free
        return JSONResponse(
            await asyncio.to_thread(api_index_generate, body),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/log")
    def _log(limit: int = 60):
        return JSONResponse(api_log(limit), headers={"Cache-Control": "no-store"})

    @app.post("/api/fork")
    async def _fork(request: Request):
        return api_fork(await _body(request))

    @app.post("/api/edit")
    async def _edit(request: Request):
        return api_edit(await _body(request))

    @app.post("/api/publish")
    async def _publish(request: Request):
        return api_publish(await _body(request))

    @app.post("/api/chat")
    async def _chat(request: Request):
        from ai.ui.ai_sdk import UI_MESSAGE_STREAM_HEADERS

        from . import agent as agent_mod

        body = await _body(request)
        try:
            cfg = load_config()
            agent_mod._check_api_key(cfg)
        except RuntimeError as e:
            return _err_response(400, str(e))
        headers = dict(UI_MESSAGE_STREAM_HEADERS)
        headers["Cache-Control"] = "no-store"
        headers["X-Accel-Buffering"] = "no"

        async def gen():
            try:
                async for sse in agent_mod.chat_stream(body):
                    yield sse
            except Exception as e:
                yield f"data: {json.dumps({'type': 'error', 'errorText': f'{type(e).__name__}: {e}'})}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream", headers=headers)

    @app.get("/")
    def _index():
        try:
            html = (resources.files("codex_cissor") / "webui_dist" / "index.html").read_bytes()
            return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})
        except Exception:
            return _err_response(500, "web UI assets missing — run: cd web && npm run build")

    @app.get("/assets/{name}")
    def _asset(name: str):
        base = resources.files("codex_cissor") / "webui_dist" / "assets" / name
        ctype = "application/javascript" if name.endswith(".js") else "text/css" if name.endswith(".css") else "application/octet-stream"
        try:
            return Response(base.read_bytes(), media_type=ctype, headers={"Cache-Control": "no-store"})
        except Exception:
            return _err_response(404, "asset not found")

    return app


def serve(host: str = "127.0.0.1", port: int = 8766, open_browser: bool = True) -> None:
    import uvicorn

    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/"
    print(f"cissor ui: {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    uvicorn.run(make_app(), host=host, port=port, log_level="warning")
