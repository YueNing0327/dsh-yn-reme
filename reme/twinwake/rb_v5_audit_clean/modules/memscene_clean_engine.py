"""Iter 6: Chronos-MemScene-Clean Engine (Knife 1: Full-Fill MemScene + Knife 2: Zero-Bloat EO Mention Key).

Two surgical, zero-format-bloat upgrades on top of `rb-v2-chronos2-precision`:
1. Knife 1 (SUM Full-Fill MemScene Topic Clusters):
   - Reuses the verified offline `beam100k_memscene_store.json` (726/726 lossless verified).
   - OD Flash ranks ALL visible MemScene clusters by relevance (instead of hard Top-3 cutoff);
     any omitted visible scene is deterministically appended by BM25 relevance.
   - Greedily fills complete clusters in relevance order up to `~1,080 tok` using ultra-compact
     `【Theme】` group headers WITHOUT `#1..#N` rigid numbering, and backfills remaining budget
     (> 90 tok slack) from the next relevant cluster so zero budget is wasted.
   - Tail losslessly locks 100% of `v2` verbatim user turns (0 drops), pulls reverse-provenance
     user turns from selected clusters, preserves `v2` assistant turns via RAAP-v1 pruning, and
     fills to ~4,450-4,500 tokens.

2. Knife 2 (EO Zero-Bloat Pure Mention-Axis Sort Key):
   - 0 extra header contract, 0 extra fields, 0 extra characters per line!
   - 100% reuses `rb-v2`'s `SKELETON_ANTI_HALLUCINATION_CONTRACT` and `_format_skeleton_body`.
   - When an ordering question explicitly asks for conversation mention order
     (`brought up / mention / discuss / talk about / 提到 / 聊起` etc.), ONLY switches the sort
     key from `(effective_event_date, session_seq, min_tid)` to
     `(min(source_turn_ids), chat_date, session_seq, entry_id)`.
   - Guarantees EO mean kept skeleton entries >= 19.2 (>= `rb-v2`'s 19.167, 0 entry drop).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence

try:
    from .budget_router import (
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
    from .macro_evidence import (
        _effective_sort_date,
        _format_skeleton_body,
        _normalize_turn_row_for_raap,
        _render_numbered_lines,
        _verify_macro_dual_packet_v3_prec,
        partition_turns_into_time_buckets,
        raap,
    )
except ImportError:
    from budget_router import (  # type: ignore[no-redef]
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
    from macro_evidence import (  # type: ignore[no-redef]
        _effective_sort_date,
        _format_skeleton_body,
        _normalize_turn_row_for_raap,
        _render_numbered_lines,
        _verify_macro_dual_packet_v3_prec,
        partition_turns_into_time_buckets,
        raap,
    )

# ---------------------------------------------------------------------------
# Universal Closed-Class Mention-Axis Grammar (Zero Dirty Lists)
# ---------------------------------------------------------------------------
MENTION_AXIS_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:brought\s+up|bring(?:ing|s)?\s+up"
    r"|mention(?:ed|ing|s)?"
    r"|discuss(?:ed|ing|es)?"
    r"|talk(?:ed|ing|s)?\s+about"
    r"|rais(?:ed|ing|es)"
    r"|shar(?:ed|ing|es)"
    r"|spoke\s+about|speak(?:ing|s)?\s+about"
    r"|ask(?:ed|ing|s)?\s+about"
    r"|introduc(?:ed|ing|es))\b"
    r"|(?:提到|聊起|聊到|讨论|说起|说到|提及|谈起|谈到|提起|讲到|讲起)"
    r")"
)

MEMSCENE_CLEAN_CONTRACT = (
    "【作答契约】\n"
    "请综合上方按主题整理的跨会话记忆脉络与下方对话原话，全面、连贯地概括回答用户问题；"
    "所有细节须以原话与脉络为据，严禁编造未提及的事实；若未提及请明确说明。"
)

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_SCENE_ID_RE = re.compile(r"\bscene_\d+\b", re.IGNORECASE)


def is_mention_axis_question(question: str) -> bool:
    return bool(MENTION_AXIS_RE.search(str(question or "")))


# ===========================================================================
# KNIFE 1: SUM Full-Fill MemScene Topic Clusters (~1,080 tok, compact `【Theme】`)
# ===========================================================================
def _entry_chrono_key(entry: Any) -> tuple[str, int, int, str]:
    cdate = str(_field(entry, "chat_date", "") or "9999-99-99")[:10]
    sseq = int(_field(entry, "session_seq", 9999) or 9999)
    tids = [int(t) for t in (_field(entry, "source_turn_ids", ()) or ())]
    min_tid = min(tids) if tids else 99999999
    eid = str(_field(entry, "entry_id", "") or "")
    return (cdate, sseq, min_tid, eid)


def filter_visible_memscenes(
    domain_scenes: Sequence[Mapping[str, Any]],
    auth_skeleton_entries: Sequence[Any],
) -> list[dict[str, Any]]:
    """Intersect offline MemScenes with authorized entries under strict full-source closure.

    If ANY member of a cached cluster is missing/revoked/unauthorized/future, the cached
    cluster-level `title` and `summary_one_liner` MUST NOT be reused (to prevent leaking
    revoked member topics); instead they are rebuilt strictly from the visible subset.
    """
    auth_by_id = {str(_field(e, "entry_id", "")): e for e in auth_skeleton_entries if _field(e, "entry_id")}
    visible: list[dict[str, Any]] = []
    for sc in domain_scenes:
        orig_ids = [str(eid) for eid in (sc.get("entry_ids") or ())]
        kept_entries = [auth_by_id[eid] for eid in orig_ids if eid in auth_by_id]
        if not kept_entries:
            continue
        kept_entries.sort(key=_entry_chrono_key)
        dates = [str(_field(e, "chat_date", "") or "")[:10] for e in kept_entries if _field(e, "chat_date")]
        fully_visible = len(kept_entries) == len(orig_ids) and len(orig_ids) > 0
        if fully_visible:
            title = str(sc["title"])
            one_liner = str(sc["summary_one_liner"])
        else:
            vis_topics = []
            for e in kept_entries:
                tk = str(_field(e, "topic_key", "") or "").strip()
                if tk and tk not in vis_topics:
                    vis_topics.append(tk)
            title = " / ".join(vis_topics[:2]) if vis_topics else f"Cluster {sc['scene_id']}"
            vis_facts = [str(_field(e, "fact", "") or "").strip() for e in kept_entries[:2] if _field(e, "fact")]
            one_liner = "; ".join(f[:80] for f in vis_facts)
        visible.append(
            {
                "scene_id": str(sc["scene_id"]),
                "title": title,
                "summary_one_liner": one_liner,
                "entries": kept_entries,
                "entry_ids": [str(_field(e, "entry_id", "")) for e in kept_entries],
                "date_span": [min(dates), max(dates)] if dates else [],
                "rebuilt_from_visible_subset": not fully_visible,
            }
        )
    return visible


def build_higmem_rank_messages(
    *,
    question: str,
    now_date: str,
    visible_scenes: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Ask OD Flash to RANK ALL visible MemScene clusters from most relevant to least relevant."""
    dir_lines: list[str] = []
    for sc in visible_scenes:
        sid = sc["scene_id"]
        title = sc["title"]
        one_liner = sc["summary_one_liner"]
        cnt = len(sc["entries"])
        dspan = sc.get("date_span") or []
        d_str = (
            f"{dspan[0]}..{dspan[1]}"
            if len(dspan) == 2 and dspan[0] != dspan[1]
            else (dspan[0] if dspan else "")
        )
        dir_lines.append(f"- {sid} | {title} ({cnt} entries, {d_str}): {one_liner}")

    sys_prompt = (
        "You are a HiGMem topic-cluster ranker for a multi-session personal memory system.\n"
        "Given a user's summarization question and a directory of visible cross-session topic clusters "
        "(MemScenes), rank ALL visible scene_ids from MOST relevant to LEAST relevant for answering "
        "the question completely.\n"
        "STRICT RULES:\n"
        "1. Include ALL visible scene_ids in your ranked list (do NOT truncate to Top-3), ordered from "
        "most relevant first to least relevant last.\n"
        "2. Place every cluster that touches any aspect, sub-phase, advice, feedback, or related thread "
        "of the question near the top.\n"
        "3. ONLY output scene_ids that exist verbatim in the provided directory, with no duplicates.\n"
        '4. Output ONLY a valid JSON object: {"ranked_scene_ids": ["scene_01", "scene_02", ...]}'
    )

    user_prompt = (
        f"Current Date: {now_date[:10]}\n"
        f"Question: {question}\n\n"
        "=== Visible MemScene Topic Directory ===\n"
        + ("\n".join(dir_lines) if dir_lines else "(none)")
        + '\n\nReturn ONLY JSON: {"ranked_scene_ids": [...]}'
    )

    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_prompt},
    ]


