from __future__ import annotations

_encoding_cache: dict[str, object] = {}
_fallback = False

try:
    import tiktoken as _tiktoken
except ImportError:
    _tiktoken = None
    _fallback = True


def _get_encoding(name: str):
    if name in _encoding_cache:
        return _encoding_cache[name]
    if _tiktoken is None:
        enc = None
    else:
        try:
            enc = _tiktoken.get_encoding(name)
        except Exception:
            enc = None
    _encoding_cache[name] = enc
    return enc


def model_encoding(model: str | None, default: str = "o200k_base") -> str:
    name = (model or "").lower()
    if name.startswith(("gpt-4-turbo", "gpt-4-", "gpt-3.5")) and not name.startswith("gpt-4o"):
        return "cl100k_base"
    if name.startswith(("gpt-4o", "o1", "o3", "o4", "gpt-5", "codex")):
        return "o200k_base"
    return default


def count_text(text: str, encoding_name: str = "o200k_base") -> int:
    if not text:
        return 0
    enc = _get_encoding(encoding_name)
    if enc is None:
        return max(1, len(text) // 4)
    try:
        return len(enc.encode(text, disallowed_special=()))
    except Exception:
        return max(1, len(text) // 4)


def tokenizer_available() -> bool:
    return not _fallback
