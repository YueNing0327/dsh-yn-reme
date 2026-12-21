"""Self-contained Cost-Aware 12-Slot Stage Allocation & Zero-Regression Guard.

Components:
1. `stages_allocate`: Keep one primary source per nominated stage before extending details,
   deferring exact retellings while preserving distinct temporal anchors.
2. `estimate_role_costs` / `exact_role_cost`: Pre-selection whole-role token accounting
   without double-counting shared physical roles.
3. `allocate_cost_aware`: Budget-aware 12-slot allocator that prevents fit-regime cases
   from crossing the 4,500-token cliff via redundant-slot replacement, while adopting
   stage allocation on already-overflowing cases for downstream RAAP-v1 rescue.
4. `apply_zero_regression_guard`: Deterministic zero-regression gate that accepts a
   candidate packet only if zero previously visible characters/roles are lost and at least
   one newly complete physical turn is gained.

Pure local, deterministic, zero external path dependencies, zero dirty wordlists.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import re
from typing import Any, Callable
import unicodedata

DEFAULT_LIMIT = 12
DEFAULT_BUDGET = 4500
HEAD = "【相关记忆】\n"
DEFAULT_ROLE_LABELS = {"user": "用户：", "assistant": "助手："}

_WORDS_RE = re.compile(r"[^\W_]+", re.UNICODE)
_RELATIVE_RE = re.compile(
    r"\b(?:today|yesterday|tomorrow|ago|last|next|this|now|earlier|later)\b"
    r"|今天|昨天|明天|上周|下周|上个月|下个月|刚才|现在|之前|之后",
    re.IGNORECASE,
)


def _require(ok: bool, msg: str = "validation failed") -> None:
    if not ok:
        raise ValueError(msg)


def _signature(text: str, timestamp: Any) -> tuple[str, Any] | None:
    """Only merge explicit repeats. Different values or temporal anchors stay distinct."""
    value = unicodedata.normalize("NFKC", text).casefold()
    words = tuple(_WORDS_RE.findall(value))
    if sum(map(len, words)) < 12 or value.rstrip().endswith(("?", "？")):
        return None
    exact = " ".join(value.split()).rstrip(".!。！")
    return exact, timestamp if _RELATIVE_RE.search(value) else None


def stages_features(slot: int, block: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized role/span features for one candidate slot block."""
    user: list[tuple[int, str]] = []
    roles: set[str] = set()
    ranges: list[tuple[tuple[int, str, Any], int, int]] = []
    for piece in block["pieces"]:
        role = piece["role"]
        start, end = piece["span"]
        if (
            role not in ("user", "assistant")
            or piece["turn_id"] != block["turn"]
            or type(start) is not int
            or type(end) is not int
            or not 0 <= start < end
        ):
            raise ValueError("unbound physical source")
        roles.add(role)
        identity = (piece["turn_id"], role, piece["message_index"])
        ranges.append((identity, start, end))
        if role == "user":
            user.append((start, piece.get("text") or ""))
    if not roles:
        raise ValueError("empty original slot")
    text = " ".join(v for _, v in sorted(user)) if all(v for _, v in user) else ""
    signature = _signature(text, block.get("known_at")) if text else None
    return dict(
        slot=slot,
        roles=roles,
        ranges=ranges,
        signature=signature,
        user_size=sum(end - start for key, start, end in ranges if key[1] == "user"),
    )


def _uncovered(candidate: dict[str, Any], selected: list[dict[str, Any]]) -> Counter[str]:
    fresh: Counter[str] = Counter()
    for key, start, end in candidate["ranges"]:
        cursor = start
        intervals = sorted(
            (left, right)
            for record in selected
            for other, left, right in record["ranges"]
            if other == key
        )
        for left, right in intervals:
            if left >= end:
                break
            if right <= cursor:
                continue
            fresh[key[1]] += max(0, left - cursor)
            cursor = max(cursor, right)
        fresh[key[1]] += max(0, end - cursor)
    return fresh