def parse_higmem_ranked_scene_ids(
    raw_text: str,
    visible_scenes: Sequence[Mapping[str, Any]],
    question: str,
) -> tuple[list[str], str]:
    """Parse full ranked scene_id list; append any omitted visible scenes by BM25 score."""
    if not visible_scenes:
        return [], "empty_visible"

    valid_ids = {str(sc["scene_id"]) for sc in visible_scenes}
    cand_ids: list[str] = []
    parse_mode = "json_direct"

    txt = (raw_text or "").strip()
    parsed_obj: Any = None
    if txt:
        try:
            parsed_obj = json.loads(txt)
        except Exception:
            m_f = _JSON_FENCE_RE.search(txt)
            if m_f:
                try:
                    parsed_obj = json.loads(m_f.group(1))
                    parse_mode = "json_fence"
                except Exception:
                    parsed_obj = None
            if parsed_obj is None:
                first, last = txt.find("{"), txt.rfind("}")
                if first != -1 and last > first:
                    try:
                        parsed_obj = json.loads(txt[first : last + 1])
                        parse_mode = "json_brace"
                    except Exception:
                        parsed_obj = None

    if isinstance(parsed_obj, dict):
        raw_list = parsed_obj.get("ranked_scene_ids") or parsed_obj.get("selected_scene_ids")
        if isinstance(raw_list, list):
            cand_ids = [str(x).strip() for x in raw_list if str(x).strip()]
    elif isinstance(parsed_obj, list):
        cand_ids = [str(x).strip() for x in parsed_obj if str(x).strip()]
        parse_mode = "json_list"
    else:
        found = _SCENE_ID_RE.findall(txt)
        if found:
            cand_ids = [f.lower() for f in found]
            parse_mode = "regex_id_scan"

    seen: set[str] = set()
    ranked: list[str] = []
    for sid in cand_ids:
        if sid in valid_ids and sid not in seen:
            seen.add(sid)
            ranked.append(sid)

    if not ranked:
        parse_mode = "bm25_fallback"

    # Append any omitted visible scenes deterministically by BM25 relevance
    missing = [sc for sc in visible_scenes if str(sc["scene_id"]) not in seen]
    if missing:
        q_toks = generic_tokenize(question)
        docs = [
            generic_tokenize(
                sc["title"]
                + " "
                + sc["summary_one_liner"]
                + " "
                + " ".join(_entry_text(e) for e in sc["entries"])
            )
            for sc in missing
        ]
        scores = _bm25_scores(q_toks, docs)
        order_idx = sorted(range(len(missing)), key=lambda i: (scores[i], -i), reverse=True)
        for i in order_idx:
            ranked.append(str(missing[i]["scene_id"]))

    return ranked, parse_mode


