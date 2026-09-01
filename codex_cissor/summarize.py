from __future__ import annotations

import os
import time

import requests

from .rollout import Item
from .styles import get_style_prompt
from .tokens import count_text

RETRY_STATUSES = {429, 500, 502, 503, 504}


class SummarizeError(Exception):
    pass


def _api_key(cfg: dict) -> str:
    env_name = cfg.get("api_key_env", "OPENROUTER_API_KEY")
    key = os.environ.get(env_name, "")
    if not key:
        raise SummarizeError(
            f"no API key: set the {env_name} environment variable "
            f"(or point api_key_env in cissor config at another env var)"
        )
    return key


def chat(cfg: dict, model: str, messages: list[dict], max_retries: int = 3, *, api_base: str | None = None, api_key: str | None = None) -> str:
    base = (api_base or cfg.get("api_base", "https://openrouter.ai/api/v1")).rstrip("/")
    headers = {
        "Authorization": f"Bearer {api_key if api_key is not None else _api_key(cfg)}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/Ngenome/codex-cissor",
        "X-Title": "codex-cissor",
    }
    body = {"model": model, "messages": messages, "temperature": 0.2}
    last_err = ""
    for attempt in range(max_retries):
        try:
            resp = requests.post(f"{base}/chat/completions", headers=headers, json=body, timeout=180)
        except requests.RequestException as e:
            last_err = f"request failed: {e}"
            time.sleep(2 ** attempt)
            continue
        if resp.status_code == 200:
            data = resp.json()
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError):
                raise SummarizeError(f"unexpected response shape: {data}")
            if not content:
                raise SummarizeError("model returned empty content")
            return content
        if resp.status_code in RETRY_STATUSES and attempt < max_retries - 1:
            last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            time.sleep(2 ** attempt)
            continue
        raise SummarizeError(f"HTTP {resp.status_code}: {resp.text[:500]}")
    raise SummarizeError(last_err or "failed after retries")


def _render_item(it: Item) -> str:
    t = it.type
    if t == "message":
        role = it.role or "?"
        return f"[item {it.item_no} | turn {it.turn_no} | {role}]\n{it.text}"
    if t == "reasoning":
        return f"[item {it.item_no} | turn {it.turn_no} | reasoning]\n{it.text or '(no summary text)'}"
    if t.endswith("_call"):
        return f"[item {it.item_no} | turn {it.turn_no} | tool call: {it.name}]\n{it.text}"
    if t.endswith("_call_output"):
        return f"[item {it.item_no} | turn {it.turn_no} | tool output]\n{it.text}"
    return f"[item {it.item_no} | turn {it.turn_no} | {t}]\n{it.text}"


def _transcript(items: list[Item]) -> str:
    return "\n\n".join(_render_item(it) for it in items)


def _goal_context(items: list[Item]) -> str:
    for it in items:
        if it.type == "message" and it.role == "user" and not it.text.startswith("<"):
            return it.text[:1500]
    return "(unknown)"


def _chunk_by_tokens(items: list[Item], chunk_tokens: int) -> list[list[Item]]:
    chunks: list[list[Item]] = []
    cur: list[Item] = []
    cur_tokens = 0
    for it in items:
        if cur and cur_tokens + it.tokens > chunk_tokens:
            chunks.append(cur)
            cur = []
            cur_tokens = 0
        cur.append(it)
        cur_tokens += it.tokens
    if cur:
        chunks.append(cur)
    return chunks


def summarize_items(
    cfg: dict,
    model: str,
    style: str,
    items: list[Item],
    encoding_name: str = "o200k_base",
    style_prompt: str | None = None,
) -> str:
    total = sum(it.tokens for it in items)
    chunk_tokens = int(cfg.get("chunk_tokens", 48000))
    goal = _goal_context(items)
    prompt_text = style_prompt or get_style_prompt(style)

    if total <= chunk_tokens:
        messages = [
            {
                "role": "system",
                "content": (
                    "You summarize fragments of a coding-agent (Codex) conversation so the agent can later "
                    "continue working with less context. The original conversation will NOT be available — "
                    "your summary must carry everything needed to continue.\n\n"
                    f"Original first user request (for orientation):\n{goal}"
                ),
            },
            {"role": "user", "content": f"{prompt_text}\n\n--- CONVERSATION FRAGMENT ---\n\n{_transcript(items)}"},
        ]
        return chat(cfg, model, messages)

    chunk_notes: list[str] = []
    chunks = _chunk_by_tokens(items, chunk_tokens)
    for i, chunk in enumerate(chunks, 1):
        messages = [
            {"role": "system", "content": "You summarize fragments of a coding-agent (Codex) conversation. Be dense and factual."},
            {
                "role": "user",
                "content": (
                    f"{get_style_prompt('key-points')}\n\nThis is chunk {i} of {len(chunks)} of a longer conversation. "
                    f"Original first user request (for orientation):\n{goal}\n\n"
                    f"--- FRAGMENT {i}/{len(chunks)} ---\n\n{_transcript(chunk)}"
                ),
            },
        ]
        chunk_notes.append(f"## Chunk {i}/{len(chunks)} (items {chunk[0].item_no}-{chunk[-1].item_no})\n\n{chat(cfg, model, messages)}")

    messages = [
        {
            "role": "system",
            "content": (
                "You summarize a coding-agent (Codex) conversation from sequential chunk summaries. "
                "The original conversation will NOT be available — your summary must carry everything needed to continue.\n\n"
                f"Original first user request (for orientation):\n{goal}"
            ),
        },
        {
            "role": "user",
            "content": (
                f"{prompt_text}\n\nThe conversation was long, so it was summarized in sequential chunks. "
                f"Merge them into one {style} that preserves all important details and their order.\n\n"
                "--- CHUNK SUMMARIES ---\n\n" + "\n\n".join(chunk_notes)
            ),
        },
    ]
    return chat(cfg, model, messages)


def estimate_tokens(items: list[Item], encoding_name: str = "o200k_base") -> int:
    return sum(count_text(it.text, encoding_name) for it in items)
