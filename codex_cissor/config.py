from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_CONFIG: dict = {
    "model": "z-ai/glm-5.3-flash",
    "api_base": "https://openrouter.ai/api/v1",
    "api_key_env": "OPENROUTER_API_KEY",
    "encoding": "o200k_base",
    "chunk_tokens": 48000,
    "ask_max_input_tokens": 120000,
    "context_window_tokens": 0,
    # conversation-index generation (the web UI's cached per-turn index)
    "index_model": "z-ai/glm-5.3-flash",
    "index_api_base": "https://openrouter.ai/api/v1",
    "index_api_key_env": "OPENROUTER_API_KEY",
    "index_max_input_tokens": 700000,
    "index_item_char_cap": 4000,
}


def state_dir() -> Path:
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    return codex_home / "cxcm"


def config_path() -> Path:
    return state_dir() / "config.toml"


def manifest_path() -> Path:
    return state_dir() / "manifest.json"


def _parse_toml(text: str) -> dict:
    try:
        import tomllib

        return tomllib.loads(text)
    except ModuleNotFoundError:
        pass
    data: dict = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip('"').strip("'")
        if val.lower() in ("true", "false"):
            data[key.strip()] = val.lower() == "true"
        elif val.isdigit():
            data[key.strip()] = int(val)
        else:
            data[key.strip()] = val
    return data


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    p = config_path()
    if p.exists():
        try:
            cfg.update(_parse_toml(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    for key in cfg:
        env_val = os.environ.get(f"CISSOR_{key.upper()}")
        if env_val is not None:
            if isinstance(cfg[key], int):
                cfg[key] = int(env_val)
            else:
                cfg[key] = env_val
    return cfg


def save_config(updates: dict) -> Path:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    cfg.update(updates)
    lines = [
        "# cxcm configuration",
        "# model: any OpenRouter model id (e.g. deepseek/deepseek-v4-flash-0731, z-ai/glm-5.3-flash)",
        "# api_base: OpenAI-compatible endpoint",
        "# api_key_env: env var holding the API key (default OPENROUTER_API_KEY)",
        "# encoding: tiktoken encoding for token estimates (o200k_base | cl100k_base)",
        "# chunk_tokens: max tokens per summarization chunk before map-reduce kicks in",
        "",
    ]
    for key, val in cfg.items():
        lines.append(f'{key} = "{val}"')
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def load_manifest() -> dict:
    p = manifest_path()
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    return {"forks": {}}


def save_manifest(manifest: dict) -> Path:
    p = manifest_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return p
