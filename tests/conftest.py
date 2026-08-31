from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_cissor.rollout import load_rollout  # noqa: E402

TS = "2026-08-30T10:00:00.000Z"
SESSION_ID = "01234567-89ab-cdef-0123-456789abcdef"


def meta_record(sid=SESSION_ID):
    return {
        "timestamp": TS,
        "type": "session_meta",
        "payload": {
            "session_id": sid,
            "id": sid,
            "timestamp": TS,
            "cwd": "C:\\tmp\\proj",
            "originator": "codex_cli_rs",
            "cli_version": "0.147.0",
            "model_provider": "openai",
        },
    }


def msg(role, text, ts=TS):
    ctype = "output_text" if role == "assistant" else "input_text"
    return {"timestamp": ts, "type": "response_item", "payload": {"type": "message", "role": role, "content": [{"type": ctype, "text": text}]}}


def reasoning(text, ts=TS):
    return {"timestamp": ts, "type": "response_item", "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": text}]}}


def fcall(name, args_json, call_id, ts=TS):
    return {"timestamp": ts, "type": "response_item", "payload": {"type": "function_call", "name": name, "arguments": args_json, "call_id": call_id}}


def fcall_out(call_id, output, ts=TS):
    return {"timestamp": ts, "type": "response_item", "payload": {"type": "function_call_output", "call_id": call_id, "output": output}}


def ccall(name, inp, call_id, ts=TS):
    return {"timestamp": ts, "type": "response_item", "payload": {"type": "custom_tool_call", "name": name, "input": inp, "call_id": call_id}}


def ccall_out(call_id, output, ts=TS):
    return {"timestamp": ts, "type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": call_id, "output": output}}


def token_count_event(input_tokens=5000, output_tokens=100, ts=TS):
    return {
        "timestamp": ts,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {"input_tokens": input_tokens, "cached_input_tokens": 0, "output_tokens": output_tokens, "total_tokens": input_tokens + output_tokens},
                "last_token_usage": {"input_tokens": input_tokens, "cached_input_tokens": 0, "output_tokens": output_tokens},
            },
        },
    }


def compacted(summary_text, replacement_history, ts=TS):
    return {
        "timestamp": ts,
        "type": "compacted",
        "payload": {
            "message": summary_text,
            "replacement_history": replacement_history,
        },
    }


def turn_context(ts=TS):
    return {
        "timestamp": ts,
        "type": "turn_context",
        "payload": {"cwd": "C:\\tmp\\proj", "model": "gpt-5.1-codex", "effort": "medium", "current_date": "2026-08-30"},
    }


def write_rollout(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
    return path


def basic_records():
    return [
        meta_record(),
        turn_context(),
        msg("user", "<environment_context>\nenv stuff\n</environment_context>"),
        msg("user", "please fix the login bug"),
        reasoning("user wants login fixed"),
        fcall("shell", '{"cmd": ["rg", "login"]}', "call_aaa"),
        fcall_out("call_aaa", "src/auth.py:10: def login()..."),
        reasoning("found it, patching"),
        msg("assistant", "I found the bug in src/auth.py and will patch it."),
        msg("assistant", "Fixed the login bug â€” null check was missing."),
        msg("user", "thanks, now write tests"),
        fcall("apply_patch", '{"patch": "*** Begin Patch"}', "call_bbb"),
        fcall_out("call_bbb", "patch applied"),
        msg("assistant", "Tests written and passing."),
        token_count_event(input_tokens=42000, output_tokens=800),
    ]


@pytest.fixture
def codex_home(tmp_path, monkeypatch):
    home = tmp_path / "codex-home"
    (home / "sessions").mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


@pytest.fixture
def basic_session(codex_home):
    p = codex_home / "sessions" / "2026" / "08" / "30" / f"rollout-2026-08-30T10-00-00-{SESSION_ID}.jsonl"
    write_rollout(p, basic_records())
    return p


@pytest.fixture
def compacted_session(codex_home):
    sid = "0aaaaaaa-0000-0000-0000-000000000001"
    records = [
        meta_record(sid),
        turn_context(),
        msg("user", "old request one"),
        fcall("shell", '{"cmd": ["ls"]}', "call_old1"),
        fcall_out("call_old1", "file1\nfile2"),
        msg("assistant", "did old thing one"),
        msg("user", "old request two"),
        msg("assistant", "did old thing two"),
        compacted(
            "",
            [
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<user_instructions>\nsummary of turns 1-2: user asked for old things one and two, both done"}]},
            ],
        ),
        msg("user", "new request after compaction"),
        reasoning("compacted context, continue"),
        ccall("exec", 'const r = await tools.exec_command({cmd: "pytest"})', "call_new1"),
        ccall_out("call_new1", "2 passed"),
        msg("assistant", "Tests pass after compaction."),
        token_count_event(input_tokens=12000, output_tokens=200),
    ]
    p = codex_home / "sessions" / "2026" / "08" / "30" / f"rollout-2026-08-30T11-00-00-{sid}.jsonl"
    write_rollout(p, records)
    return p


def read_doc(path):
    return load_rollout(path)
