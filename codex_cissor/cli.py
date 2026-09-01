from __future__ import annotations

import argparse
import json
import os
import sys
from importlib import metadata
from pathlib import Path

from . import asks as asks_mod
from .activity import activity_path, log_event, read_events, stats
from .config import DEFAULT_CONFIG, config_path, load_config, manifest_path, save_config, state_dir
from .edits import (
    apply_and_save,
    op_drop,
    op_extract,
    op_heal,
    op_inject,
    op_replace,
    op_transplant,
    op_trim_inputs,
    op_trim_outputs,
    op_uncompact,
)
from .export import render_chronicle, render_index_only, render_transcript, write_chronicle_segment
from .rollout import RolloutError, load_rollout
from .selection import resolve_selection
from .sessions import fork_session, resolve_session, session_summaries
from .styles import available_styles, get_style_prompt, materialize, reset_style, style_file
from .summarize import SummarizeError, summarize_items
from .tokens import tokenizer_available
from .validate import validate


cfg: dict = {}


def _version() -> str:
    try:
        return metadata.version("codex-cissor")
    except Exception:
        return "0.0.0.dev0"


def _bundled_skill_text() -> str:
    from importlib import resources

    res = resources.files("codex_cissor") / "skill" / "SKILL.md"
    try:
        return res.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise SystemExit("bundled SKILL.md missing from this install; reinstall codex-cissor") from e


def _skill_install_path() -> Path:
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    return codex_home / "skills" / "cissor" / "SKILL.md"


def add_session_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("session", help="any session ref: full/prefix id, fork name, 'latest', or file path "
                                   "(mutating commands require the explicit fork id returned by `cissor fork`)")


def add_selection_args(p: argparse.ArgumentParser, with_scope: bool = True) -> None:
    if with_scope:
        p.add_argument("--scope", choices=["auto", "post-compact", "full"], default="auto",
                       help="auto=post-compaction if compacted else full; full=entire file incl. pre-compaction")
    p.add_argument("--turns", help="turn range(s), e.g. 3-7 or 3,5,9-12")
    p.add_argument("--items", help="item number(s), e.g. 12 or 12-20")
    p.add_argument("--from-text", help="from the first item containing this text to the end (inclusive)")
    p.add_argument("--to-text", help="from the start to the last item containing this text (inclusive)")
    p.add_argument("--turn-from-text", help="from the first turn whose items match this text to the end")
    p.add_argument("--turn-to-text", help="from the start to the last turn whose items match this text")
    p.add_argument("--all", action="store_true", help="select everything in scope")


def get_selection(doc, args):
    return resolve_selection(
        doc,
        doc.build_items(cfg["encoding"], scope=getattr(args, "scope", "auto")),
        turns=args.turns,
        item_spec=args.items,
        from_text=args.from_text,
        to_text=args.to_text,
        turn_from_text=args.turn_from_text,
        turn_to_text=args.turn_to_text,
        all_items=args.all,
    )


def selection_kwargs(args) -> str:
    d: dict = {}
    if getattr(args, "turns", None):
        d["turns"] = args.turns
    if getattr(args, "items", None):
        d["item_spec"] = args.items
    if getattr(args, "from_text", None):
        d["from_text"] = args.from_text
    if getattr(args, "to_text", None):
        d["to_text"] = args.to_text
    if getattr(args, "turn_from_text", None):
        d["turn_from_text"] = args.turn_from_text
    if getattr(args, "turn_to_text", None):
        d["turn_to_text"] = args.turn_to_text
    if getattr(args, "all", False):
        d["all_items"] = True
    return json.dumps(d)


def cmd_list(args) -> int:
    rows = session_summaries(limit=args.limit)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print("no codex sessions found")
        return 0
    print(f"{'#':>3}  {'session id':40}  {'when':19}  {'size':>9}  {'name':24}  preview")
    for i, r in enumerate(rows, 1):
        ts = (r["timestamp"] or "")[:19].replace("T", " ")
        size = f"{r['size_bytes'] / 1024:.0f}K"
        name = (r["name"] or "")[:24]
        preview = (r["preview"] or "")[:60]
        print(f"{i:>3}  {r['id'][:40]:40}  {ts:19}  {size:>9}  {name:24}  {preview}")
    print(f"\n{len(rows)} session(s). newest first; resume with: codex resume <id>")
    return 0


def item_row(it) -> dict:
    return {
        "item": it.item_no,
        "turn": it.turn_no,
        "type": it.type,
        "role": it.role or None,
        "name": it.name or None,
        "call_id": it.call_id or None,
        "tokens": it.tokens,
        "scope": it.scope,
        "preview": it.preview(120),
    }


def item_line(it) -> str:
    label = it.type + (f":{it.role}" if it.role else "") + (f" [{it.name}]" if it.name else "")
    return f"#{it.item_no:<5} turn {it.turn_no:<3} {label:34} ~{it.tokens:>7,}  {it.preview(70)}"


