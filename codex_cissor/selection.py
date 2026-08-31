from __future__ import annotations

from dataclasses import dataclass

from .rollout import Item, Rollout


@dataclass
class Selection:
    item_nos: list[int]

    def ordered_items(self, items: list[Item]) -> list[Item]:
        by_no = {it.item_no: it for it in items}
        return [by_no[n] for n in sorted(self.item_nos)]


def parse_num_list(spec: str, upper: int, what: str) -> list[int]:
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            try:
                lo, hi = int(a), int(b)
            except ValueError:
                raise SystemExit(f"invalid {what} range: {part!r}")
            if lo < 1 or hi > upper or lo > hi:
                raise SystemExit(f"{what} range {part!r} out of bounds (1..{upper})")
            out.update(range(lo, hi + 1))
        else:
            try:
                n = int(part)
            except ValueError:
                raise SystemExit(f"invalid {what}: {part!r}")
            if n < 1 or n > upper:
                raise SystemExit(f"{what} {n} out of bounds (1..{upper})")
            out.add(n)
    return sorted(out)


def resolve_selection(
    doc: Rollout,
    items: list[Item],
    turns: str | None = None,
    item_spec: str | None = None,
    from_text: str | None = None,
    to_text: str | None = None,
    turn_from_text: str | None = None,
    turn_to_text: str | None = None,
    all_items: bool = False,
) -> Selection:
    upper = items[-1].item_no if items else 0
    nos: set[int] = set()

    if all_items:
        nos.update(it.item_no for it in items)
    if turns:
        turn_nos = set(parse_num_list(turns, max((it.turn_no for it in items), default=0), "turn"))
        nos.update(it.item_no for it in items if it.turn_no in turn_nos)
    if item_spec:
        nos.update(parse_num_list(item_spec, upper, "item"))

    def find(text: str, first: bool) -> Item | None:
        matches = [it for it in items if text.lower() in it.text.lower()]
        if not matches:
            raise SystemExit(f"text anchor not found: {text!r}")
        return matches[0] if first else matches[-1]

    if turn_from_text and turn_to_text:
        tlo = find(turn_from_text, True).turn_no
        thi = find(turn_to_text, False).turn_no
        if tlo > thi:
            raise SystemExit("turn-from-text match comes after turn-to-text match")
        nos.update(it.item_no for it in items if tlo <= it.turn_no <= thi)
    elif turn_from_text:
        start = find(turn_from_text, True)
        nos.update(it.item_no for it in items if it.turn_no >= start.turn_no)
    elif turn_to_text:
        end = find(turn_to_text, False)
        nos.update(it.item_no for it in items if it.turn_no <= end.turn_no)

    if from_text and to_text:
        lo = find(from_text, True).item_no
        hi = find(to_text, False).item_no
        if lo > hi:
            raise SystemExit("from-text match comes after to-text match")
        nos.update(range(lo, hi + 1))
    elif from_text:
        start = find(from_text, True)
        nos.update(it.item_no for it in items if it.item_no >= start.item_no)
    elif to_text:
        end = find(to_text, False)
        nos.update(it.item_no for it in items if it.item_no <= end.item_no)

    if not nos:
        raise SystemExit("empty selection: pass --turns, --items, --from-text/--to-text, or --all")
    if any(n > upper for n in nos):
        raise SystemExit(f"item numbers out of bounds (1..{upper})")
    return Selection(item_nos=sorted(nos))