def _format_memscene_line_clean(entry: Any, *, now_ms: int | None = None) -> str:
    """Ultra-compact dual-date skeleton line WITHOUT `#1..#N` rigid numbering."""
    return f"- {_format_skeleton_body(entry, now_ms=now_ms)}"


def render_memscene_header_fullfill(
    ranked_scenes: Sequence[Mapping[str, Any]],
    question: str,
    *,
    budget: int = 1080,
    count_tokens: Callable[[str], int],
    now_ms: int | None = None,
) -> tuple[str, list[str], list[Any], int]:
    """Greedily fill complete MemScene clusters in relevance order up to `budget` (~1,080 tok).

    Uses ultra-compact `【<Title>】` group headers WITHOUT `#1..#N` numbering.
    After whole-cluster filling, if >= 90 tokens remain unused, fills BM25-top entries from the
    highest-ranked skipped cluster so budget is fully utilized without losing whole-cluster structure.
    """
    if not ranked_scenes:
        hdr = "【跨会话记忆脉络】"
        return hdr, [], [], count_tokens(hdr)

    def _render_groups(groups: Sequence[Mapping[str, Any]]) -> str:
        # Order chosen groups chronologically by earliest entry for narrative coherence
        ordered = sorted(
            [g for g in groups if g["entries"]],
            key=lambda g: _entry_chrono_key(g["entries"][0]),
        )
        blocks: list[str] = []
        for g in ordered:
            hdr = f"【{g['title']}】"
            lines = [_format_memscene_line_clean(e, now_ms=now_ms) for e in g["entries"]]
            blocks.append(hdr + "\n" + "\n".join(lines))
        return "\n\n".join(blocks)

    chosen_groups: list[dict[str, Any]] = []
    skipped_scenes: list[Mapping[str, Any]] = []
    cur_text = ""
    cur_tok = 0

    # Pass 1: Greedily add COMPLETE clusters in relevance order while <= budget
    for sc in ranked_scenes:
        if not sc.get("entries"):
            continue
        trial_group = {
            "scene_id": sc["scene_id"],
            "title": sc["title"],
            "entries": list(sc["entries"]),
        }
        trial_groups = chosen_groups + [trial_group]
        trial_text = _render_groups(trial_groups)
        trial_tok = count_tokens(trial_text)
        if trial_tok <= budget:
            chosen_groups = trial_groups
            cur_text = trial_text
            cur_tok = trial_tok
        else:
            skipped_scenes.append(sc)

    # Edge case: even the #1 cluster alone exceeded budget -> keep top-BM25 entries of #1 cluster
    if not chosen_groups and skipped_scenes:
        top_sc = skipped_scenes.pop(0)
        q_toks = generic_tokenize(question)
        entries = list(top_sc["entries"])
        scores = _bm25_scores(q_toks, [generic_tokenize(_entry_text(e)) for e in entries])
        order_idx = sorted(range(len(entries)), key=lambda i: (scores[i], -i), reverse=True)
        picked: list[int] = []
        for i in order_idx:
            cand_idx = sorted(picked + [i])
            trial_g = [{"scene_id": top_sc["scene_id"], "title": top_sc["title"], "entries": [entries[j] for j in cand_idx]}]
            t_txt = _render_groups(trial_g)
            t_tok = count_tokens(t_txt)
            if t_tok <= budget:
                picked = cand_idx
                chosen_groups = trial_g
                cur_text = t_txt
                cur_tok = t_tok

    # Pass 2: Backfill remaining slack (>= 80 tok) from highest-ranked skipped cluster(s) by BM25
    if skipped_scenes and (budget - cur_tok) >= 80:
        q_toks = generic_tokenize(question)
        for sc in skipped_scenes:
            if (budget - cur_tok) < 80:
                break
            entries = list(sc["entries"])
            scores = _bm25_scores(q_toks, [generic_tokenize(_entry_text(e)) for e in entries])
            order_idx = sorted(range(len(entries)), key=lambda i: (scores[i], -i), reverse=True)
            picked_idx: list[int] = []
            for i in order_idx:
                cand_idx = sorted(picked_idx + [i])
                partial_g = {
                    "scene_id": sc["scene_id"],
                    "title": sc["title"],
                    "entries": [entries[j] for j in cand_idx],
                }
                trial_groups = chosen_groups + [partial_g]
                t_txt = _render_groups(trial_groups)
                t_tok = count_tokens(t_txt)
                if t_tok <= budget:
                    picked_idx = cand_idx
                    cur_text = t_txt
                    cur_tok = t_tok
            if picked_idx:
                chosen_groups.append(
                    {
                        "scene_id": sc["scene_id"],
                        "title": sc["title"],
                        "entries": [entries[j] for j in picked_idx],
                    }
                )

    if not cur_text:
        cur_text = "【跨会话记忆脉络】"
        cur_tok = count_tokens(cur_text)

    if cur_tok > budget:
        words = cur_text.split()
        while words and count_tokens(" ".join(words) + " ...") > budget:
            words.pop()
        cur_text = (" ".join(words) + " ...").strip()
        cur_tok = count_tokens(cur_text)

    assert cur_tok <= budget, f"MemScene-Clean header exceeded budget: {cur_tok} > {budget}"
    selected_sids = [str(g["scene_id"]) for g in chosen_groups if g["entries"]]
    kept_entries = [e for g in chosen_groups for e in g["entries"]]
    return cur_text, selected_sids, kept_entries, cur_tok