def cmd_inspect(args) -> int:
    path = resolve_session(args.session)
    doc = load_rollout(path)
    items = doc.build_items(cfg["encoding"], scope=args.scope)
    sel = None
    if any([args.turns, args.items, args.from_text, args.to_text, args.turn_from_text, args.turn_to_text, args.all]):
        sel = get_selection(doc, args)

    by_type: dict[str, int] = {}
    for it in items:
        label = it.type + (f":{it.role}" if it.type == "message" else "")
        by_type[label] = by_type.get(label, 0) + it.tokens
    total = sum(it.tokens for it in items)

    turns: dict[int, list] = {}
    for it in items:
        turns.setdefault(it.turn_no, []).append(it)
    turn_rows = []
    for tno, titems in turns.items():
        first_user = next((it for it in titems if it.type == "message" and it.role == "user"), None)
        turn_rows.append(
            {
                "turn": tno,
                "items": [titems[0].item_no, titems[-1].item_no],
                "tokens": sum(it.tokens for it in titems),
                "preview": (first_user.preview(70) if first_user else titems[0].preview(70)),
            }
        )

    real = doc.real_usage()
    compacted = doc.compacted_records

    if args.json:
        out = {
            "session": {
                "id": doc.session_id,
                "path": str(path),
                "cwd": (doc.meta or {}).get("cwd", ""),
                "originator": (doc.meta or {}).get("originator", ""),
            },
            "encoding": cfg["encoding"],
            "tokenizer_available": tokenizer_available(),
            "scope": args.scope,
            "compacted_records": len(compacted),
            "effective_items": len(items),
            "effective_tokens_est": total,
            "by_type_tokens_est": by_type,
            "real_usage": real,
            "turns": turn_rows,
        }
        if sel:
            out["selection"] = [item_row(it) for it in sel.ordered_items(items)]
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0

    print(f"session: {doc.session_id}")
    print(f"file:    {path.name}")
    print(f"cwd: {(doc.meta or {}).get('cwd', '')}    originator: {(doc.meta or {}).get('originator', '')}")
    shown_scope = "entire file (no compaction)" if not compacted else (
        "entire file incl. pre-compaction history" if args.scope == "full" else
        f"after last compaction (line {compacted[-1].idx + 1})"
    )
    print(f"scope: {shown_scope} [{args.scope}]")
    if compacted and args.scope != "full":
        print(f"note: {len(compacted)} compacted record(s); pre-compaction history hidden (use --scope full, `history`, or `uncompact`)")
    tok_note = "" if tokenizer_available() else " (tiktoken missing — chars/4 heuristic)"
    print(f"{args.scope} context: {len(items)} items, ~{total:,} tokens est{tok_note}")
    if real:
        t = real.get("total_token_usage", {})
        print(
            f"real usage (last token_count event): input={t.get('input_tokens', '?'):,} "
            f"(cached {t.get('cached_input_tokens', 0):,}) output={t.get('output_tokens', '?'):,}"
        )
    win = int(cfg.get("context_window_tokens") or 0)
    if win:
        pct = total * 100 // win
        flag = "  <-- near full, consider a diet" if pct >= 90 else ""
        print(f"context window: ~{total:,} est / {win:,} configured ({pct}%){flag}")
    print("\n  turn   items      ~tokens  preview")
    for row in turn_rows:
        print(
            f"  {row['turn']:>4}   {row['items'][0]:>4}-{row['items'][1]:<4}  {row['tokens']:>8,}  {row['preview']}"
        )
    print("\n  by type:")
    for label, tok in sorted(by_type.items(), key=lambda kv: -kv[1]):
        print(f"    {label:30} {tok:>10,}")
    if sel:
        print(f"\n  selection ({len(sel.item_nos)} items, ~{sum(it.tokens for it in sel.ordered_items(items)):,} tokens):")
        for it in sel.ordered_items(items):
            print(f"    {item_line(it)}")
    return 0


def cmd_show(args) -> int:
    path = resolve_session(args.session)
    doc = load_rollout(path)
    items = doc.build_items(cfg["encoding"], scope=args.scope)
    sel = get_selection(doc, args)
    ordered = sel.ordered_items(items)
    out = []
    for it in ordered:
        if args.no_outputs and it.is_call_output:
            continue
        text = it.text
        if args.max_chars and len(text) > args.max_chars:
            text = text[: args.max_chars] + f"\n[... {len(it.text) - args.max_chars} more chars]"
        out.append(f"=== item {it.item_no} | turn {it.turn_no} | {it.type}" + (f":{it.role}" if it.role else "") + (f" [{it.name}]" if it.name else "") + f" | ~{it.tokens} tok ===\n{text}")
    print("\n\n".join(out))
    return 0


def cmd_history(args) -> int:
    path = resolve_session(args.session)
    doc = load_rollout(path)

    pages = []
    notes: list[str] = []
    if not getattr(args, "no_chain", False):
        try:
            from .pagination import resolve_chain

            chain = resolve_chain(str(path))
            if len(chain.pages) > 1:
                pages = chain.pages
                notes = chain.notes
        except SystemExit:
            pass

    if pages:
        chain_points = []
        for page in pages:
            for pt in page.doc.compaction_points(cfg["encoding"]):
                pt = dict(pt)
                pt["page"] = page.path.name
                chain_points.append(pt)
        if args.json:
            print(json.dumps({"pages": [p.path.name for p in pages], "compaction_points": chain_points, "notes": notes}, indent=2, ensure_ascii=False))
            return 0
        print(
            f"session {doc.session_id}: paginated thread — {len(pages)} page(s), "
            "compaction points across the whole chain:\n"
        )
        total = 0
        n = 0
        for page in pages:
            pts = page.doc.compaction_points(cfg["encoding"])
            print(f"  page: {page.path.name}")
            print(
                f"    ordinals {page.min_ordinal}–{page.max_ordinal} · base {page.base_thread} ≤ {page.base_cutoff}"
                if page.base_thread
                else f"    ordinals {page.min_ordinal}–{page.max_ordinal} (chain root on disk)"
            )
            if not pts:
                print("      no compaction points on this page")
            for pt in pts:
                n += 1
                total += 1
                msg = (pt["message"] or "(empty message; replacement_history carries the summary)").replace("\n", " ")[:90]
                print(f"      #{n}  page-line {pt['line']}  {pt['timestamp'][:19]}")
                print(f"          summary: {msg}")
                print(
                    f"          replacement items: {pt['replacement_items']}   hidden before it: "
                    f"{pt['hidden_items']} items / ~{pt['hidden_tokens']:,} tokens"
                )
            print()
        for note in notes:
            print(f"  note: {note}")
        print(
            f"{total} compaction point(s) across the chain. Diet it: "
            f"cissor fork <ref> --flatten --from-compaction last"
        )
        return 0

    points = doc.compaction_points(cfg["encoding"])
    if args.json:
        print(json.dumps(points, indent=2, ensure_ascii=False))
        return 0
    if not points:
        print("no compaction points in this session")
        return 0
    print(f"session {doc.session_id}: {len(points)} compaction point(s)\n")
    for pt in points:
        msg = (pt["message"] or "(empty message; replacement_history carries the summary)").replace("\n", " ")[:100]
        print(f"  #{pt['n']}  line {pt['line']}  {pt['timestamp'][:19]}")
        print(f"      summary: {msg}")
        print(f"      replacement items: {pt['replacement_items']}   hidden before it: {pt['hidden_items']} items / ~{pt['hidden_tokens']:,} tokens")
    print("\nquery hidden history: cissor ask <session> --scope full \"question\"")
    print("restore it:           cissor edit <fork> uncompact")
    return 0


