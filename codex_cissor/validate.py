from __future__ import annotations

from .rollout import Rollout, ValidationIssue


def validate(doc: Rollout) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if doc.meta is None:
        issues.append(ValidationIssue("error", "missing session_meta record"))
    elif not doc.meta.get("id"):
        issues.append(ValidationIssue("error", "session_meta has no id"))

    for r in doc.records:
        if r.type == "response_item" and not (r.payload or {}).get("type"):
            issues.append(ValidationIssue("error", f"line {r.idx + 1}: response_item payload missing 'type'"))
        if r.type == "compacted":
            rh = (r.payload or {}).get("replacement_history")
            if rh is not None and not isinstance(rh, list):
                issues.append(ValidationIssue("error", f"line {r.idx + 1}: compacted replacement_history is not a list"))
            elif isinstance(rh, list):
                for j, entry in enumerate(rh):
                    if not isinstance(entry, dict) or not entry.get("type"):
                        issues.append(
                            ValidationIssue("error", f"line {r.idx + 1}: replacement_history entry {j} missing 'type'")
                        )

    items = doc.build_items()

    call_ids: dict[str, int] = {}
    output_ids: dict[str, int] = {}
    for it in items:
        if it.is_call:
            call_ids.setdefault(it.call_id, 0)
            call_ids[it.call_id] += 1
        elif it.is_call_output:
            output_ids.setdefault(it.call_id, 0)
            output_ids[it.call_id] += 1

    for cid in sorted(set(call_ids) | set(output_ids)):
        n_call, n_out = call_ids.get(cid, 0), output_ids.get(cid, 0)
        if n_call and not n_out:
            issues.append(ValidationIssue("error", f"call {cid} has no output in effective context"))
        if n_out and not n_call:
            issues.append(ValidationIssue("error", f"output {cid} has no call in effective context"))

    for i, it in enumerate(items):
        if it.type == "reasoning":
            nxt = items[i + 1] if i + 1 < len(items) else None
            if nxt is None or nxt.type == "reasoning":
                issues.append(
                    ValidationIssue(
                        "warning",
                        f"item {it.item_no}: reasoning item is followed by {nxt.type if nxt else 'nothing'} "
                        f"(reasoning should be immediately followed by its message/call)",
                    )
                )

    user_msgs = [it for it in items if it.type == "message" and it.role == "user"]
    if not user_msgs:
        issues.append(ValidationIssue("warning", "no user messages remain in effective context"))

    compacted = doc.compacted_records
    if len(compacted) > 1:
        issues.append(
            ValidationIssue("info", f"{len(compacted)} compacted records present; effective context starts after the last one")
        )

    blank = [w for w in doc.load_warnings if "blank line" in w]
    if blank:
        issues.append(ValidationIssue("warning", f"{len(blank)} blank lines in file"))

    return issues