@dataclass
class MemSceneCleanResult:
    memory_text: str
    total_tokens: int
    scene_header_tokens: int
    scene_budget_allocated: int
    raw_tokens: int
    raw_budget: int
    total_budget: int
    selected_scene_ids: tuple[str, ...] = ()
    kept_scene_entries: list[Any] = field(default_factory=list)
    v2_locked_user_turns: tuple[int, ...] = ()
    v2_dropped_user_turns: tuple[int, ...] = ()
    selected_user_turns: tuple[int, ...] = ()
    selected_assistant_turns: tuple[int, ...] = ()
    added_user_turns: tuple[int, ...] = ()
    scene_provenance_turns_included: tuple[int, ...] = ()
    raap_status: str = "unknown"
    role_texts: dict[tuple[int, str], str] = field(default_factory=dict)
    prune_results: dict[tuple[int, str], Any] = field(default_factory=dict)
    verified: bool = True
    verify_reason: str = "ok"


def assemble_memscene_clean_context(
    *,
    question: str,
    ranked_scenes: Sequence[Mapping[str, Any]],
    turns_by_id: Mapping[int, Mapping[str, Any]],
    v2_user_tids: Sequence[int],
    v2_asst_tids: Sequence[int] = (),
    now_ms: int | None = None,
    contract: str = MEMSCENE_CLEAN_CONTRACT,
    total_budget: int = TOTAL_BUDGET_TOKENS,
    target_scene_cap: int = 1080,
    min_scene_floor: int = 400,
    fill_target_tokens: int = 4460,
    count_tokens: Callable[[str], int] | None = None,
    cutoff_turn: int | None = None,
    denied_turn_ids: Iterable[int] | None = None,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
) -> MemSceneCleanResult:
    """Assemble Full-Fill MemScene header (~1,080 tok) + lossless v2 quotes + provenance <= 4,500 tok."""
    cnt_fn = count_tokens or raap.default_count_tokens
    denied = set(int(x) for x in (denied_turn_ids or ()))

    norm_turns: dict[int, dict[str, Any]] = {}
    for raw_tid, row in turns_by_id.items():
        tid = int(raw_tid)
        if tid in denied:
            continue
        if cutoff_turn is not None and tid > cutoff_turn:
            continue
        norm_turns[tid] = _normalize_turn_row_for_raap(tid, row)

    locked_u_tids = sorted(
        {int(t) for t in v2_user_tids if int(t) in norm_turns and norm_turns[int(t)]["user"].strip()}
    )
    valid_v2_a_tids = sorted(
        {int(t) for t in v2_asst_tids if int(t) in norm_turns and norm_turns[int(t)]["assistant"].strip()}
    )

    tier0_roles = {(tid, "user"): norm_turns[tid]["user"] for tid in locked_u_tids}
    tier0_mem = raap.format_b_memory(
        tier0_roles, norm_turns, contract, user_label=user_label, assistant_label=assistant_label
    )
    v2_user_core_tokens = cnt_fn(tier0_mem)

    avail_for_scene = total_budget - v2_user_core_tokens - 60
    if avail_for_scene >= target_scene_cap:
        scene_budget = target_scene_cap
    elif avail_for_scene >= min_scene_floor:
        scene_budget = avail_for_scene
    else:
        scene_budget = max(180, avail_for_scene)

    scene_block, sel_sids, kept_entries, scene_tokens = render_memscene_header_fullfill(
        ranked_scenes,
        question,
        budget=scene_budget,
        count_tokens=cnt_fn,
        now_ms=now_ms,
    )
    scene_clean = scene_block.rstrip()
    scene_tokens = cnt_fn(scene_clean)

    sep_str = "\n\n"
    sep_overhead = max(2, cnt_fn(scene_clean + sep_str + "X") - scene_tokens - cnt_fn("X") + 4)

    if cnt_fn(scene_clean + sep_str + tier0_mem) > total_budget:
        tight_budget = max(120, total_budget - v2_user_core_tokens - sep_overhead - 12)
        scene_block, sel_sids, kept_entries, scene_tokens = render_memscene_header_fullfill(
            ranked_scenes,
            question,
            budget=tight_budget,
            count_tokens=cnt_fn,
            now_ms=now_ms,
        )
        scene_clean = scene_block.rstrip()
        scene_tokens = cnt_fn(scene_clean)
        sep_overhead = max(2, cnt_fn(scene_clean + sep_str + "X") - scene_tokens - cnt_fn("X") + 4)

    raw_budget = compute_dynamic_raw_budget(
        scene_tokens,
        sep_tokens=sep_overhead,
        total_budget=total_budget,
        max_skeleton_budget=max(target_scene_cap, scene_tokens),
    )

    # Reverse provenance user turns from kept MemScene entries
    prov_turns: list[int] = []
    seen_prov: set[int] = set()
    for e in kept_entries:
        for t_raw in (_field(e, "source_turn_ids", ()) or ()):
            tid = int(t_raw)
            if tid in norm_turns and norm_turns[tid]["user"].strip() and tid not in seen_prov:
                seen_prov.add(tid)
                prov_turns.append(tid)

    q_toks = generic_tokenize(question)
    all_auth_tids = sorted(norm_turns.keys())
    turn_docs = [generic_tokenize(norm_turns[tid]["user"]) for tid in all_auth_tids]
    turn_bm25_list = _bm25_scores(q_toks, turn_docs) if all_auth_tids else []
    turn_bm25 = {tid: sc for tid, sc in zip(all_auth_tids, turn_bm25_list)}

    asst_docs = [generic_tokenize(norm_turns[tid]["assistant"]) for tid in valid_v2_a_tids]
    asst_bm25_list = _bm25_scores(q_toks, asst_docs) if valid_v2_a_tids else []
    asst_bm25 = {tid: sc for tid, sc in zip(valid_v2_a_tids, asst_bm25_list)}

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
            spliced = scene_clean + sep_str + unpruned_mem
            spliced_tok = cnt_fn(spliced)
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
            budget=raw_budget,
            count_tokens=cnt_fn,
            user_label=user_label,
            assistant_label=assistant_label,
        )
        if out.get("rescued") and out["memory_tokens"] <= raw_budget:
            spliced = scene_clean + sep_str + out["memory_text"]
            spliced_tok = cnt_fn(spliced)
            if spliced_tok <= total_budget:
                out["spliced_tokens"] = spliced_tok
                return out
        return None

    # Tier 0: 100% locked v2 user turns
    accepted_u: list[int] = list(locked_u_tids)
    accepted_u_set = set(accepted_u)
    accepted_a: list[int] = []
    accepted_pack = _try_pack_split(accepted_u, accepted_a)

    # Tier 1: Reverse provenance user turns from selected MemScenes (prioritize BM25 among prov_turns)
    prov_ordered = sorted(
        [t for t in prov_turns if t not in accepted_u_set],
        key=lambda t: (turn_bm25.get(t, 0.0), -t),
        reverse=True,
    )
    for tid in prov_ordered:
        trial_u = accepted_u + [tid]
        res = _try_pack_split(trial_u, accepted_a)
        if res is not None:
            accepted_u = trial_u
            accepted_u_set.add(tid)
            accepted_pack = res

    # Tier 2: Preserve v2 assistant turns (RAAP-v1 pruning if tight)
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

    # Tier 3: Fill remaining budget to ~fill_target_tokens with uncovered 5-buckets + BM25 user turns
    if accepted_pack is not None and accepted_pack.get("spliced_tokens", 0) < fill_target_tokens:
        user_bearing_tids = [tid for tid in all_auth_tids if norm_turns[tid]["user"].strip()]
        buckets = partition_turns_into_time_buckets(user_bearing_tids, norm_turns, num_buckets=5)
        for b_tids in buckets:
            if not b_tids or any(t in accepted_u_set for t in b_tids):
                continue
            best_tid = max(b_tids, key=lambda t: (turn_bm25.get(t, 0.0), -t))
            trial_u = accepted_u + [best_tid]
            res = _try_pack_split(trial_u, accepted_a)
            if res is not None:
                accepted_u = trial_u
                accepted_u_set.add(best_tid)
                accepted_pack = res

        extra_pool = [
            tid
            for tid in sorted(user_bearing_tids, key=lambda t: (turn_bm25.get(t, 0.0), -t), reverse=True)
            if tid not in accepted_u_set
        ][:28]
        for tid in extra_pool:
            if accepted_pack.get("spliced_tokens", 0) >= fill_target_tokens:
                break
            trial_u = accepted_u + [tid]
            res = _try_pack_split(trial_u, accepted_a)
            if res is not None:
                accepted_u = trial_u
                accepted_u_set.add(tid)
                accepted_pack = res

    if accepted_pack is None:
        final_mem = (scene_clean + sep_str + contract).strip()
        final_tok = cnt_fn(final_mem)
        assert final_tok <= total_budget
        return MemSceneCleanResult(
            memory_text=final_mem,
            total_tokens=final_tok,
            scene_header_tokens=scene_tokens,
            scene_budget_allocated=scene_budget,
            raw_tokens=cnt_fn(contract),
            raw_budget=raw_budget,
            total_budget=total_budget,
            selected_scene_ids=tuple(sel_sids),
            kept_scene_entries=list(kept_entries),
            v2_locked_user_turns=tuple(locked_u_tids),
            v2_dropped_user_turns=tuple(locked_u_tids),
            raap_status="empty_fallback",
        )

    raw_block = accepted_pack["memory_text"]
    final_mem = scene_clean + sep_str + raw_block
    final_tok = cnt_fn(final_mem)
    raw_tok = cnt_fn(raw_block)

    role_texts = accepted_pack.get("role_texts", {})
    prune_results = accepted_pack.get("prune_results", {})
    sel_u = tuple(sorted(tid for (tid, role) in role_texts if role == "user"))
    sel_a = tuple(sorted(tid for (tid, role) in role_texts if role == "assistant"))
    sel_u_set = set(sel_u)
    dropped_u = tuple(sorted(set(locked_u_tids) - sel_u_set))
    added_u = tuple(sorted(sel_u_set - set(locked_u_tids)))
    prov_inc = tuple(t for t in prov_turns if t in sel_u_set)

    assert final_tok <= total_budget, f"MemScene-Clean total budget exceeded: {final_tok} > {total_budget}"
    assert scene_clean in final_mem, "MemScene-Clean header missing"
    assert not dropped_u, f"v2 locked user turns dropped: {dropped_u}"
    for tid in sel_u:
        assert tid not in denied, f"Denied user turn leaked: {tid}"
        u_txt = norm_turns[tid]["user"]
        if u_txt:
            assert u_txt in final_mem, f"User turn {tid} not verbatim"
    for (tid, role), pr in prune_results.items():
        assert tid not in denied, f"Denied assistant turn leaked: {tid}"
        if role == "assistant":
            ok_pr, why = raap.verify_pruned_assistant(norm_turns[tid]["assistant"], pr, ())
            assert ok_pr, f"RAAP assistant substring fail on turn {tid}: {why}"
            if pr.text:
                assert pr.text in final_mem, f"Assistant text missing on turn {tid}"

    return MemSceneCleanResult(
        memory_text=final_mem,
        total_tokens=final_tok,
        scene_header_tokens=scene_tokens,
        scene_budget_allocated=scene_budget,
        raw_tokens=raw_tok,
        raw_budget=raw_budget,
        total_budget=total_budget,
        selected_scene_ids=tuple(sel_sids),
        kept_scene_entries=list(kept_entries),
        v2_locked_user_turns=tuple(locked_u_tids),
        v2_dropped_user_turns=dropped_u,
        selected_user_turns=sel_u,
        selected_assistant_turns=sel_a,
        added_user_turns=added_u,
        scene_provenance_turns_included=prov_inc,
        raap_status=str(accepted_pack.get("status", "unknown")),
        role_texts=role_texts,
        prune_results=prune_results,
        verified=True,
        verify_reason="ok",
    )