def _prompt_override(args) -> str | None:
    if getattr(args, "prompt_file", None):
        return Path(args.prompt_file).read_text(encoding="utf-8")
    if getattr(args, "prompt", None):
        return args.prompt
    return None


def cmd_summarize(args) -> int:
    path = resolve_session(args.session)
    doc = load_rollout(path)
    items = doc.build_items(cfg["encoding"], scope=args.scope)
    sel = get_selection(doc, args)
    ordered = sel.ordered_items(items)
    model = args.model or cfg["model"]
    override = _prompt_override(args)
    try:
        summary = summarize_items(cfg, model, args.style, ordered, cfg["encoding"], style_prompt=override)
    except SummarizeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    log_event(
        "summarize",
        session=doc.session_id,
        style=args.style,
        model=model,
        items=len(ordered),
        tokens=sum(it.tokens for it in ordered),
        scope=args.scope,
        custom_prompt=bool(override),
    )
    if args.out:
        Path(args.out).write_text(summary, encoding="utf-8")
        print(f"summary written to {args.out} ({len(summary)} chars, {sum(it.tokens for it in ordered):,} input tokens summarized)")
    else:
        print(summary)
    return 0


def cmd_export(args) -> int:
    path = resolve_session(args.session)
    doc = load_rollout(path)
    items = doc.build_items(cfg["encoding"], scope=args.scope)
    if not args.all and any([args.turns, args.items, args.from_text, args.to_text, args.turn_from_text, args.turn_to_text]):
        sel = get_selection(doc, args)
        items = sel.ordered_items(items)
    if not items:
        print("nothing to export (empty scope/selection)")
        return 1
    model = args.model or cfg["model"]

    if args.strategy == "transcript":
        md = render_transcript(
            doc,
            items,
            include_outputs=not args.no_outputs,
            include_reasoning=args.include_reasoning,
            max_item_chars=args.max_item_chars,
            include_developer=args.include_developer,
            include_synthetic=args.include_synthetic,
        )
        llm = False
    elif args.strategy == "chronicle":
        print(f"generating chronicle ({len(items)} items, ~{sum(it.tokens for it in items):,} tok) with {model} ...", file=sys.stderr)
        md = render_chronicle(cfg, model, doc, items)
        llm = True
    else:
        print(f"generating event index ({len(items)} items, ~{sum(it.tokens for it in items):,} tok) with {model} ...", file=sys.stderr)
        md = render_index_only(cfg, model, doc, items)
        llm = True

    if args.chronicle_dir:
        segment, index = write_chronicle_segment(Path(args.chronicle_dir), md, doc.session_id)
        print(f"segment: {segment}")
        print(f"index:   {index}")
    elif args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"exported {len(items)} items -> {args.out}")
    else:
        print(md)
    log_event("export", session=doc.session_id, strategy=args.strategy, items=len(items), scope=args.scope, out=args.out or args.chronicle_dir or "stdout", used_llm=llm)
    return 0


def cmd_extract(args) -> int:
    if args.evict:
        path = _require_editable_target(args)
    else:
        path = resolve_session(args.session)
    doc = load_rollout(path)
    items = doc.build_items(cfg["encoding"], scope=args.scope)
    sel = get_selection(doc, args)
    ordered = sel.ordered_items(items)

    if args.evict:
        span_tokens = sum(it.tokens for it in ordered)
        scope_tokens = sum(it.tokens for it in items) or 1
        if not args.force and (span_tokens > 150_000 or span_tokens > 0.6 * scope_tokens):
            print(
                f"error: eviction covers {len(ordered)} items (~{span_tokens:,} tok = {span_tokens * 100 // scope_tokens}% of scope). "
                "This is usually an over-broad text-anchor match. Pin it with --items A-B, or pass --force to proceed.",
                file=sys.stderr,
            )
            return 1
        summary = ""
        if args.with_summary:
            model = args.model or cfg["model"]
            override = _prompt_override(args)
            print(f"summarizing {len(ordered)} items with {model} for the pointer ...", file=sys.stderr)
            try:
                summary = summarize_items(cfg, model, args.summary_style or "key-points", ordered, cfg["encoding"], style_prompt=override)
            except SummarizeError as e:
                print(f"error: {e}", file=sys.stderr)
                return 1
        report = op_extract(doc, ordered, Path(args.out), fmt=args.format, evict=True, summary=summary, scope=args.scope)
        apply_and_save(doc, report, session_ref=str(doc.path))
        print(report.summary())
        return 0

    report = op_extract(doc, ordered, Path(args.out), fmt=args.format, evict=False, scope=args.scope)
    print(f"extracted {len(ordered)} item(s) (~{sum(it.tokens for it in ordered):,} tokens) -> {args.out}")
    log_event("extract", session=doc.session_id, out=args.out, format=args.format, items=len(ordered), evicted=False, scope=args.scope)
    return 0