def stages_allocate(
    groups: tuple[tuple[int, ...], ...],
    limit: int = DEFAULT_LIMIT,
    *,
    blocks: dict[int, dict[str, Any]],
) -> tuple[int, ...]:
    """Keep one primary source per nominated stage before extending its details."""
    if type(limit) is not int or not 0 <= limit <= DEFAULT_LIMIT:
        raise ValueError("invalid original slot budget")
    if type(groups) is not tuple or any(type(g) is not tuple or not g for g in groups):
        raise ValueError("ordered, nonempty groups required")
    flat = tuple(slot for group in groups for slot in group)
    if any(type(s) is not int or s < 0 for s in flat) or len(set(flat)) != len(flat):
        raise ValueError("invalid physical slot")
    if len(flat) <= limit or not limit:
        return flat[:limit]

    records = {slot: stages_features(slot, blocks[slot]) for slot in flat}
    for group in groups:
        if len({blocks[slot]["turn"] for slot in group}) != 1:
            raise ValueError("mixed source group")
    owner = {slot: index for index, group in enumerate(groups) for slot in group}

    heads: list[int] = []
    signatures: set[tuple[str, Any]] = set()
    repeats: set[int] = set()
    for index, group in enumerate(groups):
        def primary(slot: int):
            record = records[slot]
            return (
                "user" in record["roles"],
                record["signature"] not in signatures,
                len(record["roles"]),
                record["user_size"],
            )

        head = max(group, key=primary)
        heads.append(head)
        sig = records[head]["signature"]
        if sig is not None and sig in signatures:
            repeats.add(index)
        elif sig is not None:
            signatures.add(sig)

    ordered = sorted(range(len(groups)), key=lambda idx: idx in repeats)
    primary_slots = tuple(heads[idx] for idx in sorted(ordered[:limit]))
    selected = set(primary_slots)

    while len(selected) < limit:
        def gain(slot: int):
            idx = owner[slot]
            prior = [records[n] for n in groups[idx] if n in selected]
            existing = set().union(*(rec["roles"] for rec in prior)) if prior else set()
            fresh = _uncovered(records[slot], prior)
            extra_user = fresh["user"] > 0
            new_speaker = bool(records[slot]["roles"] - existing)
            return (bool(sum(fresh.values())), idx not in repeats, extra_user, new_speaker, fresh["user"])

        selected.add(max((slot for slot in flat if slot not in selected), key=gain))

    first = tuple(group[0] for group in groups[:limit])
    control = (first + tuple(slot for group in groups for slot in group[1:]))[:limit]
    if selected == set(control):
        return control
    return primary_slots + tuple(slot for slot in flat if slot in selected and slot not in primary_slots)


def _row(turns: Any, number: int) -> dict[str, Any]:
    _require(type(number) is int and number > 0, "unbound whole-role cost")
    row = turns[number] if isinstance(turns, dict) else turns[number - 1]
    _require(
        row["id"] == number
        and all(row.get(field, True) is True for field in ("allowed", "authorized"))
        and not any(row.get(field) for field in ("revoked", "denied", "withdrawn", "deleted", "private")),
        "unbound whole-role cost",
    )
    return row


def _line(turns: Any, key: tuple[int, str], role_labels: dict[str, str]) -> str:
    number, role = key
    row = _row(turns, number)
    _require(
        role in role_labels
        and type(row[role + "_index"]) is int
        and bool(row[role].strip())
        and row.get(role + "_allowed", True) is True
        and row.get(role + "_authorized", True) is True
        and not any(row.get(role + suffix) for suffix in ("_withdrawn", "_revoked")),
        "unbound whole-role cost",
    )
    return f'[{row["time"]}] {role_labels[role]}' + row[role]


def exact_role_cost(
    roles: set[tuple[int, str]] | tuple[tuple[int, str], ...],
    *,
    turns: Any,
    count_tokens: Callable[[str], int],
    contract: str,
    reserved_roles: tuple[tuple[int, str], ...] = (),
    role_labels: dict[str, str] | None = None,
) -> int:
    """Count exact token cost of the whole-role union."""
    labels = role_labels or DEFAULT_ROLE_LABELS
    keys = sorted(set(roles) | set(reserved_roles), key=lambda k: (k[0], k[1] == "assistant"))
    body = HEAD + "".join(_line(turns, k, labels) + "\n\n" for k in keys) + contract if keys else ""
    return count_tokens(body)


