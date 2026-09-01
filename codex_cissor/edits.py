from __future__ import annotations

import copy
import json
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .rollout import Item, Record, Rollout, atomic_write, stamped_record
from .sessions import log_op
from .validate import validate


def compress_ranges(nums: list[int]) -> str:
    if not nums:
        return "none"
    out: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        out.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = n
    out.append(str(start) if start == prev else f"{start}-{prev}")
    return ",".join(out)


@dataclass
class EditReport:
    op: str
    path: Path
    items_affected: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    tokens_before: int = 0
    tokens_after: int = 0
    issues: list[str] = field(default_factory=list)
    pre_errors: list[str] = field(default_factory=list)

    def note(self, msg: str) -> None:
        self.notes.append(msg)

    def summary(self) -> str:
        lines = [
            f"op={self.op} file={self.path.name}",
            f"items affected: {compress_ranges(self.items_affected)} ({len(self.items_affected)} items)",
            f"effective tokens: {self.tokens_before} -> {self.tokens_after} (saved {self.tokens_before - self.tokens_after})",
        ]
        lines += [f"note: {n}" for n in self.notes]
        lines += [f"issue: {i}" for i in self.issues]
        return "\n".join(lines)


def _pair_maps(items: list[Item]) -> tuple[dict[str, Item], dict[str, Item]]:
    calls: dict[str, Item] = {}
    outputs: dict[str, Item] = {}
    for it in items:
        if it.is_call:
            calls[it.call_id] = it
        elif it.is_call_output:
            outputs[it.call_id] = it
    return calls, outputs


def _reasoning_runs_attached_to(items: list[Item], target_nos: set[int]) -> set[int]:
    extra: set[int] = set()
    for i, it in enumerate(items):
        if it.item_no not in target_nos:
            continue
        if not (it.is_call or it.is_call_output):
            continue
        j = i - 1
        while j >= 0 and items[j].type == "reasoning" and items[j].item_no not in target_nos:
            extra.add(items[j].item_no)
            j -= 1
    return extra


def _pre_orphans(items: list[Item]) -> tuple[set[str], set[str]]:
    calls, outputs = _pair_maps(items)
    return (
        {cid for cid in calls if cid not in outputs},
        {cid for cid in outputs if cid not in calls},
    )


def _check_replayable(
    items: list[Item],
    adds_user_message: bool = False,
    ignore_calls: set[str] = frozenset(),
    ignore_outputs: set[str] = frozenset(),
) -> list[str]:
    errs: list[str] = []
    calls, outputs = _pair_maps(items)
    for cid, call in calls.items():
        if cid in ignore_calls:
            continue
        if cid not in outputs:
            errs.append(f"selection would orphan call item {call.item_no} ({call.name or call.type}): no output would remain")
    for cid, out in outputs.items():
        if cid in ignore_outputs:
            continue
        if cid not in calls:
            errs.append(f"selection would orphan output item {out.item_no}: its call would not remain")
    if not adds_user_message and not any(it.type == "message" and it.role == "user" for it in items):
        errs.append("selection would remove every user message from effective context")
    return errs


def _expand_pairs(items: list[Item], selected_nos: set[int], report: EditReport | None) -> set[int]:
    calls, outputs = _pair_maps(items)
    expand: set[int] = set()
    for it in items:
        if it.item_no not in selected_nos:
            continue
        if it.is_call and it.call_id in outputs and outputs[it.call_id].item_no not in selected_nos:
            expand.add(outputs[it.call_id].item_no)
            if report:
                report.note(f"including paired output item {outputs[it.call_id].item_no} of call item {it.item_no}")
        if it.is_call_output and it.call_id in calls and calls[it.call_id].item_no not in selected_nos:
            expand.add(calls[it.call_id].item_no)
            if report:
                report.note(f"including paired call item {calls[it.call_id].item_no} of output item {it.item_no}")
    return selected_nos | expand