def cmd_fork(args) -> int:
    path = resolve_session(args.session)
    result = fork_session(
        path,
        name=args.name,
        suffix=args.suffix,
        channel=args.channel,
        flatten=args.flatten,
        from_compaction=args.from_compaction,
        archive=args.archive,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"forked {args.session} ->")
        print(f"  new session id: {result['id']}")
        print(f"  name:           {result['name']}")
        print(f"  channel:        {result['channel']}")
        print(f"  path:           {result['path']}")
        print(f"  status:         {result['status']} (publish when done: cissor publish {result['id'][:8]})")
        if args.flatten:
            print("  flatten:        merged the paginated chain into this single-page fork")
            for note in result.get("flatten_notes", []):
                print(f"    - {note}")
        if result.get("warning"):
            print(f"  note: {result['warning']}")
        print(f"edit it with: cissor edit {result['id'][:8]} ...")
    return 0


def cmd_forks(args) -> int:
    from .config import load_manifest

    manifest = load_manifest()
    rows = []
    for fid, entry in manifest.get("forks", {}).items():
        if args.channel and entry.get("channel") != args.channel:
            continue
        p = Path(entry.get("fork_path", ""))
        ops = entry.get("ops", [])
        rows.append(
            {
                "id": fid,
                "name": entry.get("name", ""),
                "channel": entry.get("channel", ""),
                "source_id": entry.get("source_id", ""),
                "parent_fork": entry.get("parent_fork"),
                "chain": entry.get("chain", []),
                "ops": len(ops),
                "last_op": ops[-1]["op"] if ops else None,
                "forked_at": entry.get("forked_at", ""),
                "status": entry.get("status", "draft"),
                "exists": p.exists(),
                "path": str(p),
            }
        )
    rows.sort(key=lambda r: r["forked_at"], reverse=True)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if not rows:
        print("no forks registered" + (f" for channel {args.channel!r}" if args.channel else ""))
        return 0
    print(f"{'fork id':38}  {'name':26}  {'channel':22}  {'ops':>4}  {'status':10}  exists")
    for r in rows:
        print(
            f"{r['id'][:38]:38}  {r['name'][:26]:26}  {r['channel'][:22]:22}  {r['ops']:>4}  {r['status']:10}  {r['exists']}"
        )
        if r["chain"] and len(r["chain"]) > 1:
            print(f"  lineage: {' -> '.join(c[:8] for c in r['chain'])} -> {r['id'][:8]}")
    return 0


def _require_editable_target(args) -> Path:
    if args.session in ("latest", "current", "."):
        raise SystemExit(
            "editing requires an explicit fork id: run `cissor fork <session>` (it returns the id), "
            "then pass that id to every edit/extract call. `latest` is not accepted for edits."
        )
    path = resolve_session(args.session)
    from .sessions import fork_info_for

    if not fork_info_for(path):
        raise SystemExit(
            f"{path.name} is not a fork. cissor never edits canonical sessions in place — "
            "run `cissor fork <session-id>` (it returns the fork id) and edit that."
        )
    return path


def _load_editable(args):
    path = _require_editable_target(args)
    doc = load_rollout(path)
    return doc


def cmd_publish(args) -> int:
    from .sessions import publish_fork

    path = resolve_session(args.fork)
    result = publish_fork(path, republish=args.republish)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"published fork {result['fork_id'][:8]} ->")
    print(f"  session id: {result['id']}")
    print(f"  path:       {result['path']}")
    for w in result["warnings"]:
        print(f"  warning: {w}")
    print(f"\nresume it with: codex resume {result['id']}   (add --all when resuming from another directory)")
    if args.open:
        import subprocess

        cwd = None
        try:
            doc_meta = load_rollout(Path(result["path"])).meta or {}
            cwd = doc_meta.get("cwd") or None
            if cwd and not Path(cwd).exists():
                cwd = None
        except Exception:
            cwd = None
        subprocess.run(["codex", "resume", result["id"]], cwd=cwd)
    return 0


def cmd_edit_drop(args) -> int:
    doc = _load_editable(args)
    sel = get_selection(doc, args)
    report = op_drop(doc, sel.ordered_items(doc.build_items(cfg["encoding"], scope=args.scope)), scope=args.scope)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    return 0


def cmd_edit_replace(args) -> int:
    doc = _load_editable(args)
    sel = get_selection(doc, args)
    ordered = sel.ordered_items(doc.build_items(cfg["encoding"], scope=args.scope))
    if args.summary_file:
        summary = Path(args.summary_file).read_text(encoding="utf-8")
        style = args.style or "custom"
    elif args.summary_text:
        summary = args.summary_text
        style = args.style or "custom"
    else:
        style = args.style or "index"
        model = args.model or cfg["model"]
        override = _prompt_override(args)
        if override:
            style = "custom"
        print(f"summarizing {len(ordered)} items (~{sum(it.tokens for it in ordered):,} tok) with {model}, style={style} ...", file=sys.stderr)
        try:
            summary = summarize_items(cfg, model, style, ordered, cfg["encoding"], style_prompt=override)
        except SummarizeError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    report = op_replace(doc, ordered, summary, style=style, scope=args.scope)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    return 0