def estimate_role_costs(
    groups: tuple[tuple[int, ...], ...],
    blocks: dict[int, dict[str, Any]],
    *,
    turns: Any,
    count_tokens: Callable[[str], int],
    contract: str,
    reserved_roles: tuple[tuple[int, str], ...] = (),
    role_labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Pre-selection role charges without double-counting shared physical roles."""
    labels = role_labels or DEFAULT_ROLE_LABELS
    reserved = set(reserved_roles)
    keys: set[tuple[int, str]] = set()
    seen: set[int] = set()
    for group in groups:
        _require(bool(group) and len({blocks[s]["turn"] for s in group}) == 1, "unbound whole-role cost")
        for slot in group:
            _require(slot not in seen and type(slot) is int, "unbound whole-role cost")
            seen.add(slot)
            block = blocks[slot]
            number = block["turn"]
            row = _row(turns, number)
            _require(block.get("known_at", row["time"]) == row["time"], "unbound whole-role cost")
            for piece in block["pieces"]:
                role = piece["role"]
                _require(
                    role in labels
                    and piece["turn_id"] == number
                    and piece["message_index"] == row[role + "_index"]
                    and piece.get("session", row.get("session")) == row.get("session")
                    and piece.get("position", row.get("position")) == row.get("position"),
                    "unbound whole-role cost",
                )
                start, stop = piece["span"]
                raw = row[role]
                if "text" in piece:
                    _require(0 <= start < stop <= len(raw) and raw[start:stop] == piece["text"], "span mismatch")
                    sample = piece["text"]
                else:
                    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
                    _require(
                        0 <= start < stop <= len(normalized)
                        and sha256(raw.encode("utf8")).hexdigest() == piece["source_sha256"],
                        "source hash mismatch",
                    )
                    sample = normalized[start:stop]
                    _require(sha256(sample.encode("utf8")).hexdigest() == piece["slice_sha256"], "slice hash mismatch")
                if sample.strip():
                    keys.add((number, role))
    fixed = count_tokens(HEAD) + count_tokens(contract)
    fixed += sum(count_tokens(_line(turns, k, labels) + "\n\n") for k in reserved)
    costs = {k: 0 if k in reserved else count_tokens(_line(turns, k, labels) + "\n\n") for k in sorted(keys)}
    return dict(cost_by_role=costs, reserve_tokens=fixed, reserved_roles=tuple(sorted(reserved)))


def _slot_roles(block: dict[str, Any]) -> frozenset[tuple[int, str]]:
    roles: set[tuple[int, str]] = set()
    turn = block["turn"]
    for piece in block["pieces"]:
        role = piece["role"]
        if role in ("user", "assistant") and piece["turn_id"] == turn:
            text = piece.get("text")
            if text is None or text.strip():
                roles.add((turn, role))
    return frozenset(roles)


def _rank_stage_heads(
    groups: tuple[tuple[int, ...], ...],
    blocks: dict[int, dict[str, Any]],
) -> list[tuple[int, int, bool]]:
    flat = tuple(slot for group in groups for slot in group)
    records = {slot: stages_features(slot, blocks[slot]) for slot in flat}
    heads: list[int] = []
    signatures: set[tuple[str, Any]] = set()
    repeats: set[int] = set()
    for index, group in enumerate(groups):
        def primary(slot: int):
            rec = records[slot]
            return (
                "user" in rec["roles"],
                rec["signature"] not in signatures,
                len(rec["roles"]),
                rec["user_size"],
            )

        head = max(group, key=primary)
        heads.append(head)
        sig = records[head]["signature"]
        if sig is not None and sig in signatures:
            repeats.add(index)
        elif sig is not None:
            signatures.add(sig)
    ordered_indices = sorted(range(len(groups)), key=lambda idx: (idx in repeats, idx))
    return [(idx, heads[idx], idx in repeats) for idx in ordered_indices]


def _redundant_slots(
    slots: tuple[int, ...],
    slot_roles_map: dict[int, frozenset[tuple[int, str]]],
) -> list[int]:
    role_counts: Counter[tuple[int, str]] = Counter()
    for s in slots:
        for r in slot_roles_map[s]:
            role_counts[r] += 1
    redundant: list[int] = []
    for s in reversed(slots):
        roles = slot_roles_map[s]
        if all(role_counts[r] > 1 for r in roles):
            redundant.append(s)
            for r in roles:
                role_counts[r] -= 1
    return redundant


def allocate_cost_aware(
    groups: tuple[tuple[int, ...], ...],
    limit: int = DEFAULT_LIMIT,
    *,
    blocks: dict[int, dict[str, Any]],
    turns: Any,
    count_tokens: Callable[[str], int],
    contract: str,
    budget: int = DEFAULT_BUDGET,
    reserved_roles: tuple[tuple[int, str], ...] = (),
    headroom: int = 0,
    baseline_slots: tuple[int, ...] | None = None,
    preserve_baseline_roles: bool = True,
    allow_stages_on_overflow: bool = True,
    role_labels: dict[str, str] | None = None,
    return_audit: bool = False,
):
    """Cost-aware 12-slot allocation preventing fit-regime cliff crossings."""
    if type(limit) is not int or not 0 <= limit <= DEFAULT_LIMIT:
        raise ValueError("invalid original slot budget")
    if type(groups) is not tuple or any(type(g) is not tuple or not g for g in groups):
        raise ValueError("ordered, nonempty groups required")
    flat = tuple(slot for group in groups for slot in group)
    if any(type(s) is not int or s < 0 for s in flat) or len(set(flat)) != len(flat):
        raise ValueError("invalid physical slot")

    effective_budget = budget - headroom
    baseline = flat[:limit] if baseline_slots is None else tuple(baseline_slots)

    if len(flat) <= limit or not limit:
        out = flat[:limit]
        if return_audit:
            return out, dict(regime="trivial", changed=False, base_cost=0, new_cost=0, stages_cost=0)
        return out

    est = estimate_role_costs(
        groups,
        blocks,
        turns=turns,
        count_tokens=count_tokens,
        contract=contract,
        reserved_roles=reserved_roles,
        role_labels=role_labels,
    )
    reserved_set = set(reserved_roles)
    slot_roles_map = {s: _slot_roles(blocks[s]) for s in flat}

    base_roles = set().union(*(slot_roles_map[s] for s in baseline)) if baseline else set()
    base_cost = exact_role_cost(
        base_roles,
        turns=turns,
        count_tokens=count_tokens,
        contract=contract,
        reserved_roles=reserved_roles,
        role_labels=role_labels,
    )

    raw_stages_slots = stages_allocate(groups, limit=limit, blocks=blocks)
    stages_roles = set().union(*(slot_roles_map[s] for s in raw_stages_slots)) if raw_stages_slots else set()
    stages_cost = exact_role_cost(
        stages_roles,
        turns=turns,
        count_tokens=count_tokens,
        contract=contract,
        reserved_roles=reserved_roles,
        role_labels=role_labels,
    )

    audit: dict[str, Any] = dict(
        base_cost=base_cost,
        stages_cost=stages_cost,
        effective_budget=effective_budget,
        reserved_roles_count=len(reserved_set),
        estimate_reserve_tokens=est["reserve_tokens"],
        stages_would_overflow=int(base_cost <= effective_budget < stages_cost),
        replaced_redundant=0,
        skipped_over_budget=0,
    )

    if base_cost <= effective_budget:
        if not preserve_baseline_roles and stages_cost <= effective_budget:
            chosen = raw_stages_slots
            new_cost = stages_cost
            audit["regime"] = "fit_adopt_stages"
        else:
            current = list(baseline)
            current_set = set(current)
            current_roles = set(base_roles)
            current_turns = {blocks[s]["turn"] for s in current}
            redundant = _redundant_slots(baseline, slot_roles_map)
            ranked_heads = _rank_stage_heads(groups, blocks)
            current_cost = base_cost

            for _idx, head, is_repeat in ranked_heads:
                if not redundant:
                    break
                if head in current_set or is_repeat:
                    continue
                head_turn = blocks[head]["turn"]
                if head_turn in current_turns:
                    continue

                head_roles = slot_roles_map[head]
                candidate_roles = current_roles | head_roles
                if candidate_roles == current_roles:
                    cand_cost = current_cost
                else:
                    cand_cost = exact_role_cost(
                        candidate_roles,
                        turns=turns,
                        count_tokens=count_tokens,
                        contract=contract,
                        reserved_roles=reserved_roles,
                        role_labels=role_labels,
                    )
                if cand_cost <= effective_budget:
                    drop_slot = redundant.pop(0)
                    pos = current.index(drop_slot)
                    current[pos] = head
                    current_set.remove(drop_slot)
                    current_set.add(head)
                    current_roles = candidate_roles
                    current_turns.add(head_turn)
                    current_cost = cand_cost
                    audit["replaced_redundant"] += 1
                else:
                    audit["skipped_over_budget"] += 1

            chosen = tuple(current)
            new_cost = current_cost
            audit["regime"] = "fit_redundant_swap" if chosen != baseline else "fit_keep_baseline"
    else:
        if allow_stages_on_overflow:
            chosen = raw_stages_slots
            new_cost = stages_cost
            audit["regime"] = (
                "overflow_stages_rescued" if stages_cost <= effective_budget else "overflow_adopt_stages"
            )
        else:
            chosen = baseline
            new_cost = base_cost
            audit["regime"] = "overflow_keep_baseline"

    if set(chosen) == set(baseline):
        chosen = baseline
        new_cost = base_cost

    audit["new_cost"] = new_cost
    audit["changed"] = chosen != baseline
    chosen_roles = set().union(*(slot_roles_map[s] for s in chosen)) if chosen else set()
    audit["roles_added"] = len(chosen_roles - base_roles)
    audit["roles_lost"] = len(base_roles - chosen_roles)

    if return_audit:
        return chosen, audit
    return chosen


def _union(ranges: Any, size: int) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= size:
            raise ValueError("unbound interval")
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _intersection(left: list[tuple[int, int]], right: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return [(max(a, c), min(b, d)) for a, b in left for c, d in right if max(a, c) < min(b, d)]


def _size(ranges: list[tuple[int, int]]) -> int:
    return sum(end - start for start, end in ranges)


def apply_zero_regression_guard(
    parent_payload: Any,
    candidate_payload: Any,
    *,
    pre_spans: dict[tuple[int, str], Any],
    after_spans: dict[tuple[int, str], Any],
    lengths: dict[tuple[int, str], int],
    nominee: dict[tuple[int, str], Any],
    before_tokens: int,
    after_tokens: int,
    budget: int = DEFAULT_BUDGET,
    identity_verified: bool = True,
    chronology_verified: bool = True,
    authorization_verified: bool = True,
) -> tuple[Any, dict[str, Any]]:
    """Deterministic zero-regression gate between parent and candidate payloads."""
    audit: Counter[str] = Counter(cases=1)

    def _result(reason: str) -> tuple[Any, dict[str, Any]]:
        accept = reason == "new_complete_turn"
        audit["accepted"] = int(accept)
        decision = dict(accept=accept, reason=reason, audit=dict(audit))
        return (candidate_payload if accept else parent_payload), decision

    if authorization_verified is not True:
        return _result("authorization_unverified")
    if identity_verified is not True:
        return _result("identity_unverified")
    if chronology_verified is not True:
        return _result("chronology_unverified")
    if any(type(v) is not int or not 0 < v <= budget for v in (before_tokens, after_tokens)):
        return _result("invalid_delivery_budget")
    if not pre_spans or not after_spans or not nominee:
        return _result("missing_evidence")

    audit.update(before_tokens=before_tokens, after_tokens=after_tokens)
    grouped: dict[int, list[tuple[bool, bool]]] = defaultdict(list)
    try:
        for key in set(pre_spans) | set(after_spans) | set(nominee):
            n, role = key
            size = lengths[key]
            if type(n) is not int or n < 1 or role not in ("user", "assistant") or type(size) is not int or size <= 0:
                return _result("invalid_source")
            old = _union(pre_spans.get(key, ()), size)
            new = _union(after_spans.get(key, ()), size)
            nominated = _union(nominee.get(key, ()), size)
            if (key in pre_spans and not old) or (key in after_spans and not new) or (key in nominee and not nominated):
                return _result("empty_source")
            kept = _intersection(old, new)
            loss = _size(old) - _size(kept)
            prior_full = old == [(0, size)]
            next_full = new == [(0, size)]
            audit[f"{role}_full_lost"] += int(prior_full and not next_full)
            audit[f"{role}_full_gained"] += int(next_full and not prior_full)
            audit[f"{role}_characters_lost"] += loss
            audit["prior_characters_lost"] += loss
            if nominated:
                audit["nominee_characters_lost"] += (
                    _size(_intersection(old, nominated)) - _size(_intersection(kept, nominated))
                )
                grouped[n].append((prior_full, next_full))
        for reqs in grouped.values():
            was_full = all(o for o, _ in reqs)
            is_full = all(nw for _, nw in reqs)
            audit["whole_before"] += int(was_full)
            audit["whole_after"] += int(is_full)
            audit["whole_lost"] += int(was_full and not is_full)
            audit["whole_gained"] += int(is_full and not was_full)
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, OverflowError):
        return _result("invalid_source")

    if audit["user_full_lost"] or audit["assistant_full_lost"]:
        return _result("prior_whole_role_lost")
    if audit["nominee_characters_lost"]:
        return _result("prior_nominated_excerpt_lost")
    if audit["prior_characters_lost"]:
        return _result("prior_context_lost")
    if not audit["whole_gained"]:
        return _result("no_new_complete_turn")
    return _result("new_complete_turn")
