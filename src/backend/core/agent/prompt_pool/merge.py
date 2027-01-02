"""Three-way merge of a prompt version: what an editor loaded, what they saved, what is stored now.

Editors load a version, edit for a while and save it whole. When someone else saved the
same version in between, both edits are combined instead of one replacing the other:

1. by part (``part_id``): a part only one side changed takes that side's change, including
   adding or removing the part;
2. by line inside a part both sides changed, the way ``git merge`` combines a file;
3. only where both sides changed the same lines (or the same field) does the later save win.
   Those places are reported as conflicts so the caller can keep the other side's text.

Conflict markers are never written: a prompt goes live as soon as it is saved.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Sequence, Tuple

PART_FIELDS = ("display_name", "sort_order", "is_enabled")


@dataclass
class MergeResult:
    name: Optional[str]
    description: Optional[str]
    parts: List[Dict[str, Any]]
    #: Where both sides changed the same thing and the later save won: ``{"part_id", "field"}``
    #: (``part_id`` is None for the version's name / description).
    conflicts: List[Dict[str, Any]] = field(default_factory=list)


def _pick(base: Any, mine: Any, theirs: Any) -> Tuple[Any, bool]:
    """Scalar three-way pick; returns (value, conflicted)."""
    if mine == theirs or mine == base:
        return theirs, False
    if theirs == base:
        return mine, False
    return mine, True


def _hunks(base: Sequence[str], other: Sequence[str]) -> List[Tuple[int, int, List[str]]]:
    """Changes from ``base`` to ``other`` as (base_start, base_end, replacement lines)."""
    matcher = SequenceMatcher(a=base, b=other, autojunk=False)
    return [
        (i1, i2, list(other[j1:j2]))
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]


def _overlaps(a: Tuple[int, int, List[str]], b: Tuple[int, int, List[str]]) -> bool:
    """Whether two hunks touch the same base lines.

    Two replacements clash when their base ranges intersect. An insertion clashes with a
    replacement that starts or ends at its position, and with another insertion at the
    same position, because the order of the inserted lines cannot be decided.
    """
    (s1, e1, _), (s2, e2, _) = a, b
    if s1 == e1 and s2 == e2:
        return s1 == s2
    if s1 == e1:
        return s2 <= s1 <= e2
    if s2 == e2:
        return s1 <= s2 <= e1
    return s1 < e2 and s2 < e1


def merge_text(base: str, mine: str, theirs: str) -> Tuple[str, bool]:
    """Line-level three-way merge. Overlapping changes take ``mine``; returns (text, conflicted)."""
    if mine == theirs or theirs == base:
        return mine, False
    if mine == base:
        return theirs, False
    base_lines = base.splitlines(keepends=True)
    mine_hunks = [(*h, "mine") for h in _hunks(base_lines, mine.splitlines(keepends=True))]
    theirs_hunks = [(*h, "theirs") for h in _hunks(base_lines, theirs.splitlines(keepends=True))]

    # Group hunks that overlap (transitively) into regions; a region touched by both sides
    # whose replacements differ is a conflict, resolved in favour of the later save (mine).
    events = sorted(mine_hunks + theirs_hunks, key=lambda h: (h[0], h[1]))
    regions: List[List[tuple]] = []
    for hunk in events:
        if regions and any(_overlaps(hunk[:3], other[:3]) for other in regions[-1]):
            regions[-1].append(hunk)
        else:
            regions.append([hunk])

    out: List[str] = []
    cursor = 0
    conflicted = False
    for region in regions:
        start = min(h[0] for h in region)
        end = max(h[1] for h in region)
        out.extend(base_lines[cursor:start])
        sides = {h[3] for h in region}
        if len(sides) == 1:
            out.extend(_apply(base_lines, start, end, region))
        else:
            mine_part = _apply(base_lines, start, end, [h for h in region if h[3] == "mine"])
            theirs_part = _apply(base_lines, start, end, [h for h in region if h[3] == "theirs"])
            if mine_part != theirs_part:
                conflicted = True
            out.extend(mine_part)
        cursor = end
    out.extend(base_lines[cursor:])
    return "".join(out), conflicted


def _apply(base_lines: Sequence[str], start: int, end: int, hunks: List[tuple]) -> List[str]:
    """One side's version of base lines [start, end)."""
    out: List[str] = []
    cursor = start
    for h in sorted(hunks, key=lambda h: (h[0], h[1])):
        out.extend(base_lines[cursor : h[0]])
        out.extend(h[2])
        cursor = h[1]
    out.extend(base_lines[cursor:end])
    return out


def _by_id(parts: Optional[Sequence[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for p in parts or []:
        pid = (p.get("part_id") or "").strip()
        if pid:
            out[pid] = p
    return out


def _merge_part(
    pid: str,
    base: Optional[Dict[str, Any]],
    mine: Optional[Dict[str, Any]],
    theirs: Optional[Dict[str, Any]],
    conflicts: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Merge one part; None means the part is removed."""
    if mine is None and theirs is None:
        return None
    if mine is None:  # I removed it (or never had it)
        if base is None or theirs == base:
            return None if base is not None else theirs
        conflicts.append({"part_id": pid, "field": "removed"})  # they edited what I removed
        return None
    if theirs is None:
        if base is None or mine == base:
            return None if base is not None else mine
        conflicts.append({"part_id": pid, "field": "removed"})  # I edited what they removed
        return mine
    base = base or {"part_id": pid, "content": ""}
    merged = {**theirs, **{k: v for k, v in mine.items() if k not in theirs}}
    text, clash = merge_text(
        base.get("content") or "", mine.get("content") or "", theirs.get("content") or ""
    )
    merged["content"] = text
    if clash:
        conflicts.append({"part_id": pid, "field": "content"})
    for key in PART_FIELDS:
        if key in mine or key in theirs:
            value, clash = _pick(base.get(key), mine.get(key), theirs.get(key))
            merged[key] = value
            if clash:
                conflicts.append({"part_id": pid, "field": key})
    merged["part_id"] = pid
    return merged


def merge_version(
    base: Dict[str, Any], mine: Dict[str, Any], theirs: Dict[str, Any]
) -> MergeResult:
    """Merge whole versions given as ``{name, description, parts}``.

    ``name`` / ``description`` of ``mine`` may be None (not being changed).
    Part order follows ``theirs``, then parts only ``mine`` added, in ``mine``'s order;
    callers that sort by ``sort_order`` see the merged sort orders.
    """
    conflicts: List[Dict[str, Any]] = []
    name = description = None
    for key in ("name", "description"):
        if mine.get(key) is None:
            continue
        value, clash = _pick(base.get(key), mine.get(key), theirs.get(key))
        if clash:
            conflicts.append({"part_id": None, "field": key})
        if key == "name":
            name = value
        else:
            description = value

    b, m, t = _by_id(base.get("parts")), _by_id(mine.get("parts")), _by_id(theirs.get("parts"))
    order = list(t) + [pid for pid in m if pid not in t]
    parts = []
    for pid in order:
        merged = _merge_part(pid, b.get(pid), m.get(pid), t.get(pid), conflicts)
        if merged is not None:
            parts.append(merged)
    return MergeResult(name=name, description=description, parts=parts, conflicts=conflicts)