def cmd_edit_trim_outputs(args) -> int:
    doc = _load_editable(args)
    items = doc.build_items(cfg["encoding"], scope=args.scope)
    if args.all:
        sel_nos = {it.item_no for it in items if it.is_call_output}
    else:
        sel_nos = set(get_selection(doc, args).item_nos)
    if args.min_tokens:
        by_no = {it.item_no: it for it in items}
        sel_nos = {n for n in sel_nos if by_no[n].tokens >= args.min_tokens}
    ordered = sorted((it for it in items if it.item_no in sel_nos), key=lambda x: x.item_no)
    if not ordered:
        print("nothing to trim")
        return 0
    report = op_trim_outputs(doc, ordered, keep_chars=args.keep_chars, scope=args.scope)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    return 0


def cmd_edit_trim_inputs(args) -> int:
    doc = _load_editable(args)
    items = doc.build_items(cfg["encoding"], scope=args.scope)
    if args.all:
        sel_nos = {it.item_no for it in items if it.is_call}
    else:
        sel_nos = set(get_selection(doc, args).item_nos)
    if args.min_tokens:
        by_no = {it.item_no: it for it in items}
        sel_nos = {n for n in sel_nos if by_no[n].tokens >= args.min_tokens}
    ordered = sorted((it for it in items if it.item_no in sel_nos), key=lambda x: x.item_no)
    if not ordered:
        print("nothing to trim")
        return 0
    report = op_trim_inputs(doc, ordered, keep_chars=args.keep_chars, scope=args.scope)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    return 0


def cmd_edit_transplant(args) -> int:
    doc = _load_editable(args)
    src_path = resolve_session(args.source)
    src_doc = load_rollout(src_path)
    src_items = src_doc.build_items(cfg["encoding"], scope=args.scope)
    sel = resolve_selection(
        src_doc,
        src_items,
        turns=args.turns,
        item_spec=args.items,
        from_text=args.from_text,
        to_text=args.to_text,
        turn_from_text=args.turn_from_text,
        turn_to_text=args.turn_to_text,
        all_items=args.all,
    )
    report = op_transplant(doc, sel.ordered_items(src_items), source_label=str(src_path), scope=args.scope)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    return 0


def cmd_edit_inject(args) -> int:
    doc = _load_editable(args)
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8", errors="replace")
        source = args.file
    elif args.text:
        text = args.text
        source = "inline text"
    else:
        print("error: pass --file <path> or --text <string>", file=sys.stderr)
        return 1
    report = op_inject(doc, text, role=args.role, label=args.label, scope=args.scope)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    print(f"source: {source}")
    return 0


def cmd_edit_heal(args) -> int:
    doc = _load_editable(args)
    report = op_heal(doc, before_compact=args.before_compact, count=args.count, force=args.force)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    return 0


def cmd_edit_uncompact(args) -> int:
    doc = _load_editable(args)
    report = op_uncompact(doc, which=args.which, scope=args.scope)
    apply_and_save(doc, report, session_ref=str(doc.path))
    print(report.summary())
    return 0


def cmd_validate(args) -> int:
    path = resolve_session(args.session)
    doc = load_rollout(path)
    issues = validate(doc)
    if args.json:
        print(json.dumps({"session": doc.session_id, "issues": [i.__dict__ for i in issues]}, indent=2, ensure_ascii=False))
    elif not issues:
        print("OK — no issues found")
    else:
        for i in issues:
            print(f"{i.severity.upper():8} {i.message}")
    return 0 if not any(i.severity == "error" for i in issues) else 1


def cmd_index(args) -> int:
    path = resolve_session(args.session)
    doc = load_rollout(path)
    default_path = state_dir() / "indexes" / f"{doc.session_id}.md"
    out_path = Path(args.out) if args.out else default_path

    if args.locate and out_path.exists():
        hits = [l for l in out_path.read_text(encoding="utf-8").splitlines() if args.locate.lower() in l.lower()]
        if args.json:
            print(json.dumps({"session": doc.session_id, "index": str(out_path), "hits": hits}, indent=2, ensure_ascii=False))
        elif hits:
            print(f"[{out_path}] matches for {args.locate!r}:")
            for h in hits:
                print(f"  {h.strip()}")
        else:
            print(f"no matches for {args.locate!r} in {out_path}")
        return 0

    items = doc.build_items(cfg["encoding"], scope=args.scope)
    if any([args.turns, args.items, args.from_text, args.to_text, args.turn_from_text, args.turn_to_text, args.all]):
        sel = get_selection(doc, args)
        items = sel.ordered_items(items)
    if not items:
        print("nothing to index")
        return 1
    model = args.model or cfg["model"]
    print(f"indexing {len(items)} items (~{sum(it.tokens for it in items):,} tok) with {model} ...", file=sys.stderr)
    try:
        index_md = summarize_items(cfg, model, "index", items, cfg["encoding"])
    except SummarizeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(index_md, encoding="utf-8")
    print(f"index saved -> {out_path}")
    log_event("index", session=doc.session_id, items=len(items), scope=args.scope, out=str(out_path), model=model)
    if args.locate:
        hits = [l for l in index_md.splitlines() if args.locate.lower() in l.lower()]
        if hits:
            print(f"matches for {args.locate!r}:")
            for h in hits:
                print(f"  {h.strip()}")
        else:
            print(f"no matches for {args.locate!r}")
    return 0