def _with_reasoning(items: list[Item], nos: set[int], report: EditReport | None) -> set[int]:
    extra = _reasoning_runs_attached_to(items, nos)
    if extra and report:
        for n in sorted(extra):
            report.note(f"including reasoning item {n} attached to selected call/output")
    return nos | extra


def _remove_items(doc: Rollout, selected: list[Item], report: EditReport) -> None:
    record_idxs = {it.record_idx for it in selected if it.record_idx is not None}
    compact_mutations: dict[int, set[int]] = {}
    for it in selected:
        if it.compact_idx is not None:
            if it.repl_idx is not None and it.repl_idx >= 0:
                compact_mutations.setdefault(it.compact_idx, set()).add(it.repl_idx)
            else:
                rec = doc.records[it.compact_idx]
                rec.raw["payload"]["message"] = ""
                report.note(f"cleared compacted summary message at line {it.compact_idx + 1}")

    for crec_idx, repl_set in compact_mutations.items():
        rec = doc.records[crec_idx]
        repl = rec.raw["payload"].get("replacement_history") or []
        rec.raw["payload"]["replacement_history"] = [e for j, e in enumerate(repl) if j not in repl_set]
        report.note(f"removed {len(repl_set)} item(s) from compacted record at line {crec_idx + 1}")

    for ridx in sorted(record_idxs, reverse=True):
        doc.records = [r for r in doc.records if r.idx != ridx]
    for i, r in enumerate(doc.records):
        r.idx = i


def _summary_payload(text: str, style: str) -> dict:
    wrapped = (
        "<context_summary>\n"
        "This message replaces earlier conversation content that was removed to free context "
        f"(style: {style}). Treat it as an accurate account of what happened before this point.\n\n"
        f"{text}\n"
        "</context_summary>"
    )
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": wrapped}]}


def _insert_summary(doc: Rollout, insert_pos: int | None, insert_ts: str | None, compact_target, repl_pos: int | None, payload: dict, label: str, report: EditReport) -> None:
    if compact_target is not None:
        repl = compact_target.raw["payload"].get("replacement_history") or []
        repl.insert(min(repl_pos or 0, len(repl)), payload)
        report.note(f"replacement inserted into replacement_history at entry {repl_pos}")
        return
    if insert_pos is None:
        raise SystemExit("nothing left to anchor the replacement message to")
    new_record = {"timestamp": insert_ts, "type": "response_item", "payload": payload}
    pos = min(insert_pos, len(doc.records))
    from .rollout import stamped_record

    doc.records = doc.records[:pos] + [stamped_record(doc, new_record)] + doc.records[pos:]
    for i, r in enumerate(doc.records):
        r.idx = i
    report.note(f"{label} inserted at line {pos + 1} as a user message")


def _snapshot_errors(doc: Rollout, report: EditReport) -> None:
    from .validate import validate

    report.pre_errors = [i.message for i in validate(doc) if i.severity == "error"]


def op_drop(doc: Rollout, selected: list[Item], force: bool = False, scope: str = "auto") -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="drop", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)

    nos = {s.item_no for s in selected}
    remaining = [it for it in items if it.item_no not in nos]
    pre_calls, pre_outs = _pre_orphans(items)
    errs = _check_replayable(remaining, ignore_calls=pre_calls, ignore_outputs=pre_outs)
    if errs and not force:
        raise SystemExit("safety check failed:\n  " + "\n  ".join(errs) + "\n(pass --force to override)")

    nos = _with_reasoning(items, nos, report)
    selected = sorted([it for it in items if it.item_no in nos], key=lambda x: x.item_no)
    report.items_affected = sorted(nos)
    report.tokens_after = report.tokens_before - sum(it.tokens for it in selected)
    _remove_items(doc, selected, report)
    return report


