from __future__ import annotations

import os
import re
from pathlib import Path

from .config import state_dir

BUILTIN_STYLES: dict[str, str] = {
    "chronicle": """Produce a detailed chronological prose account of this coding-agent conversation fragment.
Cover, in order: what the user asked for, what the agent did at each step (commands run, files read or edited,
tools invoked with key arguments), what results or errors occurred, decisions made and why, and anything left
unfinished or worth remembering. Preserve exact file paths, commands, identifiers, and URLs where they matter.
Write flowing prose, past tense, no fluff, no preamble.""",
    "index": """Produce a structured event index of this coding-agent conversation fragment.
List one entry per contiguous run of items forming a topic or task phase, in this exact shape:

- Items A-B (turn T): <short event title> — <one-sentence factual description>

Use the item/turn numbers shown in the fragment. Cover every phase in order, including actions, corrections,
decisions, failures, and unresolved boundaries. End with a short list of important artifacts
(files created/modified, key decisions, open questions). Do not turn the index into a second full chronicle.""",
    "short": """Summarize this coding-agent conversation fragment in 3-5 sentences. Capture the user's goal,
what was done, the final outcome, and anything important left open. No preamble, no bullet points.""",
    "key-points": """Extract the key points of this coding-agent conversation fragment as a bullet list.
Include only: user goals and constraints, decisions made, important facts learned, files/commands/artifacts
created or changed, and open TODOs or unresolved errors. One bullet each, terse, information-dense.""",
    "export-chronicle": """Write a conversation chronicle segment for this coding-agent conversation fragment,
following this structure:

# Conversation chronicle: <short descriptive title>

<chronological episode headings and prose>

### Event index

- Items A-B (turn T): <short event title> — <one-sentence factual description>

## State at the end of the conversation

### Current objective
### Active decisions
### Unfinished work
### Unresolved questions
### Immediate next actions

Rules: strict chronological prose narrating what actually happened; preserve exact file paths, commands,
identifiers, decisions, corrections, failures, and open questions; use the item/turn numbers from the fragment
in the event index; do not invent significance, names, or turn numbers; end the state section with only facts
already present in the fragment.""",
}

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9_-]")


def styles_dir() -> Path:
    return state_dir() / "styles"


def style_file(name: str) -> Path:
    safe = _SAFE_NAME.sub("-", name).strip("-") or "style"
    return styles_dir() / f"{safe}.md"


def available_styles() -> dict[str, str]:
    out: dict[str, str] = {}
    for name in BUILTIN_STYLES:
        p = style_file(name)
        out[name] = "file" if p.exists() else "builtin"
    d = styles_dir()
    if d.exists():
        for p in sorted(d.glob("*.md")):
            base = p.stem
            if base not in out:
                out[base] = "custom"
    return out


def materialize(name: str) -> Path | None:
    if name not in BUILTIN_STYLES:
        return None
    p = style_file(name)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(BUILTIN_STYLES[name], encoding="utf-8")
    return p


def get_style_prompt(name: str) -> str:
    p = style_file(name)
    if p.exists():
        try:
            text = p.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
    if name in BUILTIN_STYLES:
        return BUILTIN_STYLES[name]
    raise SystemExit(
        f"unknown style {name!r}; available: {', '.join(available_styles())} "
        f"(create {style_file(name)} to add a custom one)"
    )


def reset_style(name: str) -> Path | None:
    if name not in BUILTIN_STYLES:
        p = style_file(name)
        if p.exists():
            p.unlink()
            return p
        return None
    p = style_file(name)
    if p.exists():
        p.unlink()
    return materialize(name)