def cmd_ask(args) -> int:
    question = args.question
    store = asks_mod.load_ask(args.target)
    if store:
        print(f"continuing ask {store['id']} ({asks_mod._target_label(store['target'])}, turn {len(store['turns']) + 1})", file=sys.stderr)
    else:
        cand = Path(args.target)
        if cand.exists() and cand.is_file():
            target = asks_mod.resolve_file_target(cand)
        else:
            path = resolve_session(args.target)
            doc = load_rollout(path)
            target = asks_mod.resolve_session_target(doc, {"scope": args.scope, "selection": selection_kwargs(args)})
        store = {"id": asks_mod._new_id(), "created": None, "model": args.model or cfg["model"], "target": target, "turns": []}
        asks_mod.save_store(store)
        print(f"new ask session: {store['id']} ({asks_mod._target_label(target)})", file=sys.stderr)

    content = asks_mod.collect_content(store["target"], cfg)
    n_tok = asks_mod.count_text(content, cfg["encoding"])
    print(f"target material: ~{n_tok:,} tokens", file=sys.stderr)
    model = args.model or store.get("model") or cfg["model"]
    try:
        answer = asks_mod.ask_question(store, content, question, cfg, model)
    except SummarizeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    asks_mod.save_store(store)
    log_event("ask", session=store["target"].get("session_id") or store["target"].get("path"), ask_id=store["id"], turn=len(store["turns"]), material_tokens=n_tok, model=model)
    if args.json:
        print(json.dumps({"ask_id": store["id"], "turn": len(store["turns"]), "answer": answer}, indent=2, ensure_ascii=False))
    else:
        print(answer)
        print(f"\n[ask id: {store['id']} — follow up: cissor ask {store['id']} \"question\"]")
    return 0


def cmd_asks(args) -> int:
    if args.asks_cmd == "list":
        rows = asks_mod.list_asks()
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
            return 0
        if not rows:
            print("no ask sessions")
            return 0
        for r in rows:
            print(f"{r['id']}  turns={r['turns']}  {r['model']}  {r['target']}")
            if r["last_question"]:
                print(f"          last: {r['last_question']}")
        return 0
    store = asks_mod.load_ask(args.id)
    if not store:
        print(f"ask session not found: {args.id}")
        return 1
    if args.json:
        print(json.dumps(store, indent=2, ensure_ascii=False))
        return 0
    print(f"ask {store['id']}  target: {asks_mod._target_label(store['target'])}")
    for i, t in enumerate(store["turns"], 1):
        print(f"\n--- turn {i} ---\nQ: {t['q']}\nA: {t['a']}")
    return 0


def cmd_styles(args) -> int:
    if args.styles_cmd == "list":
        rows = available_styles()
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for name, src in rows.items():
                print(f"{name:20} {src}")
        return 0
    if args.styles_cmd == "show":
        print(get_style_prompt(args.name))
        return 0
    if args.styles_cmd == "edit":
        p = materialize(args.name) or style_file(args.name)
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("", encoding="utf-8")
        print(p)
        return 0
    if args.styles_cmd == "reset":
        p = reset_style(args.name)
        if p:
            print(f"reset {args.name} -> {p}")
        else:
            print(f"nothing to reset for {args.name!r}")
        return 0
    return 0


def cmd_log(args) -> int:
    if args.path:
        print(f"activity log: {activity_path()}")
        print(f"manifest:     {manifest_path()}")
        print(f"state dir:    {state_dir()}")
        print("tip: use bash/rg on the activity log file for deep dives instead of dumping it here")
        return 0
    events = read_events(limit=args.limit, session=args.session, channel=args.channel, project=args.project)
    if args.stats:
        print(json.dumps(stats(events), indent=2))
        return 0
    if args.json:
        print(json.dumps(events, indent=2, ensure_ascii=False))
        return 0
    if not events:
        print("no activity logged yet")
        return 0
    for e in events:
        extra = "  ".join(
            f"{k}={v}"
            for k, v in e.items()
            if k not in ("ts", "kind", "session", "chain", "project")
        )
        sess = f" [{e['session']}]" if e.get("session") else ""
        chan = f" ch={e['channel']}" if e.get("channel") else ""
        print(f"{e['ts']}  {e['kind']}{sess}{chan}  {extra}")
    return 0


def cmd_skill_install(args) -> int:
    dest = _skill_install_path()
    if dest.exists() and not args.force:
        print(f"skill already installed: {dest}")
        print("re-run with --force to overwrite")
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(_bundled_skill_text(), encoding="utf-8")
    print(f"skill installed: {dest}")
    print("agents will see it as 'cissor' on their next session")
    return 0


def cmd_skill_path(args) -> int:
    print(f"install: {_skill_install_path()}")
    print("bundled: package data (codex_cissor/skill/SKILL.md)")
    print("install with: cissor skill install | print to stdout: cissor skill print")
    return 0


def cmd_skill_print(args) -> int:
    print(_bundled_skill_text())
    return 0