def op_heal(doc: Rollout, before_compact: int = 0, count: int = 10, force: bool = False) -> EditReport:
    """Trim the last `count` items immediately before a compaction boundary.

    Records before a compaction are hidden from replay, but a resumed session
    still re-ingests the whole file once — so a fat pre-compaction tail (huge
    tool outputs right before the boundary) slows every resume. This removes
    the tail surgically: pair-complete (a call drags its output and vice
    versa), reasoning-safe, and never crosses into the previous compaction
    segment.
    """
    compacted = doc.compacted_records
    if not compacted:
        raise SystemExit("session has no compaction points — nothing to heal")
    n = before_compact if before_compact else len(compacted)
    if not (1 <= n <= len(compacted)):
        raise SystemExit(f"compaction #{n} out of range (1-{len(compacted)})")
    boundary = compacted[n - 1].idx
    start = compacted[n - 2].idx + 1 if n >= 2 else 0

    items = doc.build_items(scope="full")
    seg = [
        it
        for it in items
        if it.compact_idx is None and it.record_idx is not None and start <= it.record_idx < boundary
    ]
    if not seg:
        raise SystemExit("no items found before that compaction point")
    if count < 1:
        raise SystemExit("--count must be >= 1")
    count = min(count, len(seg))
    tail = seg[-count:]

    report = EditReport(op="heal", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)
    nos = _expand_pairs(items, {it.item_no for it in tail}, report)
    nos = _with_reasoning(items, nos, report)
    seg_nos = {it.item_no for it in seg}
    outside = nos - seg_nos
    if outside:
        report.note(f"clamped {len(outside)} item(s) that would cross the segment boundary")
        nos &= seg_nos
    remaining = [it for it in items if it.item_no not in nos]
    pre_calls, pre_outs = _pre_orphans(items)
    errs = _check_replayable(remaining, ignore_calls=pre_calls, ignore_outputs=pre_outs)
    if errs and not force:
        raise SystemExit("safety check failed:\n  " + "\n  ".join(errs) + "\n(pass --force to override)")
    selected = sorted([it for it in items if it.item_no in nos], key=lambda x: x.item_no)
    report.items_affected = sorted(nos)
    report.tokens_after = report.tokens_before - sum(it.tokens for it in selected)
    _remove_items(doc, selected, report)
    report.note(f"healed: removed last {count} item(s) before compaction #{n} (record line {boundary + 1})")
    return report


def op_replace(doc: Rollout, selected: list[Item], summary: str, style: str = "custom", force: bool = False, scope: str = "auto") -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="replace", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)

    nos = _expand_pairs(items, {s.item_no for s in selected}, report)
    remaining = [it for it in items if it.item_no not in nos]
    pre_calls, pre_outs = _pre_orphans(items)
    errs = _check_replayable(remaining, adds_user_message=True, ignore_calls=pre_calls, ignore_outputs=pre_outs)
    if errs and not force:
        raise SystemExit("safety check failed:\n  " + "\n  ".join(errs) + "\n(pass --force to override)")
    nos = _with_reasoning(items, nos, report)
    selected = sorted([it for it in items if it.item_no in nos], key=lambda x: x.item_no)

    record_idxs = [it.record_idx for it in selected if it.record_idx is not None]
    insert_pos: int | None = None
    insert_ts: str | None = None
    compact_target = None
    repl_pos: int | None = None
    if record_idxs:
        pos = min(record_idxs)
        insert_ts = doc.records[pos].raw.get("timestamp")
        removed_before = {it.record_idx for it in selected if it.record_idx is not None and it.record_idx < pos}
        insert_pos = pos - len(removed_before)
    else:
        compact_idxs = {it.compact_idx for it in selected if it.compact_idx is not None}
        if len(compact_idxs) != 1:
            raise SystemExit("replace with summary is only supported within one compaction scope")
        compact_target = doc.records[compact_idxs.pop()]
        repl_pos = min(it.repl_idx for it in selected if it.repl_idx is not None and it.repl_idx >= 0)

    report.items_affected = sorted(nos)
    from .tokens import count_text

    report.tokens_after = report.tokens_before - sum(it.tokens for it in selected) + count_text(summary) + 60
    _remove_items(doc, selected, report)
    _insert_summary(doc, insert_pos, insert_ts, compact_target, repl_pos, _summary_payload(summary, style), "summary", report)
    return report


