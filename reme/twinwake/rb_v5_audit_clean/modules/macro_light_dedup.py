"""Pure-Generic Physical `turn_id` Deduplication for `macro_light` Channel.

Two-pass monotonic physical `turn_id` dedup:
- Pass 1: Run standard `macro_light` assembly to determine the verbatim user turns
  already selected in the raw transcript tail.
- Pass 2: Remove skeleton entries whose entire `source_turn_ids` set is already
  fully covered verbatim in the raw tail, re-render the incremental skeleton, and
  reinvest the freed token budget monotonically into additional authorized verbatim
  user turns (strictly preserving all locked baseline user turns, zero drops).
- Note: Applied ONLY to `macro_light` (cross-session light skeleton). Full synthesis
  Map-Reduce outlines are kept intact without hollowing.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping, Sequence

try:
    from .budget_router import (
        LIGHT_SKELETON_MAX_BUDGET_TOKENS,
        SKELETON_MAX_BUDGET_TOKENS,
        TOTAL_BUDGET_TOKENS,
        _bm25_scores,
        _field,
        compute_dynamic_raw_budget,
        generic_tokenize,
    )
    from .macro_evidence import (
        _normalize_turn_row_for_raap,
        assemble_macro_context_v3_prec,
        partition_turns_into_time_buckets,
        raap,
        render_or_compress_skeleton_v3_prec,
    )
except ImportError:
    from budget_router import (  # type: ignore[no-redef]
        LIGHT_SKELETON_MAX_BUDGET_TOKENS,
        SKELETON_MAX_BUDGET_TOKENS,
        TOTAL_BUDGET_TOKENS,
        _bm25_scores,
        _field,
        compute_dynamic_raw_budget,
        generic_tokenize,
    )
    from macro_evidence import (  # type: ignore[no-redef]
        _normalize_turn_row_for_raap,
        assemble_macro_context_v3_prec,
        partition_turns_into_time_buckets,
        raap,
        render_or_compress_skeleton_v3_prec,
    )


def _entry_source_tids(entry: Any) -> set[int]:
    return {int(t) for t in (_field(entry, "source_turn_ids", ()) or ())}


def _is_entry_fully_covered(entry: Any, raw_u_set: set[int]) -> bool:
    tids = _entry_source_tids(entry)
    return bool(tids) and tids.issubset(raw_u_set)


def assemble_macro_light_dedup(
    *,
    question: str,
    auth_skeleton_entries: Sequence[Any],
    turns_by_id: Mapping[int, Mapping[str, Any]],
    v2_user_tids: Sequence[int],
    v2_asst_tids: Sequence[int],
    now_date: str,
    now_ms: int | None,
    contract: str,
    total_budget: int = TOTAL_BUDGET_TOKENS,
    target_skeleton_cap: int = LIGHT_SKELETON_MAX_BUDGET_TOKENS,
    min_skeleton_floor: int = 300,
    fill_target_tokens: int = 4450,
    count_tokens: Callable[[str], int],
    cutoff_turn: int | None = None,
    denied_turn_ids: Iterable[int] | None = None,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
) -> dict[str, Any]:
    """Two-pass monotonic physical `turn_id` dedup for `macro_light` channel."""
    denied = {int(x) for x in (denied_turn_ids or ())}

    # Pass 1: Standard `macro_light` assembly
    p1 = assemble_macro_context_v3_prec(
        question=question,
        auth_skeleton_entries=auth_skeleton_entries,
        turns_by_id=turns_by_id,
        v2_user_tids=v2_user_tids,
        v2_asst_tids=v2_asst_tids,
        now_date=now_date,
        now_ms=now_ms,
        contract=contract,
        total_budget=total_budget,
        target_skeleton_cap=target_skeleton_cap,
        min_skeleton_floor=min_skeleton_floor,
        fill_target_tokens=fill_target_tokens,
        light_mode=True,
        count_tokens=count_tokens,
        num_buckets=5,
        cutoff_turn=cutoff_turn,
        denied_turn_ids=denied,
        user_label=user_label,
        assistant_label=assistant_label,
    )

    raw_u_1 = set(p1.selected_user_turns)
    inc_entries_1 = [e for e in auth_skeleton_entries if not _is_entry_fully_covered(e, raw_u_1)]
    dup_in_p1_kept = sum(1 for e in p1.kept_skeleton_entries if _is_entry_fully_covered(e, raw_u_1))

    if len(inc_entries_1) == len(auth_skeleton_entries):
        return {
            "unchanged": True,
            "memory_text": p1.memory_text,
            "total_tokens": p1.total_tokens,
            "skeleton_tokens": p1.skeleton_tokens,
            "p1_skeleton_tokens": p1.skeleton_tokens,
            "kept_entries": list(p1.kept_skeleton_entries),
            "p1_kept_entries_count": len(p1.kept_skeleton_entries),
            "dup_removed_total": 0,
            "dup_in_p1_kept": 0,
            "selected_user_turns": p1.selected_user_turns,
            "selected_assistant_turns": p1.selected_assistant_turns,
            "p1_user_turns_count": len(p1.selected_user_turns),
            "added_tail_turns_vs_p1": 0,
            "v2_dropped_user_turns": p1.v2_dropped_user_turns,
            "prune_results": p1.prune_results,
            "fully_redundant_remaining": 0,
            "partial_overlap_entries": 0,
        }

    norm_turns: dict[int, dict[str, Any]] = {}
    for raw_tid, row in turns_by_id.items():
        tid = int(raw_tid)
        if tid in denied or (cutoff_turn is not None and tid > cutoff_turn):
            continue
        if row.get("authorized") is False or row.get("revoked") is True:
            continue
        norm_turns[tid] = _normalize_turn_row_for_raap(tid, row)

    skel_budget = p1.skeleton_budget_allocated
    skel_1, kept_1, _ = render_or_compress_skeleton_v3_prec(
        inc_entries_1,
        question,
        now_date=now_date,
        budget=skel_budget,
        count_tokens=count_tokens,
        now_ms=now_ms,
    )
    skel_1_clean = skel_1.rstrip()
    tok_1 = count_tokens(skel_1_clean)
    sep_str = "\n\n"
    sep_overhead = max(2, count_tokens(skel_1_clean + sep_str + "X") - tok_1 - count_tokens("X") + 4)

    raw_budget_2 = compute_dynamic_raw_budget(
        tok_1,
        sep_tokens=sep_overhead,
        total_budget=total_budget,
        max_skeleton_budget=max(SKELETON_MAX_BUDGET_TOKENS, tok_1),
    )

    def _try_pack(u_tids: Sequence[int], a_tids: Sequence[int], sk_c: str, r_bud: int) -> dict[str, Any] | None:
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
        unpruned_toks = count_tokens(unpruned_mem)
        if unpruned_toks <= r_bud:
            spliced = (sk_c + sep_str + unpruned_mem) if sk_c else unpruned_mem
            spliced_tok = count_tokens(spliced)
            if spliced_tok <= total_budget:
                return {
                    "status": "fit_verbatim",
                    "memory_text": unpruned_mem,
                    "memory_tokens": unpruned_toks,
                    "spliced_tokens": spliced_tok,
                    "role_texts": raw_roles,
                    "prune_results": {},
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
            budget=r_bud,
            count_tokens=count_tokens,
            user_label=user_label,
            assistant_label=assistant_label,
        )
        if out.get("rescued") and out["memory_tokens"] <= r_bud:
            spliced = (sk_c + sep_str + out["memory_text"]) if sk_c else out["memory_text"]
            spliced_tok = count_tokens(spliced)
            if spliced_tok <= total_budget:
                out["spliced_tokens"] = spliced_tok
                return out
        return None

    accepted_u = sorted(set(p1.selected_user_turns))
    accepted_u_set = set(accepted_u)
    accepted_a = sorted(set(p1.selected_assistant_turns))
    accepted_pack = _try_pack(accepted_u, accepted_a, skel_1_clean, raw_budget_2)
    if accepted_pack is None:
        return {
            "unchanged": True,
            "memory_text": p1.memory_text,
            "total_tokens": p1.total_tokens,
            "skeleton_tokens": p1.skeleton_tokens,
            "p1_skeleton_tokens": p1.skeleton_tokens,
            "kept_entries": list(p1.kept_skeleton_entries),
            "p1_kept_entries_count": len(p1.kept_skeleton_entries),
            "dup_removed_total": 0,
            "dup_in_p1_kept": dup_in_p1_kept,
            "selected_user_turns": p1.selected_user_turns,
            "selected_assistant_turns": p1.selected_assistant_turns,
            "p1_user_turns_count": len(p1.selected_user_turns),
            "added_tail_turns_vs_p1": 0,
            "v2_dropped_user_turns": p1.v2_dropped_user_turns,
            "prune_results": p1.prune_results,
            "fully_redundant_remaining": dup_in_p1_kept,
            "partial_overlap_entries": 0,
        }

    # Reinvest freed budget into additional authorized verbatim user turns
    if accepted_pack.get("spliced_tokens", 0) < fill_target_tokens:
        q_toks = generic_tokenize(question)
        all_auth_tids = sorted(norm_turns.keys())
        user_bearing = [tid for tid in all_auth_tids if norm_turns[tid]["user"].strip()]
        turn_docs = [generic_tokenize(norm_turns[tid]["user"]) for tid in user_bearing]
        turn_bm25_list = _bm25_scores(q_toks, turn_docs) if user_bearing else []
        turn_bm25 = {tid: sc for tid, sc in zip(user_bearing, turn_bm25_list)}

        buckets = partition_turns_into_time_buckets(user_bearing, norm_turns, num_buckets=5)
        for b_tids in buckets:
            if accepted_pack.get("spliced_tokens", 0) >= fill_target_tokens:
                break
            if not b_tids or any(t in accepted_u_set for t in b_tids):
                continue
            best_tid = max(b_tids, key=lambda t: (turn_bm25.get(t, 0.0), -t))
            trial_u = accepted_u + [best_tid]
            res = _try_pack(trial_u, accepted_a, skel_1_clean, raw_budget_2)
            if res is not None:
                accepted_u = trial_u
                accepted_u_set.add(best_tid)
                accepted_pack = res

        extra_pool = [
            tid for tid in sorted(user_bearing, key=lambda t: (turn_bm25.get(t, 0.0), -t), reverse=True)
            if tid not in accepted_u_set
        ][:32]
        for tid in extra_pool:
            if accepted_pack.get("spliced_tokens", 0) >= fill_target_tokens:
                break
            trial_u = accepted_u + [tid]
            res = _try_pack(trial_u, accepted_a, skel_1_clean, raw_budget_2)
            if res is not None:
                accepted_u = trial_u
                accepted_u_set.add(tid)
                accepted_pack = res

    # Finalize incremental skeleton against final selected_user_turns
    final_u_set = set(accepted_u)
    inc_entries_final = [e for e in auth_skeleton_entries if not _is_entry_fully_covered(e, final_u_set)]
    skel_final_block, kept_final, _ = render_or_compress_skeleton_v3_prec(
        inc_entries_final,
        question,
        now_date=now_date,
        budget=skel_budget,
        count_tokens=count_tokens,
        now_ms=now_ms,
    )
    skel_final_clean = skel_final_block.rstrip()
    skel_final_tok = count_tokens(skel_final_clean)

    raw_block = accepted_pack["memory_text"]
    final_mem = (skel_final_clean + sep_str + raw_block) if skel_final_clean else raw_block
    final_tok = count_tokens(final_mem)

    if final_tok > total_budget:
        skel_final_clean = skel_1_clean
        kept_final = kept_1
        skel_final_tok = tok_1
        final_mem = (skel_final_clean + sep_str + raw_block) if skel_final_clean else raw_block
        final_tok = count_tokens(final_mem)

    role_texts = accepted_pack.get("role_texts", {})
    prune_results = accepted_pack.get("prune_results", {})
    sel_u = tuple(sorted(tid for (tid, role) in role_texts if role == "user"))
    sel_a = tuple(sorted(tid for (tid, role) in role_texts if role == "assistant"))
    sel_u_set = set(sel_u)
    locked_u_set = {int(t) for t in v2_user_tids if int(t) in norm_turns and norm_turns[int(t)]["user"].strip()}
    dropped_u = tuple(sorted(locked_u_set - sel_u_set))

    fully_redundant_rem = sum(1 for e in kept_final if _is_entry_fully_covered(e, sel_u_set))
    partial_overlap = sum(
        1 for e in kept_final
        if (tids := _entry_source_tids(e)) and (tids & sel_u_set) and not tids.issubset(sel_u_set)
    )

    assert final_tok <= total_budget, f"macro_light dedup budget exceeded: {final_tok} > {total_budget}"
    assert not dropped_u, f"macro_light dedup dropped locked user turns: {dropped_u}"

    return {
        "unchanged": False,
        "memory_text": final_mem,
        "total_tokens": final_tok,
        "skeleton_tokens": skel_final_tok,
        "p1_skeleton_tokens": p1.skeleton_tokens,
        "kept_entries": list(kept_final),
        "p1_kept_entries_count": len(p1.kept_skeleton_entries),
        "dup_removed_total": len(auth_skeleton_entries) - len(inc_entries_final),
        "dup_in_p1_kept": dup_in_p1_kept,
        "selected_user_turns": sel_u,
        "selected_assistant_turns": sel_a,
        "p1_user_turns_count": len(p1.selected_user_turns),
        "added_tail_turns_vs_p1": len(sel_u) - len(p1.selected_user_turns),
        "v2_dropped_user_turns": dropped_u,
        "prune_results": prune_results,
        "fully_redundant_remaining": fully_redundant_rem,
        "partial_overlap_entries": partial_overlap,
    }