def cmd_ui(args) -> int:
    from .webui import serve

    serve(host="127.0.0.1", port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_config(args) -> int:
    if args.config_cmd == "show":
        print(json.dumps(load_config(), indent=2))
    elif args.config_cmd == "path":
        print(f"config:   {config_path()}")
        print(f"manifest: {manifest_path()}")
        print(f"state:    {state_dir()}")
    elif args.config_cmd == "get":
        cfgd = load_config()
        print(cfgd.get(args.key, ""))
    elif args.config_cmd == "set":
        if args.key not in DEFAULT_CONFIG:
            print(f"unknown key {args.key!r}; valid keys: {', '.join(sorted(DEFAULT_CONFIG))}", file=sys.stderr)
            return 1
        save_config({args.key: args.value})
        print(f"saved {args.key} = {args.value} -> {config_path()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    epilog = """examples:
  cissor list                                see sessions + registered forks
  cissor inspect latest                      what is eating my context window?
  cissor fork latest --channel my-diet       start a draft fork (returns the fork id)
  cissor edit <fork-id> trim-outputs --all --min-tokens 400   selective output stubs
  cissor extract <fork-id> --turns 3-9 --out span.md --evict --with-summary
  cissor edit <fork-id> replace --turns 1-20 --style index    summarize old turns in place
  cissor validate <fork-id> && cissor publish <fork-id>          gate, then canonicalize
  codex resume <published-id>              the user resumes the new session
  cissor index <session> --locate pricing    where was X discussed?
  cissor ask big-file.json "schema?"         query oversized material via another LLM
see also: cissor <command> --help; fork discipline and rules: cissor skill file / README"""
    ap = argparse.ArgumentParser(
        prog="cissor",
        description="Codex context manager: inspect, summarize, fork and safely edit Codex sessions",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--version",
        action="version",
        version="codex-cissor " + _version(),
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="list codex sessions (newest first)")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("inspect", help="token breakdown of a session")
    add_session_arg(p)
    add_selection_args(p)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("show", help="print the actual content of a selection")
    add_session_arg(p)
    add_selection_args(p)
    p.add_argument("--max-chars", type=int, default=4000)
    p.add_argument("--no-outputs", action="store_true", help="skip tool output items")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("history", help="list compaction points and what they hide (chain-aware for paginated threads)")
    add_session_arg(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-chain", action="store_true", help="only look at the given page, not the paginated chain")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("summarize", help="summarize a selection with an LLM (read-only)")
    add_session_arg(p)
    add_selection_args(p)
    p.add_argument("--style", default="index", help="any style name (see `cissor styles list`)")
    p.add_argument("--prompt", default=None, help="custom one-off summarization prompt (overrides --style)")
    p.add_argument("--prompt-file", default=None, help="custom prompt from a file (overrides --style)")
    p.add_argument("--model", default=None)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_summarize)

    p = sub.add_parser("index", help="generate (or query) a turn-range event index for a session")
    add_session_arg(p)
    add_selection_args(p)
    p.add_argument("--locate", default=None, help="find matching index entries (uses existing index if present)")
    p.add_argument("--out", default=None, help="where to store the index (default: cissor state)")
    p.add_argument("--model", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("export", help="export a session (or selection) to markdown")
    add_session_arg(p)
    add_selection_args(p)
    p.add_argument("--strategy", choices=["transcript", "chronicle", "index-only"], default="transcript")
    p.add_argument("--out", default=None, help="write to file instead of stdout")
    p.add_argument("--chronicle-dir", default=None, help="chronicle strategy: write numbered segment + maintain INDEX.md per the chronicle skill layout")
    p.add_argument("--include-reasoning", action="store_true")
    p.add_argument("--no-outputs", action="store_true")
    p.add_argument("--include-developer", action="store_true", help="include developer/system context messages (excluded by default)")
    p.add_argument("--include-synthetic", action="store_true", help="include synthetic user context (<environment_context> etc., excluded by default)")
    p.add_argument("--max-item-chars", type=int, default=0, help="truncate each item in transcript export (0 = no limit)")
    p.add_argument("--model", default=None)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("extract", help="extract a selection to a file; optionally evict it from a fork leaving a pointer")
    add_session_arg(p)
    add_selection_args(p)
    p.add_argument("--out", required=True, help="file to write the extracted content to")
    p.add_argument("--format", choices=["md", "json", "raw"], default="md")
    p.add_argument("--evict", action="store_true", help="also remove the selection from the session, leaving a pointer message (forks only)")
    p.add_argument("--with-summary", action="store_true", help="include an LLM summary inside the eviction pointer")
    p.add_argument("--summary-style", default="key-points")
    p.add_argument("--prompt", default=None, help="custom prompt for the pointer summary")
    p.add_argument("--prompt-file", default=None)
    p.add_argument("--model", default=None)
    p.add_argument("--force", action="store_true", help="evict even when the span looks over-broad (>60%% of scope or >150k tokens)")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("ask", help="ask a question about an oversized target (file or session) via another LLM; stateful")
    p.add_argument("target", help="file path, session ref, or existing ask id")
    p.add_argument("question", help="the question (quote it)")
    add_selection_args(p)
    p.add_argument("--model", default=None, help="override ask model (use a large-context model)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("asks", help="list or show ask sessions")
    asub = p.add_subparsers(dest="asks_cmd", required=True)
    alist = asub.add_parser("list")
    alist.add_argument("--json", action="store_true")
    alist.set_defaults(func=cmd_asks)
    ashow = asub.add_parser("show")
    ashow.add_argument("id")
    ashow.add_argument("--json", action="store_true")
    ashow.set_defaults(func=cmd_asks)

    p = sub.add_parser("fork", help="fork a session into an editable draft copy (agent-invoked; returns the fork id)")
    add_session_arg(p)
    p.add_argument("--name", default=None)
    p.add_argument("--suffix", default=None)
    p.add_argument("--channel", default=None, help="stable grouping id (defaults: parent fork's channel, else source session id)")
    p.add_argument("--flatten", action="store_true", help="merge the thread's whole paginated chain into this single-page fork")
    p.add_argument(
        "--from-compaction",
        dest="from_compaction",
        default=None,
        help="with --flatten: keep only from the Nth chain compaction ('last' allowed); drops everything before it",
    )
    p.add_argument(
        "--archive",
        default=None,
        help="with --flatten --from-compaction: write the dropped records to this markdown file instead of losing them",
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_fork)

    p = sub.add_parser("forks", help="list registered forks and their channels/lineage/status")
    p.add_argument("--channel", default=None, help="filter by channel")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_forks)

    edit = sub.add_parser("edit", help="edit a fork draft (originals are never edited; requires the explicit fork id)")
    add_session_arg(edit)
    edit.add_argument("--scope", choices=["auto", "post-compact", "full"], default="auto")
    esub = edit.add_subparsers(dest="edit_cmd", required=True)

    p = esub.add_parser("drop", help="delete selected items/turns (keeps call/output pairing)")
    add_selection_args(p, with_scope=False)
    p.set_defaults(func=cmd_edit_drop)

    p = esub.add_parser("replace", help="replace selection with a summary message")
    add_selection_args(p, with_scope=False)
    p.add_argument("--style", default=None, help="any style name (see `cissor styles list`)")
    p.add_argument("--prompt", default=None, help="custom one-off summarization prompt")
    p.add_argument("--prompt-file", default=None)
    p.add_argument("--summary-file", default=None)
    p.add_argument("--summary-text", default=None)
    p.add_argument("--model", default=None)
    p.set_defaults(func=cmd_edit_replace)

    p = esub.add_parser("trim-outputs", help="truncate tool output contents, keeping a stub")
    add_selection_args(p, with_scope=False)
    p.add_argument("--keep-chars", type=int, default=400)
    p.add_argument("--min-tokens", type=int, default=None)
    p.set_defaults(func=cmd_edit_trim_outputs)

    p = esub.add_parser("trim-inputs", help="truncate tool call arguments/inputs, keeping a stub")
    add_selection_args(p, with_scope=False)
    p.add_argument("--keep-chars", type=int, default=400)
    p.add_argument("--min-tokens", type=int, default=None)
    p.set_defaults(func=cmd_edit_trim_inputs)

    p = esub.add_parser("uncompact", help="remove a compacted record to restore pre-compaction history")
    p.add_argument("--which", choices=["last", "first", "all"], default="last")
    p.set_defaults(func=cmd_edit_uncompact)

    p = esub.add_parser("heal", help="trim the last N items just before a compaction boundary (pair-complete; shrinks resume ingestion)")
    p.add_argument("--compact", dest="before_compact", type=int, default=0, help="1-based compaction point (default: last)")
    p.add_argument("--count", type=int, default=10, help="how many trailing items to remove (default 10)")
    p.add_argument("--force", action="store_true", help="override the replay safety check")
    p.set_defaults(func=cmd_edit_heal)

    p = esub.add_parser("transplant", help="copy a span from another session into this fork (pairs kept intact, appended at end)")
    p.add_argument("--from", dest="source", required=True, help="source session (any session ref; read-only)")
    add_selection_args(p, with_scope=False)
    p.set_defaults(func=cmd_edit_transplant)

    p = esub.add_parser("inject", help="inject a whole document/message as a new turn at the end of this fork")
    p.add_argument("--file", default=None, help="file whose contents become the injected message")
    p.add_argument("--text", default=None, help="inline text to inject")
    p.add_argument("--role", choices=["user", "developer", "assistant"], default="user")
    p.add_argument("--label", default="injected_context", help="wrapper tag name, e.g. project_notes")
    p.set_defaults(func=cmd_edit_inject)

    p = sub.add_parser("publish", help="validate a finished fork and copy it into the canonical sessions tree")
    p.add_argument("fork", help="fork id/prefix/name")
    p.add_argument("--open", action="store_true", help="after publishing, launch `codex resume <id>` in the fork's project cwd")
    p.add_argument("--republish", action="store_true", help="allow publishing a fork that was already published")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("validate", help="check a session file for structural problems")
    add_session_arg(p)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("styles", help="manage summarization style prompts (editable files)")
    ssub = p.add_subparsers(dest="styles_cmd", required=True)
    slist = ssub.add_parser("list")
    slist.add_argument("--json", action="store_true")
    slist.set_defaults(func=cmd_styles)
    sshow = ssub.add_parser("show")
    sshow.add_argument("name")
    sshow.set_defaults(func=cmd_styles)
    sedit = ssub.add_parser("edit")
    sedit.add_argument("name")
    sedit.set_defaults(func=cmd_styles)
    sreset = ssub.add_parser("reset")
    sreset.add_argument("name")
    sreset.set_defaults(func=cmd_styles)

    p = sub.add_parser("log", help="show cissor activity log (traceability)")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--session", default=None, help="filter by session id/substring")
    p.add_argument("--channel", default=None, help="filter by fork channel")
    p.add_argument("--project", default=None, help="filter by project cwd substring")
    p.add_argument("--stats", action="store_true", help="compact aggregate instead of raw lines")
    p.add_argument("--path", action="store_true", help="just print the log/manifest file paths (grep them with bash)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_log)

    p = sub.add_parser("ui", help="launch the local web UI for visual context surgery")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("skill", help="install the bundled agent skill (SKILL.md) for Codex")
    sksub = p.add_subparsers(dest="skill_cmd", required=True)
    skinst = sksub.add_parser("install", help="copy the bundled SKILL.md to ~/.codex/skills/cissor/")
    skinst.add_argument("--force", action="store_true")
    skinst.set_defaults(func=cmd_skill_install)
    skpath = sksub.add_parser("path", help="show where the skill installs")
    skpath.set_defaults(func=cmd_skill_path)
    skprint = sksub.add_parser("print", help="print the SKILL.md to stdout")
    skprint.set_defaults(func=cmd_skill_print)

    p = sub.add_parser("config", help="view/set cissor configuration")
    csub = p.add_subparsers(dest="config_cmd", required=True)
    csub.add_parser("show")
    csub.add_parser("path")
    g = csub.add_parser("get")
    g.add_argument("key")
    s = csub.add_parser("set")
    s.add_argument("key")
    s.add_argument("value")
    p.set_defaults(func=cmd_config)

    return ap


def main(argv: list[str] | None = None) -> int:
    global cfg
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    cfg = load_config()
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except RolloutError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except SystemExit as e:
        if isinstance(e.code, str):
            print(f"error: {e.code}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    sys.exit(main())