def op_trim_outputs(doc: Rollout, selected: list[Item], keep_chars: int = 400, scope: str = "auto") -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="trim-outputs", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)
    by_no = {it.item_no: it for it in items}
    changed = 0
    for n in sorted(s.item_no for s in selected):
        it = by_no[n]
        if not it.is_call_output:
            report.note(f"item {n} is not a tool output, skipped")
            continue
        out = it.payload.get("output")
        out_s = out if isinstance(out, str) else str(out)
        if len(out_s) <= keep_chars:
            continue
        trimmed = out_s[:keep_chars] + f"\n[... elided {len(out_s) - keep_chars} chars by cissor]"
        if it.record_idx is not None:
            doc.records[it.record_idx].raw["payload"]["output"] = trimmed
        elif it.compact_idx is not None and it.repl_idx is not None and it.repl_idx >= 0:
            doc.records[it.compact_idx].raw["payload"]["replacement_history"][it.repl_idx]["output"] = trimmed
        changed += 1
    report.items_affected = sorted(s.item_no for s in selected)
    report.tokens_after = sum(it.tokens for it in doc.build_items())
    report.note(f"trimmed {changed} output(s)")
    return report


def op_trim_inputs(doc: Rollout, selected: list[Item], keep_chars: int = 400, scope: str = "auto") -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="trim-inputs", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)
    by_no = {it.item_no: it for it in items}
    changed = 0
    for n in sorted(s.item_no for s in selected):
        it = by_no[n]
        if not it.is_call:
            report.note(f"item {n} is not a tool call, skipped")
            continue
        key = "arguments" if "arguments" in it.payload else "input"
        val = it.payload.get(key)
        val = val if isinstance(val, str) else str(val)
        if len(val) <= keep_chars:
            continue
        trimmed = val[:keep_chars] + f"\n[... elided {len(val) - keep_chars} chars by cissor]"
        if it.record_idx is not None:
            doc.records[it.record_idx].raw["payload"][key] = trimmed
        elif it.compact_idx is not None and it.repl_idx is not None and it.repl_idx >= 0:
            doc.records[it.compact_idx].raw["payload"]["replacement_history"][it.repl_idx][key] = trimmed
        changed += 1
    report.items_affected = sorted(s.item_no for s in selected)
    report.tokens_after = sum(it.tokens for it in doc.build_items())
    report.note(f"trimmed {changed} input(s)")
    return report


def op_uncompact(doc: Rollout, which: str = "last", scope: str = "auto") -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="uncompact", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)
    compacted = doc.compacted_records
    if not compacted:
        raise SystemExit("this session has no compacted records")
    if which == "all":
        targets = compacted
    elif which == "first":
        targets = [compacted[0]]
    else:
        targets = [compacted[-1]]
    target_idxs = {r.idx for r in targets}
    doc.records = [r for r in doc.records if r.idx not in target_idxs]
    for i, r in enumerate(doc.records):
        r.idx = i
    report.items_affected = sorted(target_idxs)
    report.tokens_after = sum(it.tokens for it in doc.build_items())
    report.note(
        f"removed {len(targets)} compacted record(s); pre-compaction history is now live context "
        f"({report.tokens_before} -> {report.tokens_after} est tokens)"
    )
    return report


