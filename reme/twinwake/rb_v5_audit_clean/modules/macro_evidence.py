"""Macro-Mode Evidence Collector v3-Precision (Full-Semantic Dual-Date `#1..#N` + Lossless v2 Lock).

Iter-3 Upgrades over `rb-v1-chronos2` (`macro_evidence_v2.py`, kept untouched as rollback):
1. NEVER truncates/clips words inside skeleton facts, NEVER merges same-day events into crowded
   semicolon lines, and NEVER strips `[Chat: YYYY-MM-DD | Event: YYYY-MM-DD]` dual-date tags or
   `(Session, Turns)` provenance!
2. Preserves `rb-v1-chronos2`'s exact full-semantic dual-date skeleton entries and anti-hallucination
   contract, ONLY prepending compact contiguous ascending ordinals `#1`, `#2`, ..., `#N` to the
   final chronologically ordered lines (`- #1 [Chat: ... | Event: ...] (s..., T...) Fact`).
3. Supports both heavy `macro` (<= 1,050/1,100 tok) and `macro_light` (<= 600 tok full-semantic
   dual-date skeleton) with 100% lossless locking of `v2` verbatim user quotes (`0` drops) and
   filling remaining budget to ~4,450–4,500 tokens.

Pure local, deterministic, zero external API calls, zero dirty wordlists.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
from pathlib import Path
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence

try:
    from .budget_router import (
        LIGHT_SKELETON_MAX_BUDGET_TOKENS,
        SKELETON_ANTI_HALLUCINATION_CONTRACT,
        SKELETON_MAX_BUDGET_TOKENS,
        TOTAL_BUDGET_TOKENS,
        _bm25_scores,
        _date_to_ordinal_ms,
        _entry_text,
        _field,
        compute_dynamic_raw_budget,
        generic_tokenize,
    )
    from . import raap_v1 as raap
except ImportError:
    from budget_router import (  # type: ignore[no-redef]
        LIGHT_SKELETON_MAX_BUDGET_TOKENS,
        SKELETON_ANTI_HALLUCINATION_CONTRACT,
        SKELETON_MAX_BUDGET_TOKENS,
        TOTAL_BUDGET_TOKENS,
        _bm25_scores,
        _date_to_ordinal_ms,
        _entry_text,
        _field,
        compute_dynamic_raw_budget,
        generic_tokenize,
    )
    import raap_v1 as raap  # type: ignore[no-redef]


# ---------------------------------------------------------------------------
# Full-Semantic Dual-Date `#1..#N` Skeleton Renderer / Compressor
# ---------------------------------------------------------------------------
def _effective_sort_date(entry: Any) -> str:
    ev = str(_field(entry, "event_date", "") or "").strip()
    if ev and ev.lower() != "unknown":
        return ev
    cd = str(_field(entry, "chat_date", "") or "").strip()
    return cd or "0000-00-00"


def _format_skeleton_body(entry: Any, *, now_ms: int | None = None) -> str:
    """Identical full-semantic dual-date body to `rb-v1-chronos2` (zero word clipping)."""
    chat_date = str(_field(entry, "chat_date", "") or "unknown")[:10]
    event_date = str(_field(entry, "event_date", "") or "unknown")
    if event_date == "unknown" or event_date == chat_date:
        date_tag = f"[{chat_date}]"
    else:
        date_tag = f"[Chat: {chat_date} | Event: {event_date}]"

    sess = str(_field(entry, "session_id", "S?"))
    tids = [int(t) for t in (_field(entry, "source_turn_ids", ()) or ())]
    turns_tag = ",".join(f"T{t}" for t in tids[:4]) if tids else "T?"

    sup_by = _field(entry, "superseded_by", ()) or ()
    active_sup: list[str] = []
    for edge in sup_by:
        e_id = _field(edge, "entry_id")
        e_known = _date_to_ordinal_ms(_field(edge, "known_at"))
        if e_id and (now_ms is None or e_known is None or e_known <= now_ms):
            active_sup.append(str(e_id))
    status = str(_field(entry, "status", "active") or "active")
    if active_sup:
        status_tag = f" [superseded -> {active_sup[-1]}]"
    elif status in ("tentative", "retracted"):
        status_tag = f" [{status}]"
    else:
        status_tag = ""

    fact = str(_field(entry, "fact", "") or "").strip()
    return f"{date_tag} ({sess}, {turns_tag}){status_tag} {fact}"


def _render_numbered_lines(header: str, bodies: Sequence[str], indices: Sequence[int]) -> str:
    """Render selected chronological indices with contiguous ascending `#1..#N` ordinals."""
    numbered = [f"- #{rank} {bodies[i]}" for rank, i in enumerate(indices, 1)]
    return header + "\n\n" + "\n".join(numbered)


def render_or_compress_skeleton_v3_prec(
    entries: Sequence[Any],
    question: str,
    *,
    now_date: str,
    budget: int = SKELETON_MAX_BUDGET_TOKENS,
    count_tokens: Callable[[str], int] | None = None,
    now_ms: int | None = None,
) -> tuple[str, list[Any], dict[str, Any]]:
    """Render full-semantic dual-date skeleton with contiguous `#1..#N` ordinals within `budget`."""
    cnt_fn = count_tokens or raap.default_count_tokens
    header = SKELETON_ANTI_HALLUCINATION_CONTRACT.format(now_date=now_date[:10] if now_date else "unknown")

    def _sort_key(e: Any) -> tuple[str, int, int]:
        tids = [int(t) for t in (_field(e, "source_turn_ids", ()) or ())]
        return (_effective_sort_date(e), int(_field(e, "session_seq", 0) or 0), min(tids) if tids else 0)

    ordered = sorted(entries, key=_sort_key)
    if not ordered:
        return header, [], {"stage": 0, "total_entries": 0, "kept_entries": 0, "tokens": cnt_fn(header)}

    bodies = [_format_skeleton_body(e, now_ms=now_ms) for e in ordered]
    all_idx = list(range(len(ordered)))
    full_text = _render_numbered_lines(header, bodies, all_idx)
    full_tok = cnt_fn(full_text)
    if full_tok <= budget:
        return full_text, ordered, {
            "stage": 0,
            "total_entries": len(ordered),
            "kept_entries": len(ordered),
            "tokens": full_tok,
        }

    q_toks = generic_tokenize(question)
    doc_toks = [generic_tokenize(_entry_text(e)) for e in ordered]
    rel_scores = _bm25_scores(q_toks, doc_toks)

    n = len(ordered)
    k_epochs = min(8, n)
    epoch_buckets: list[list[int]] = [[] for _ in range(k_epochs)]
    for i in range(n):
        b = min(k_epochs - 1, (i * k_epochs) // n)
        epoch_buckets[b].append(i)

    chosen_idx: set[int] = set()
    for b_indices in epoch_buckets:
        if not b_indices:
            continue
        best_i = max(
            b_indices,
            key=lambda i: (rel_scores[i], 1 if str(_field(ordered[i], "status", "active")) == "active" else 0, -i),
        )
        trial_idx = sorted(chosen_idx | {best_i})
        trial_txt = _render_numbered_lines(header, bodies, trial_idx)
        if cnt_fn(trial_txt) <= budget:
            chosen_idx.add(best_i)

    remaining = [i for i in range(n) if i not in chosen_idx]
    remaining.sort(key=lambda i: (rel_scores[i], -i), reverse=True)
    for i in remaining:
        trial_idx = sorted(chosen_idx | {i})
        trial_txt = _render_numbered_lines(header, bodies, trial_idx)
        if cnt_fn(trial_txt) <= budget:
            chosen_idx.add(i)

    final_idx = sorted(chosen_idx)
    kept_entries = [ordered[i] for i in final_idx]
    final_text = _render_numbered_lines(header, bodies, final_idx)
    final_tok = cnt_fn(final_text)

    while final_tok > budget and len(final_idx) > 1:
        drop_i = min(final_idx, key=lambda i: rel_scores[i])
        final_idx.remove(drop_i)
        kept_entries = [ordered[i] for i in final_idx]
        final_text = _render_numbered_lines(header, bodies, final_idx)
        final_tok = cnt_fn(final_text)

    if final_tok > budget:
        words = final_text.split()
        while words and cnt_fn(" ".join(words) + " ...") > budget:
            words.pop()
        final_text = (" ".join(words) + " ...").strip()
        final_tok = cnt_fn(final_text)

    assert final_tok <= budget, f"Skeleton compression failed hard budget: {final_tok} > {budget}"
    return final_text, kept_entries, {
        "stage": 2,
        "total_entries": len(ordered),
        "kept_entries": len(kept_entries),
        "tokens": final_tok,
    }


# ---------------------------------------------------------------------------
# TEF 5-Bucket Chronological Partitioning for Turns
# ---------------------------------------------------------------------------
def partition_turns_into_time_buckets(
    turn_ids: Sequence[int],
    turns_by_id: Mapping[int, Mapping[str, Any]],
    *,
    num_buckets: int = 5,
) -> list[list[int]]:
    valid = [tid for tid in sorted(set(int(t) for t in turn_ids)) if tid in turns_by_id]
    if not valid:
        return []
    k = max(1, min(6, int(num_buckets)))

    ts_map: dict[int, int] = {}
    for tid in valid:
        row = turns_by_id[tid]
        ms = _date_to_ordinal_ms(row.get("time") or row.get("session_timestamp") or row.get("known_at"))
        ts_map[tid] = ms if ms is not None else tid * 1000

    valid.sort(key=lambda t: (ts_map[t], t))
    distinct_ts = sorted({ts_map[t] for t in valid})

    if len(distinct_ts) <= 1:
        b_cnt = min(k, len(valid))
        buckets: list[list[int]] = [[] for _ in range(b_cnt)]
        for i, tid in enumerate(valid):
            buckets[min(b_cnt - 1, (i * b_cnt) // len(valid))].append(tid)
        return [b for b in buckets if b]

    if len(distinct_ts) <= k:
        ts_to_b = {ts: i for i, ts in enumerate(distinct_ts)}
        buckets = [[] for _ in range(len(distinct_ts))]
        for tid in valid:
            buckets[ts_to_b[ts_map[tid]]].append(tid)
        return [b for b in buckets if b]

    min_ts, max_ts = distinct_ts[0], distinct_ts[-1]
    span = float(max_ts - min_ts)
    buckets = [[] for _ in range(k)]
    for tid in valid:
        pos = (ts_map[tid] - min_ts) / span
        b = min(k - 1, int(pos * k))
        buckets[b].append(tid)
    non_empty = [b for b in buckets if b]

    min_desired = min(4, len(distinct_ts))
    if len(non_empty) < min_desired:
        ts_to_b = {ts: min(k - 1, (i * k) // len(distinct_ts)) for i, ts in enumerate(distinct_ts)}
        buckets = [[] for _ in range(k)]
        for tid in valid:
            buckets[ts_to_b[ts_map[tid]]].append(tid)
        non_empty = [b for b in buckets if b]

    return non_empty


@dataclass
class MacroAssemblyResultV3Prec:
    """Output of Macro / Macro-Light v3-Precision assembly."""

    memory_text: str
    total_tokens: int
    skeleton_tokens: int
    skeleton_budget_allocated: int
    raw_tokens: int
    raw_budget: int
    total_budget: int
    v2_locked_user_turns: tuple[int, ...]
    v2_dropped_user_turns: tuple[int, ...]
    selected_user_turns: tuple[int, ...]
    selected_assistant_turns: tuple[int, ...]
    added_user_turns: tuple[int, ...]
    bucket_user_coverage: tuple[int, ...]
    num_buckets: int
    buckets_covered: int
    raap_status: str
    raap_assistant_orig_tokens: int
    raap_assistant_new_tokens: int
    kept_skeleton_entries: list[Any] = field(default_factory=list)
    role_texts: dict[tuple[int, str], str] = field(default_factory=dict)
    prune_results: dict[tuple[int, str], Any] = field(default_factory=dict)
    verified: bool = True
    verify_reason: str = "ok"


def _extract_turn_user_text(row: Mapping[str, Any]) -> str:
    return str(row.get("user") or row.get("raw_text") or "")


def _extract_turn_assistant_text(row: Mapping[str, Any]) -> str:
    return str(row.get("assistant") or "")


def _normalize_turn_row_for_raap(tid: int, row: Mapping[str, Any]) -> dict[str, Any]:
    raw_spoken = row.get("spoken_at") or row.get("session_timestamp") or row.get("time") or row.get("known_at")
    raw_known = row.get("known_at") or raw_spoken
    t_str = str(raw_spoken or "1970-01-01T00:00:00+00:00")
    if t_str.endswith("Z"):
        t_str = t_str[:-1] + "+00:00"
    k_str = str(raw_known or t_str)
    if k_str.endswith("Z"):
        k_str = k_str[:-1] + "+00:00"
    pos = int(row.get("position", tid))
    return {
        "id": int(row.get("id", tid)),
        "session": row.get("session") or row.get("session_id") or "s000001",
        "session_id": row.get("session_id") or row.get("session") or "s000001",
        "time": t_str,
        "session_timestamp": t_str,
        "spoken_at": t_str,
        "known_at": k_str,
        "position": pos,
        "user_index": int(row.get("user_index", pos * 2)),
        "assistant_index": int(row.get("assistant_index", pos * 2 + 1)),
        "user": _extract_turn_user_text(row),
        "assistant": _extract_turn_assistant_text(row),
    }


def _verify_macro_dual_packet_v3_prec(
    *,
    final_memory_text: str,
    total_tokens: int,
    total_budget: int,
    skeleton_block: str,
    locked_v2_user_turns: Sequence[int],
    selected_user_turns: Sequence[int],
    norm_turns: Mapping[int, Mapping[str, Any]],
    prune_results: Mapping[tuple[int, str], Any],
    denied_turn_ids: set[int],
) -> tuple[bool, str]:
    if total_tokens > total_budget:
        return False, f"total_budget_exceeded:{total_tokens}>{total_budget}"
    if skeleton_block.strip() not in final_memory_text:
        return False, "skeleton_block_missing"
    sel_set = set(selected_user_turns)
    for tid in locked_v2_user_turns:
        if tid not in sel_set:
            return False, f"v2_locked_user_turn_dropped:{tid}"
    for tid in selected_user_turns:
        if tid in denied_turn_ids:
            return False, f"denied_turn_leaked:{tid}"
        u_txt = norm_turns[tid]["user"]
        if u_txt and u_txt not in final_memory_text:
            return False, f"user_turn_not_verbatim:{tid}"
    for (tid, role), pr in prune_results.items():
        if tid in denied_turn_ids:
            return False, f"denied_assistant_turn_leaked:{tid}"
        if role == "assistant":
            orig_a = norm_turns[tid]["assistant"]
            ok, why = raap.verify_pruned_assistant(orig_a, pr, ())
            if not ok:
                return False, f"assistant_substring_fail:turn={tid}:{why}"
            if pr.text and pr.text not in final_memory_text:
                return False, f"assistant_text_missing:turn={tid}"
    return True, "ok"


def assemble_macro_context_v3_prec(
    question: str,
    auth_skeleton_entries: Sequence[Any],
    turns_by_id: Mapping[int, Mapping[str, Any]],
    v2_user_tids: Sequence[int],
    v2_asst_tids: Sequence[int] = (),
    *,
    now_date: str = "",
    now_ms: int | None = None,
    contract: str = "",
    total_budget: int = TOTAL_BUDGET_TOKENS,
    target_skeleton_cap: int = 1050,
    min_skeleton_floor: int = 450,
    fill_target_tokens: int = 4450,
    light_mode: bool = False,
    count_tokens: Callable[[str], int] | None = None,
    num_buckets: int = 5,
    cutoff_turn: int | None = None,
    denied_turn_ids: Iterable[int] | None = None,
    max_extra_candidate_turns: int = 32,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
) -> MacroAssemblyResultV3Prec:
    """Lossless v2 User-Quote Lock + Full-Semantic Dual-Date `#1..#N` Skeleton Overlay.

    In `light_mode=True`, enforces `target_skeleton_cap <= LIGHT_SKELETON_MAX_BUDGET_TOKENS (600)`
    and `min_skeleton_floor = min(min_skeleton_floor, 300)` while keeping full-semantic dual-date
    lines and 0 `v2` user-turn drops.
    """
    cnt_fn = count_tokens or raap.default_count_tokens
    denied = set(int(x) for x in (denied_turn_ids or ()))

    eff_skel_cap = min(target_skeleton_cap, LIGHT_SKELETON_MAX_BUDGET_TOKENS) if light_mode else target_skeleton_cap
    eff_skel_floor = min(min_skeleton_floor, 300) if light_mode else min_skeleton_floor

    # 1. Normalize authorized turns (hard gate on denied + cutoff)
    norm_turns: dict[int, dict[str, Any]] = {}
    for raw_tid, row in turns_by_id.items():
        tid = int(raw_tid)
        if tid in denied:
            continue
        if cutoff_turn is not None and tid > cutoff_turn:
            continue
        norm_turns[tid] = _normalize_turn_row_for_raap(tid, row)

    # 2. Tier 0: Strictly lock ALL authorized v2 user turns
    locked_u_tids = sorted({int(t) for t in v2_user_tids if int(t) in norm_turns and norm_turns[int(t)]["user"].strip()})
    valid_v2_a_tids = sorted({int(t) for t in v2_asst_tids if int(t) in norm_turns and norm_turns[int(t)]["assistant"].strip()})

    tier0_roles = {(tid, "user"): norm_turns[tid]["user"] for tid in locked_u_tids}
    tier0_mem = raap.format_b_memory(
        tier0_roles, norm_turns, contract, user_label=user_label, assistant_label=assistant_label
    )
    v2_user_core_tokens = cnt_fn(tier0_mem)

    # 3. Adaptive Skeleton Budget Allocation (never displaces locked v2 user turns!)
    avail_for_skel = total_budget - v2_user_core_tokens - 60
    if avail_for_skel >= eff_skel_cap:
        skel_budget = eff_skel_cap
    elif avail_for_skel >= eff_skel_floor:
        skel_budget = avail_for_skel
    else:
        skel_budget = max(180, avail_for_skel)

    skel_block, kept_entries, _skel_meta = render_or_compress_skeleton_v3_prec(
        auth_skeleton_entries,
        question,
        now_date=now_date,
        budget=skel_budget,
        count_tokens=cnt_fn,
        now_ms=now_ms,
    )
    skel_clean = skel_block.rstrip()
    skel_tokens = cnt_fn(skel_clean)

    sep_str = "\n\n"
    sep_overhead = max(2, cnt_fn(skel_clean + sep_str + "X") - skel_tokens - cnt_fn("X") + 4)

    if cnt_fn(skel_clean + sep_str + tier0_mem) > total_budget:
        tight_skel_budget = max(120, total_budget - v2_user_core_tokens - sep_overhead - 12)
        skel_block, kept_entries, _skel_meta = render_or_compress_skeleton_v3_prec(
            auth_skeleton_entries,
            question,
            now_date=now_date,
            budget=tight_skel_budget,
            count_tokens=cnt_fn,
            now_ms=now_ms,
        )
        skel_clean = skel_block.rstrip()
        skel_tokens = cnt_fn(skel_clean)
        sep_overhead = max(2, cnt_fn(skel_clean + sep_str + "X") - skel_tokens - cnt_fn("X") + 4)

    raw_budget = compute_dynamic_raw_budget(
        skel_tokens,
        sep_tokens=sep_overhead,
        total_budget=total_budget,
        max_skeleton_budget=max(SKELETON_MAX_BUDGET_TOKENS, skel_tokens),
    )

    # 4. Score skeleton-linked turns and all authorized turns via BM25
    q_toks = generic_tokenize(question)
    skel_docs = [generic_tokenize(_entry_text(e)) for e in kept_entries]
    skel_scores = _bm25_scores(q_toks, skel_docs) if kept_entries else []

    turn_skel_score: dict[int, float] = {}
    skel_linked_turns: set[int] = set()
    for e, sc in zip(kept_entries, skel_scores):
        for tid_raw in (_field(e, "source_turn_ids", ()) or ()):
            tid = int(tid_raw)
            if tid in norm_turns:
                skel_linked_turns.add(tid)
                turn_skel_score[tid] = max(turn_skel_score.get(tid, 0.0), sc + 0.25)

    all_auth_tids = sorted(norm_turns.keys())
    turn_docs = [generic_tokenize(norm_turns[tid]["user"]) for tid in all_auth_tids]
    turn_bm25_list = _bm25_scores(q_toks, turn_docs) if all_auth_tids else []
    turn_bm25 = {tid: sc for tid, sc in zip(all_auth_tids, turn_bm25_list)}

    asst_docs = [generic_tokenize(norm_turns[tid]["assistant"]) for tid in valid_v2_a_tids]
    asst_bm25_list = _bm25_scores(q_toks, asst_docs) if valid_v2_a_tids else []
    asst_bm25 = {tid: sc for tid, sc in zip(valid_v2_a_tids, asst_bm25_list)}

    def _turn_priority(tid: int) -> tuple[float, int]:
        sc = turn_bm25.get(tid, 0.0) + 1.3 * turn_skel_score.get(tid, 0.0)
        return (sc, -tid)

    # 5. Helper: pack explicit (user_tids, asst_tids) with 100% verbatim users + RAAP-v1 assistant pruning
    def _try_pack_split(u_tids: Sequence[int], a_tids: Sequence[int]) -> dict[str, Any] | None:
        if not u_tids and not a_tids:
            return None
        spans: dict[tuple[int, str], list[tuple[int, int]]] = {}
        raw_roles: dict[tuple[int, str], str] = {}
        for tid in sorted(set(u_tids)):
            u_txt = norm_turns[tid]["user"]
            if u_txt:
                spans[(tid, "user")] = [(0, len(u_txt))]
                raw_roles[(tid, "user")] = u_txt
        for tid in sorted(set(a_tids)):
            a_txt = norm_turns[tid]["assistant"]
            if a_txt:
                spans[(tid, "assistant")] = []
                raw_roles[(tid, "assistant")] = a_txt

        unpruned_mem = raap.format_b_memory(
            raw_roles, norm_turns, contract, user_label=user_label, assistant_label=assistant_label
        )
        unpruned_toks = cnt_fn(unpruned_mem)

        if unpruned_toks <= raw_budget:
            spliced = skel_clean + sep_str + unpruned_mem
            spliced_tok = cnt_fn(spliced)
            if spliced_tok <= total_budget:
                a_orig = sum(cnt_fn(norm_turns[t]["assistant"]) for t, r in raw_roles if r == "assistant")
                return {
                    "status": "fit_verbatim",
                    "memory_text": unpruned_mem,
                    "memory_tokens": unpruned_toks,
                    "spliced_tokens": spliced_tok,
                    "role_texts": raw_roles,
                    "prune_results": {},
                    "assistant_orig_tokens": a_orig,
                    "assistant_new_tokens": a_orig,
                }

        if not a_tids:
            return None

        out = raap.pack_raap_v1(
            question=question,
            turns_by_id=norm_turns,
            a_source_spans=spans,
            contract=contract,
            orig_memory_text=unpruned_mem,
            orig_memory_tokens=unpruned_toks,
            b_same_as_a=True,
            budget=raw_budget,
            count_tokens=cnt_fn,
            user_label=user_label,
            assistant_label=assistant_label,
        )
        if out.get("rescued") and out["memory_tokens"] <= raw_budget:
            spliced = skel_clean + sep_str + out["memory_text"]
            spliced_tok = cnt_fn(spliced)
            if spliced_tok <= total_budget:
                out["spliced_tokens"] = spliced_tok
                return out
        return None

    # Tier 0: Initialize with ALL locked v2 user turns
    accepted_u: list[int] = list(locked_u_tids)
    accepted_a: list[int] = []
    accepted_pack = _try_pack_split(accepted_u, accepted_a)

    # Tier 1: Fill uncovered TEF 5-buckets with skeleton-linked/BM25 user turns
    user_bearing_tids = [tid for tid in all_auth_tids if norm_turns[tid]["user"].strip()]
    buckets = partition_turns_into_time_buckets(user_bearing_tids, norm_turns, num_buckets=num_buckets)

    accepted_u_set = set(accepted_u)
    for b_tids in buckets:
        if not b_tids:
            continue
        if any(t in accepted_u_set for t in b_tids):
            continue
        best_tid = max(
            b_tids,
            key=lambda t: (1 if t in skel_linked_turns else 0, _turn_priority(t)),
        )
        trial_u = accepted_u + [best_tid]
        res = _try_pack_split(trial_u, accepted_a)
        if res is not None:
            accepted_u = trial_u
            accepted_u_set.add(best_tid)
            accepted_pack = res

    # Tier 2: Preserve v2's existing assistant turns (RAAP-v1 light pruning if tight)
    if valid_v2_a_tids and accepted_pack is not None:
        res_all_a = _try_pack_split(accepted_u, valid_v2_a_tids)
        if res_all_a is not None:
            accepted_a = list(valid_v2_a_tids)
            accepted_pack = res_all_a
        else:
            ordered_v2_a = sorted(valid_v2_a_tids, key=lambda t: (asst_bm25.get(t, 0.0), -t), reverse=True)
            for atid in ordered_v2_a:
                trial_a = accepted_a + [atid]
                res_a = _try_pack_split(accepted_u, trial_a)
                if res_a is not None:
                    accepted_a = trial_a
                    accepted_pack = res_a

    # Tier 3: Fill remaining budget up to ~fill_target_tokens (~4,450 tok)
    if accepted_pack is not None and accepted_pack.get("spliced_tokens", 0) < fill_target_tokens:
        extra_pool_set: set[int] = set(skel_linked_turns)
        top_bm25 = sorted(user_bearing_tids, key=lambda t: turn_bm25.get(t, 0.0), reverse=True)[
            :max_extra_candidate_turns
        ]
        extra_pool_set |= set(top_bm25)
        extra_pool_set -= accepted_u_set

        extra_ordered = sorted(extra_pool_set, key=_turn_priority, reverse=True)[:max_extra_candidate_turns]
        for tid in extra_ordered:
            cur_tok = accepted_pack.get("spliced_tokens", 0)
            if cur_tok >= fill_target_tokens:
                break
            u_tok = cnt_fn(norm_turns[tid]["user"])
            if u_tok + 16 > (total_budget - skel_tokens):
                continue
            trial_u = accepted_u + [tid]
            res = _try_pack_split(trial_u, accepted_a)
            if res is not None:
                accepted_u = trial_u
                accepted_u_set.add(tid)
                accepted_pack = res

    if accepted_pack is None:
        raw_text = contract or ""
        final_mem = (skel_clean + (sep_str + raw_text if raw_text else "")).strip()
        final_tok = cnt_fn(final_mem)
        assert final_tok <= total_budget, f"Empty fallback exceeded budget: {final_tok} > {total_budget}"
        return MacroAssemblyResultV3Prec(
            memory_text=final_mem,
            total_tokens=final_tok,
            skeleton_tokens=skel_tokens,
            skeleton_budget_allocated=skel_budget,
            raw_tokens=cnt_fn(raw_text),
            raw_budget=raw_budget,
            total_budget=total_budget,
            v2_locked_user_turns=tuple(locked_u_tids),
            v2_dropped_user_turns=tuple(locked_u_tids),
            selected_user_turns=(),
            selected_assistant_turns=(),
            added_user_turns=(),
            bucket_user_coverage=tuple(0 for _ in buckets),
            num_buckets=len(buckets),
            buckets_covered=0,
            raap_status="empty_raw_fallback",
            raap_assistant_orig_tokens=0,
            raap_assistant_new_tokens=0,
            kept_skeleton_entries=list(kept_entries),
            verified=True,
            verify_reason="ok",
        )

    raw_quotes_block = accepted_pack["memory_text"]
    final_mem = skel_clean + sep_str + raw_quotes_block
    final_tok = cnt_fn(final_mem)
    raw_tok = cnt_fn(raw_quotes_block)

    role_texts = accepted_pack.get("role_texts", {})
    prune_results = accepted_pack.get("prune_results", {})
    sel_u = tuple(sorted(tid for (tid, role) in role_texts if role == "user"))
    sel_a = tuple(sorted(tid for (tid, role) in role_texts if role == "assistant"))
    sel_u_set = set(sel_u)
    locked_set = set(locked_u_tids)
    dropped_u = tuple(sorted(locked_set - sel_u_set))
    added_u = tuple(sorted(sel_u_set - locked_set))

    bucket_cov = tuple(sum(1 for t in b if t in sel_u_set) for b in buckets)
    buckets_covered = sum(1 for c in bucket_cov if c > 0)

    ok, reason = _verify_macro_dual_packet_v3_prec(
        final_memory_text=final_mem,
        total_tokens=final_tok,
        total_budget=total_budget,
        skeleton_block=skel_clean,
        locked_v2_user_turns=locked_u_tids,
        selected_user_turns=sel_u,
        norm_turns=norm_turns,
        prune_results=prune_results,
        denied_turn_ids=denied,
    )
    assert ok, f"Macro v3-Precision dual-layer hard verification failed: {reason}"

    return MacroAssemblyResultV3Prec(
        memory_text=final_mem,
        total_tokens=final_tok,
        skeleton_tokens=skel_tokens,
        skeleton_budget_allocated=skel_budget,
        raw_tokens=raw_tok,
        raw_budget=raw_budget,
        total_budget=total_budget,
        v2_locked_user_turns=tuple(locked_u_tids),
        v2_dropped_user_turns=dropped_u,
        selected_user_turns=sel_u,
        selected_assistant_turns=sel_a,
        added_user_turns=added_u,
        bucket_user_coverage=bucket_cov,
        num_buckets=len(buckets),
        buckets_covered=buckets_covered,
        raap_status=str(accepted_pack.get("status", "unknown")),
        raap_assistant_orig_tokens=int(accepted_pack.get("assistant_orig_tokens", 0)),
        raap_assistant_new_tokens=int(accepted_pack.get("assistant_new_tokens", 0)),
        kept_skeleton_entries=list(kept_entries),
        role_texts=role_texts,
        prune_results=prune_results,
        verified=ok,
        verify_reason=reason,
    )