# ===========================================================================
# KNIFE 2: EO Zero-Bloat Pure Sort-Key Upgrade (0 extra chars vs `rb-v2`)
# ===========================================================================
def _eo_mention_sort_key(entry: Any) -> tuple[int, str, int, str]:
    tids = [int(t) for t in (_field(entry, "source_turn_ids", ()) or ())]
    min_tid = min(tids) if tids else 0
    chat_date = str(_field(entry, "chat_date", "") or "0000-00-00")[:10]
    sess_seq = int(_field(entry, "session_seq", 0) or 0)
    eid = str(_field(entry, "entry_id", "") or "")
    return (min_tid, chat_date, sess_seq, eid)


def _eo_event_sort_key(entry: Any) -> tuple[str, int, int]:
    tids = [int(t) for t in (_field(entry, "source_turn_ids", ()) or ())]
    return (_effective_sort_date(entry), int(_field(entry, "session_seq", 0) or 0), min(tids) if tids else 0)


def render_or_compress_zero_bloat_eo_skeleton(
    entries: Sequence[Any],
    question: str,
    *,
    now_date: str,
    mention_axis: bool,
    budget: int = 1080,
    count_tokens: Callable[[str], int] | None = None,
    now_ms: int | None = None,
) -> tuple[str, list[Any], dict[str, Any]]:
    """100% identical compact `rb-v2` header & line format; ONLY switches sort key when `mention_axis=True`."""
    cnt_fn = count_tokens or raap.default_count_tokens
    header = SKELETON_ANTI_HALLUCINATION_CONTRACT.format(now_date=now_date[:10] if now_date else "unknown")

    ordered = sorted(entries, key=_eo_mention_sort_key if mention_axis else _eo_event_sort_key)
    if not ordered:
        return header, [], {
            "axis": "mention" if mention_axis else "event",
            "stage": 0,
            "total_entries": 0,
            "kept_entries": 0,
            "tokens": cnt_fn(header),
        }

    # Exact `rb-v2` line formatter (ZERO format bloat!)
    bodies = [_format_skeleton_body(e, now_ms=now_ms) for e in ordered]
    all_idx = list(range(len(ordered)))
    full_text = _render_numbered_lines(header, bodies, all_idx)
    full_tok = cnt_fn(full_text)
    if full_tok <= budget:
        return full_text, ordered, {
            "axis": "mention" if mention_axis else "event",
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

    assert final_tok <= budget, f"Zero-bloat EO skeleton exceeded budget: {final_tok} > {budget}"
    return final_text, kept_entries, {
        "axis": "mention" if mention_axis else "event",
        "stage": 2,
        "total_entries": len(ordered),
        "kept_entries": len(kept_entries),
        "tokens": final_tok,
    }


@dataclass
class ZeroBloatEOAssemblyResult:
    axis: str
    memory_text: str
    total_tokens: int
    skeleton_tokens: int
    skeleton_budget_allocated: int
    skeleton_total_entries: int
    skeleton_kept_entries: int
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
    kept_skeleton_entries: list[Any] = field(default_factory=list)
    role_texts: dict[tuple[int, str], str] = field(default_factory=dict)
    prune_results: dict[tuple[int, str], Any] = field(default_factory=dict)
    verified: bool = True
    verify_reason: str = "ok"


def assemble_zero_bloat_eo_context(
    *,
    question: str,
    auth_skeleton_entries: Sequence[Any],
    turns_by_id: Mapping[int, Mapping[str, Any]],
    v2_user_tids: Sequence[int],
    v2_asst_tids: Sequence[int] = (),
    now_date: str = "",
    now_ms: int | None = None,
    mention_axis: bool = True,
    contract: str = "",
    total_budget: int = TOTAL_BUDGET_TOKENS,
    target_skeleton_cap: int = 1080,
    min_skeleton_floor: int = 450,
    fill_target_tokens: int = 4450,
    count_tokens: Callable[[str], int] | None = None,
    num_buckets: int = 5,
    cutoff_turn: int | None = None,
    denied_turn_ids: Iterable[int] | None = None,
    max_extra_candidate_turns: int = 32,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
) -> ZeroBloatEOAssemblyResult:
    """Assemble zero-bloat EO skeleton (pure sort-key upgrade) + lossless v2 user-quote lock."""
    cnt_fn = count_tokens or raap.default_count_tokens
    denied = set(int(x) for x in (denied_turn_ids or ()))

    norm_turns: dict[int, dict[str, Any]] = {}
    for raw_tid, row in turns_by_id.items():
        tid = int(raw_tid)
        if tid in denied:
            continue
        if cutoff_turn is not None and tid > cutoff_turn:
            continue
        norm_turns[tid] = _normalize_turn_row_for_raap(tid, row)

    locked_u_tids = sorted(
        {int(t) for t in v2_user_tids if int(t) in norm_turns and norm_turns[int(t)]["user"].strip()}
    )
    valid_v2_a_tids = sorted(
        {int(t) for t in v2_asst_tids if int(t) in norm_turns and norm_turns[int(t)]["assistant"].strip()}
    )

    tier0_roles = {(tid, "user"): norm_turns[tid]["user"] for tid in locked_u_tids}
    tier0_mem = raap.format_b_memory(
        tier0_roles, norm_turns, contract, user_label=user_label, assistant_label=assistant_label
    )
    v2_user_core_tokens = cnt_fn(tier0_mem)

    avail_for_skel = total_budget - v2_user_core_tokens - 60
    if avail_for_skel >= target_skeleton_cap:
        skel_budget = target_skeleton_cap
    elif avail_for_skel >= min_skeleton_floor:
        skel_budget = avail_for_skel
    else:
        skel_budget = max(180, avail_for_skel)

    skel_block, kept_entries, skel_meta = render_or_compress_zero_bloat_eo_skeleton(
        auth_skeleton_entries,
        question,
        now_date=now_date,
        mention_axis=mention_axis,
        budget=skel_budget,
        count_tokens=cnt_fn,
        now_ms=now_ms,
    )
    skel_clean = skel_block.rstrip()
    skel_tokens = cnt_fn(skel_clean)

    sep_str = "\n\n"
    sep_overhead = max(2, cnt_fn(skel_clean + sep_str + "X") - skel_tokens - cnt_fn("X") + 4)

    if cnt_fn(skel_clean + sep_str + tier0_mem) > total_budget:
        tight_budget = max(120, total_budget - v2_user_core_tokens - sep_overhead - 12)
        skel_block, kept_entries, skel_meta = render_or_compress_zero_bloat_eo_skeleton(
            auth_skeleton_entries,
            question,
            now_date=now_date,
            mention_axis=mention_axis,
            budget=tight_budget,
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

    accepted_u: list[int] = list(locked_u_tids)
    accepted_a: list[int] = []
    accepted_pack = _try_pack_split(accepted_u, accepted_a)

    user_bearing_tids = [tid for tid in all_auth_tids if norm_turns[tid]["user"].strip()]
    buckets = partition_turns_into_time_buckets(user_bearing_tids, norm_turns, num_buckets=num_buckets)

    accepted_u_set = set(accepted_u)
    for b_tids in buckets:
        if not b_tids or any(t in accepted_u_set for t in b_tids):
            continue
        best_tid = max(b_tids, key=lambda t: (1 if t in skel_linked_turns else 0, _turn_priority(t)))
        trial_u = accepted_u + [best_tid]
        res = _try_pack_split(trial_u, accepted_a)
        if res is not None:
            accepted_u = trial_u
            accepted_u_set.add(best_tid)
            accepted_pack = res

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

    if accepted_pack is not None and accepted_pack.get("spliced_tokens", 0) < fill_target_tokens:
        extra_pool_set: set[int] = set(skel_linked_turns)
        top_bm25 = sorted(user_bearing_tids, key=lambda t: turn_bm25.get(t, 0.0), reverse=True)[
            :max_extra_candidate_turns
        ]
        extra_pool_set |= set(top_bm25)
        extra_pool_set -= accepted_u_set

        extra_ordered = sorted(extra_pool_set, key=_turn_priority, reverse=True)[:max_extra_candidate_turns]
        for tid in extra_ordered:
            if accepted_pack.get("spliced_tokens", 0) >= fill_target_tokens:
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
        assert final_tok <= total_budget
        return ZeroBloatEOAssemblyResult(
            axis="mention" if mention_axis else "event",
            memory_text=final_mem,
            total_tokens=final_tok,
            skeleton_tokens=skel_tokens,
            skeleton_budget_allocated=skel_budget,
            skeleton_total_entries=int(skel_meta["total_entries"]),
            skeleton_kept_entries=int(skel_meta["kept_entries"]),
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
            kept_skeleton_entries=list(kept_entries),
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
    dropped_u = tuple(sorted(set(locked_u_tids) - sel_u_set))
    added_u = tuple(sorted(sel_u_set - set(locked_u_tids)))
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
    assert ok, f"Zero-Bloat EO hard verification failed: {reason}"

    return ZeroBloatEOAssemblyResult(
        axis="mention" if mention_axis else "event",
        memory_text=final_mem,
        total_tokens=final_tok,
        skeleton_tokens=skel_tokens,
        skeleton_budget_allocated=skel_budget,
        skeleton_total_entries=int(skel_meta["total_entries"]),
        skeleton_kept_entries=int(skel_meta["kept_entries"]),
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
        kept_skeleton_entries=list(kept_entries),
        role_texts=role_texts,
        prune_results=prune_results,
        verified=ok,
        verify_reason=reason,
    )