def apply_and_save(doc: Rollout, report: EditReport, session_ref: str | None = None, backup: bool = True) -> EditReport:
    issues = validate(doc)
    errors = [i for i in issues if i.severity == "error"]
    new_errors = [i.message for i in errors if i.message not in report.pre_errors]
    if new_errors:
        raise SystemExit(
            "post-edit validation failed, nothing written (new errors introduced):\n  "
            + "\n  ".join(new_errors)
        )
    if backup:
        shutil.copy2(doc.path, doc.path.with_suffix(".jsonl.cxcm-bak"))
    atomic_write(doc.path, doc.to_jsonl())
    compact_items = compress_ranges(report.items_affected)
    if session_ref:
        log_op(
            session_ref,
            report.op,
            {"items": compact_items, "tokens_before": report.tokens_before, "tokens_after": report.tokens_after},
        )
    from .activity import log_event
    from .sessions import fork_info_for

    fork_info = fork_info_for(doc.path)
    log_event(
        "edit",
        session=doc.session_id,
        op=report.op,
        file=str(doc.path),
        items=compact_items,
        tokens_before=report.tokens_before,
        tokens_after=report.tokens_after,
        project=(doc.meta or {}).get("cwd"),
        **fork_info,
    )
    for w in issues:
        if w.severity != "error":
            report.issues.append(f"{w.severity}: {w.message}")
    for e in errors:
        report.issues.append(f"pre-existing error (not caused by this edit): {e.message}")
    return report

def _pointer_payload(text: str) -> dict:
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


def op_extract(
    doc: Rollout,
    selected: list[Item],
    out_path: Path,
    fmt: str = "md",
    evict: bool = False,
    summary: str = "",
    force: bool = False,
    scope: str = "auto",
) -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="extract" if not evict else "extract+evict", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)

    if evict:
        nos = sorted(s.item_no for s in selected)
        if nos and nos[-1] - nos[0] + 1 != len(nos):
            raise SystemExit(
                "evict requires a contiguous span so the pointer can reference it: "
                "use a single range (--items A-B, --turns X-Y) or --from-text/--to-text anchors "
                "(both anchors are included). Scattered picks like --items '4,8' are refused."
            )
        expand = _expand_pairs(items, set(nos), report)
        nos = sorted(expand)
        remaining = [it for it in items if it.item_no not in set(nos)]
        pre_calls, pre_outs = _pre_orphans(items)
        errs = _check_replayable(remaining, adds_user_message=True, ignore_calls=pre_calls, ignore_outputs=pre_outs)
        if errs and not force:
            raise SystemExit("safety check failed:\n  " + "\n  ".join(errs) + "\n(pass --force to override)")
        nos = sorted(_with_reasoning(items, set(nos), report))
        selected = sorted([it for it in items if it.item_no in nos], key=lambda x: x.item_no)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        out_path.write_text(json.dumps([it.payload for it in selected], indent=2, ensure_ascii=False), encoding="utf-8")
    elif fmt == "raw":
        lines = []
        for it in selected:
            if it.record_idx is not None:
                lines.append(json.dumps(doc.records[it.record_idx].raw, ensure_ascii=False))
            else:
                lines.append(json.dumps({"type": "response_item", "payload": it.payload}, ensure_ascii=False))
        out_path.write_text("".join(l + "\n" for l in lines), encoding="utf-8")
    else:
        from .export import render_transcript

        out_path.write_text(render_transcript(doc, selected, include_outputs=True, include_reasoning=True), encoding="utf-8")
    report.note(f"wrote {len(selected)} item(s) to {out_path} ({fmt})")

    if not evict:
        report.tokens_after = report.tokens_before
        return report

    span = f"items {selected[0].item_no}-{selected[-1].item_no}"
    pointer_lines = [
        "<context_evicted>",
        f"Earlier conversation content ({span}, {len(selected)} items, ~{sum(it.tokens for it in selected):,} tokens) "
        "was evicted to a file to free context.",
        f"Archived at: {out_path}",
        "Read that file if you need the evicted detail.",
    ]
    if summary:
        pointer_lines += ["", "Summary of the evicted content:", summary]
    pointer_lines.append("</context_evicted>")
    pointer = "\n".join(pointer_lines)

    record_idxs = [it.record_idx for it in selected if it.record_idx is not None]
    insert_pos: int | None = None
    insert_ts: str | None = None
    compact_target = None
    repl_pos: int | None = None
    if record_idxs:
        pos = min(record_idxs)
        insert_ts = doc.records[pos].raw.get("timestamp")
        removed_before = {it.record_idx for it in selected if it.record_idx is not None and it.record_idx < pos}
        insert_pos = pos - len(removed_before)
    else:
        compact_idxs = {it.compact_idx for it in selected if it.compact_idx is not None}
        if len(compact_idxs) != 1:
            raise SystemExit("evict is only supported within one compaction scope")
        compact_target = doc.records[compact_idxs.pop()]
        repl_pos = min(it.repl_idx for it in selected if it.repl_idx is not None and it.repl_idx >= 0)

    from .tokens import count_text

    report.items_affected = nos
    report.tokens_after = report.tokens_before - sum(it.tokens for it in selected) + count_text(pointer) + 60
    _remove_items(doc, selected, report)
    _insert_summary(doc, insert_pos, insert_ts, compact_target, repl_pos, _pointer_payload(pointer), "eviction pointer", report)
    return report

def op_transplant(doc: Rollout, src_items: list[Item], source_label: str = "", scope: str = "auto") -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="transplant", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)

    calls = {it.call_id for it in src_items if it.is_call}
    outs = {it.call_id for it in src_items if it.is_call_output}
    missing_out = calls - outs
    missing_call = outs - calls
    if missing_out or missing_call:
        raise SystemExit(
            "transplant span must contain complete call/output pairs (missing outputs for "
            f"{sorted(missing_out)[:3]}, missing calls for {sorted(missing_call)[:3]}). "
            "Select whole turns or expand the span to include both sides."
        )

    ordered = sorted(src_items, key=lambda i: i.item_no)
    kept: list[Item] = []
    for idx, it in enumerate(ordered):
        if it.type == "reasoning":
            nxt = ordered[idx + 1] if idx + 1 < len(ordered) else None
            if nxt is None or nxt.type == "reasoning":
                report.note(f"skipped dangling reasoning item {it.item_no} (nothing follows it in the span)")
                continue
        kept.append(it)

    existing = {it.call_id for it in items if it.call_id}
    id_map: dict[str, str] = {}
    for it in kept:
        if it.call_id and it.call_id in existing:
            id_map[it.call_id] = "call_t" + uuid.uuid4().hex[:10]
    if id_map:
        report.note(f"renamed {len(id_map)} colliding call_id(s) to avoid pairing conflicts")

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    for it in kept:
        payload = copy.deepcopy(it.payload)
        if it.call_id in id_map:
            payload["call_id"] = id_map[it.call_id]
        doc.records.append(stamped_record(doc, {"timestamp": ts, "type": "response_item", "payload": payload}))
    report.items_affected = list(range(1, len(kept) + 1))
    report.tokens_after = sum(it.tokens for it in doc.build_items(scope=scope))
    report.note(f"appended {len(kept)} item(s) from {source_label or 'source session'} to the end of {doc.path.name}")
    return report


def op_inject(doc: Rollout, text: str, role: str = "user", label: str = "injected_context", scope: str = "auto") -> EditReport:
    items = doc.build_items(scope=scope)
    report = EditReport(op="inject", path=doc.path)
    _snapshot_errors(doc, report)
    report.tokens_before = sum(it.tokens for it in items)
    ctype = "output_text" if role == "assistant" else "input_text"
    payload = {
        "type": "message",
        "role": role,
        "content": [{"type": ctype, "text": f"<{label}>\n{text}\n</{label}>"}],
    }
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    doc.records.append(stamped_record(doc, {"timestamp": ts, "type": "response_item", "payload": payload}))
    report.items_affected = [len(doc.records)]
    report.tokens_after = sum(it.tokens for it in doc.build_items(scope=scope))
    report.note(f"injected a {role} message (~{report.tokens_after - report.tokens_before} tokens) at the end as <{label}>")
    return report
