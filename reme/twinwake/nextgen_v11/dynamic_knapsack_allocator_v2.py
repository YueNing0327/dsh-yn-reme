#!/usr/bin/env python3
"""Two-Stage Elastic Floor + Cross-Slot Utility Density Knapsack Budget Allocator v2
for BEAM-1M Ultra-Long Context (Iter 13).

Pure CPU stdlib (+ caller-supplied token counter and span renderer), 0 query-time LLM,
strictly preserves 38 KB Strict-OOD Stacked-GBDT weights and retrieval order.

Upgrades over Iter 9 v1 (fixing 500K `TR -3.57 pp` while preserving all v1 gains):
- Rule 0 (No-Op Passthrough):
  100% inherited from Iter 9. Skip secondary compression when verbatim raw fits
  `<= BUDGET_TOKENS` or when `rb7` already leaves `>= anchor_quota_reserve` headroom.
- Rule 1 (Hard Assistant Reserve):
  100% inherited from Iter 9. Reserve `B_asst_min = min(800, int(0.20 * B_cap))` while
  NEVER dropping any of the Top-6 highest-relevance User slots.
- Rule 2 (Two-Stage Elastic Floor + Cross-Slot Utility Density Knapsack + v2 TR Guardrails):
  - v2 Guardrail 1 (MemAnchor Quota Protection):
    Helper `compute_protected_anchor_budget(...)` computes the per-packet protected
    MemAnchor quota `min(max_anchor_budget, max(target_anchor_budget, full_anchor_tokens))`
    so the assistant knapsack NEVER crowds out MemAnchor slots (keeping 1M MemAnchor
    coverage >= `rb-v10.1-bpg`).
  - v2 Guardrail 2 (Temporal Anchor Sentence Hard Lock):
    Within Tier-A slots, sentences containing explicit dates/update dates (strong temporal
    anchors with `p_tree >= temporal_lock_min_p_tree` or entity hit) or relative/weekday
    temporal anchors co-occurring with query entities receive hard-lock priority in
    Stage 2a-Temporal (capped at `max_temporal_locks_per_slot` per slot and
    `temporal_lock_budget_frac * b_asst_avail` globally), plus a gentle `temporal_boost`
    in Stage 2b bidding and elevated protection during final budget trimming.
  - Strictly re-ordered by original `(session_id, turn_id, sent_idx)` with 100% substring
    fidelity and hard-enforced `<= target_base_budget` (final packet `<= 4,500`).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import re
from typing import Any, Callable, Sequence

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]")
_ENTITY_CAND_RE = re.compile(r"\b(?:[A-Z][a-zA-Z0-9_-]{1,}|[A-Z]{2,}|[0-9]{2,}(?:[.,:/-][0-9]+)*)\b")

# Strong explicit date / year / calendar patterns (EN + ZH)
_STRONG_DATE_RE = re.compile(
    r"(?:"
    r"\b20[0-3]\d[-/.](?:0?[1-9]|1[0-2])(?:[-/.](?:0?[1-9]|[12]\d|3[01]))?\b"
    r"|\b(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])/(?:20\d{2}|\d{2})\b"
    r"|\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?(?:,?\s+\d{4})?\b"
    r"|\b(?:in|by|since|until|before|after|on|from|as of|starting|effective)\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?|20[0-3]\d|Q[1-4])\b"
    r"|20[0-3]\d年(?:\d{1,2}月(?:\d{1,2}[日号])?)?"
    r"|\d{1,2}月\d{1,2}[日号]"
    r")",
    re.IGNORECASE,
)

# Event update / rescheduling / temporal transition cues
_UPDATE_TEMPORAL_CUE_RE = re.compile(
    r"\b(?:rescheduled|postponed|moved|shifted|updated|changed|delayed|extended|canceled|cancelled|deadline|effective|starting|beginning|since|until|originally|previously|now\s+scheduled|pushed\s+back|brought\s+forward)\b",
    re.IGNORECASE,
)

# Relative / weekday / duration temporal anchors (aligned with raap_v1)
_WEAK_TEMPORAL_RE = re.compile(
    r"(?:"
    r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b"
    r"|\b(?:yesterday|today|tomorrow|last\s+(?:week|month|year|night|quarter)|next\s+(?:week|month|year|quarter)|this\s+(?:week|month|year|morning|afternoon|evening))\b"
    r"|\b\d+\s+(?:days?|weeks?|months?|years?|hours?|minutes?)\s+(?:ago|later|earlier|before|after|from\s+now)\b"
    r"|\b(?:first|second|third|fourth|fifth|earlier|later|before|after|subsequently|meanwhile|previously|formerly|recently|currently)\b"
    r"|(?:昨天|今天|明天|上周|下周|上个月|下个月|去年|今年|明年|之前|之后|改期|推迟|提前|截止)"
    r")",
    re.IGNORECASE,
)

_STOPWORDS = frozenset(
    {
        "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
        "have", "has", "had", "do", "does", "did", "will", "would", "could",
        "should", "may", "might", "can", "to", "of", "in", "for", "on", "with",
        "at", "by", "from", "as", "into", "about", "like", "through", "after",
        "over", "between", "out", "against", "during", "without", "before",
        "under", "around", "among", "and", "but", "or", "nor", "so", "yet",
        "not", "no", "yes", "if", "then", "than", "that", "this", "these",
        "those", "it", "its", "he", "she", "they", "them", "their", "we", "us",
        "our", "you", "your", "i", "me", "my", "what", "which", "who", "whom",
        "when", "where", "why", "how", "all", "each", "every", "both", "few",
        "more", "most", "other", "some", "such", "only", "own", "same", "too",
        "very", "just", "also", "now", "here", "there", "up", "down", "any",
        "tell", "please", "remember", "mentioned", "discussed", "conversation",
        "earlier", "previously", "user", "assistant",
    }
)


@dataclass(frozen=True)
class DynamicBudgetConfigV2:
    version: str = "iter13_dynamic_knapsack_v2"
    budget_tokens: int = 4500
    short_assistant_limit: int = 120
    asst_reserve_cap: int = 800
    asst_reserve_frac: float = 0.20
    protect_top_k_users: int = 6
    slot_w_rank: float = 0.45
    slot_w_tree: float = 0.45
    slot_w_entity: float = 0.10
    tier_b_max_tree_thresh: float = 0.25
    tier_b_protect_top_n: int = 4
    top_n_floor_slots: int = 2
    slot_cap_min: int = 250
    slot_cap_frac: float = 0.35
    slot_cap_max: int = 650
    len_penalty_floor: int = 8
    len_penalty_exp: float = 0.65
    jaccard_penalty_weight: float = 0.30
    bridge_single_gaps: bool = True
    # v2 TR Guardrails:
    # 1. MemAnchor quota protection
    protect_memanchor_quota: bool = True
    # 2. Temporal anchor sentence hard lock
    enable_temporal_lock: bool = True
    temporal_lock_min_p_tree: float = 0.15
    max_temporal_locks_per_slot: int = 3
    temporal_lock_budget_frac: float = 0.30
    temporal_bid_boost: float = 1.20

    @property
    def b_asst_min(self) -> int:
        return min(self.asst_reserve_cap, int(self.asst_reserve_frac * self.budget_tokens))

    def fingerprint(self, model_sha256: str = "", source_sha256: str = "") -> str:
        payload = {
            "cfg": asdict(self),
            "model_sha256": model_sha256,
            "source_sha256": source_sha256,
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class SlotCandidate:
    turn_id: int
    session_id: Any
    orig_text: str
    orig_tokens: int
    rank_score: float
    spans: Sequence[Any]
    scores: Sequence[float]
    sent_tokens: Sequence[int]
    is_short: bool


def content_token_set(text: str) -> frozenset[str]:
    toks = _TOKEN_RE.findall(text.lower())
    return frozenset(t for t in toks if len(t) > 1 and t not in _STOPWORDS)


def extract_query_entities(question: str) -> frozenset[str]:
    """Extract salient entity/numeric/content tokens from the question (stdlib only)."""
    ents: set[str] = set()
    for m in _ENTITY_CAND_RE.findall(question):
        low = m.lower()
        if low not in _STOPWORDS:
            ents.add(low)
    for tok in _TOKEN_RE.findall(question.lower()):
        if len(tok) >= 4 and tok not in _STOPWORDS:
            ents.add(tok)
    return frozenset(ents)


def has_entity_hit(query_entities: frozenset[str], text: str) -> bool:
    if not query_entities or not text:
        return False
    low = text.lower()
    text_toks = set(_TOKEN_RE.findall(low))
    return bool(query_entities & text_toks)


def classify_temporal_sentence(
    text: str,
    query_entities: frozenset[str],
    *,
    p_tree: float,
    min_p_tree: float = 0.15,
) -> dict[str, bool]:
    """Classify whether a sentence qualifies for v2 Temporal Anchor Hard Lock.

    Returns dict with:
      - `is_strong_date`: explicit calendar date / year / update-date expression
      - `is_update_temporal`: update/reschedule cue co-occurring with temporal marker
      - `is_weak_temporal`: relative/weekday/duration temporal expression
      - `entity_hit`: sentence shares at least one salient query entity
      - `lock_eligible`: qualifies for Stage 2a-Temporal hard lock
      - `is_any_temporal`: qualifies for gentle Stage 2b temporal bidding boost
    """
    if not text:
        return {
            "is_strong_date": False,
            "is_update_temporal": False,
            "is_weak_temporal": False,
            "entity_hit": False,
            "lock_eligible": False,
            "is_any_temporal": False,
        }
    is_strong = bool(_STRONG_DATE_RE.search(text))
    is_weak = bool(_WEAK_TEMPORAL_RE.search(text))
    is_update = bool(_UPDATE_TEMPORAL_CUE_RE.search(text)) and (is_strong or is_weak)
    ent_hit = has_entity_hit(query_entities, text)
    # Hard lock when:
    #   (a) strong explicit date / update-date AND (p_tree >= min_p_tree OR entity_hit)
    #   (b) weak/relative temporal anchor AND entity_hit AND p_tree >= min_p_tree
    lock_eligible = bool(
        ((is_strong or is_update) and (p_tree >= min_p_tree or ent_hit))
        or (is_weak and ent_hit and p_tree >= min_p_tree)
    )
    return {
        "is_strong_date": is_strong,
        "is_update_temporal": is_update,
        "is_weak_temporal": is_weak,
        "entity_hit": ent_hit,
        "lock_eligible": lock_eligible,
        "is_any_temporal": bool(is_strong or is_update or is_weak),
    }


def compute_protected_anchor_budget(
    *,
    full_anchor_tokens: int,
    target_anchor_budget: int,
    max_anchor_budget: int,
    hdr_extra_tokens: int = 0,
    protect_memanchor_quota: bool = True,
) -> int:
    """v2 Guardrail 1: Reserve exact MemAnchor quota so assistant knapsack never crowds out MemAnchors.

    When `protect_memanchor_quota=True`:
      - If full eligible anchors fit within `max_anchor_budget`, reserve `max(target_anchor_budget, full_anchor_tokens)`
        (capped at `max_anchor_budget`), plus `hdr_extra_tokens` if needed so `avail_anchor_budget` reaches full fit.
      - If full eligible anchors exceed `max_anchor_budget`, reserve full `max_anchor_budget` (e.g., 750 tok)
        instead of the smaller `target_anchor_budget` (650 tok), ensuring MemAnchor coverage >= `rb-v10.1-bpg`.
    """
    if not protect_memanchor_quota:
        return int(target_anchor_budget)
    if full_anchor_tokens <= 0:
        return int(target_anchor_budget)
    needed = min(int(max_anchor_budget), max(int(target_anchor_budget), int(full_anchor_tokens)))
    return needed + max(0, int(hdr_extra_tokens))


def jaccard_sim(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    union = len(a) + len(b) - inter
    return inter / union if union > 0 else 0.0


def check_noop_passthrough(
    *,
    verb_raw_tokens: int,
    rb7_tokens: int,
    overlay_reserve: int,
    target_anchor_budget: int,
    safety_margin: int,
    budget_tokens: int = 4500,
) -> str | None:
    """Rule 0: Determine if secondary compression should be completely skipped."""
    if verb_raw_tokens + overlay_reserve + target_anchor_budget + safety_margin <= budget_tokens:
        return "noop_verbatim_fit"
    free_headroom = budget_tokens - rb7_tokens - safety_margin
    if free_headroom >= target_anchor_budget:
        return "noop_untouched_rb7"
    return None


def enforce_hard_assistant_reserve(
    *,
    u_tids: Sequence[int],
    u_sim_by_tid: dict[int, float],
    measure_user_only_tokens: Callable[[list[int]], int],
    target_base_budget: int,
    cfg: DynamicBudgetConfigV2,
) -> dict[str, Any]:
    """Rule 1: Guarantee Hard Assistant Reserve `B_asst_min = min(800, 0.20 * B_cap)`
    while NEVER dropping any of the Top-K (`K=6`) highest-relevance User slots.
    """
    u_list = list(u_tids)
    ranked_desc = sorted(u_list, key=lambda tid: (-float(u_sim_by_tid.get(tid, 0.0)), int(tid)))
    protected_u = set(ranked_desc[: cfg.protect_top_k_users])
    trimmable_asc = list(reversed(ranked_desc[cfg.protect_top_k_users :]))

    kept_set = set(u_list)
    trimmed_u: list[int] = []
    b_asst_min = cfg.b_asst_min

    kept_ordered = [tid for tid in u_list if tid in kept_set]
    user_only_tok = int(measure_user_only_tokens(kept_ordered))

    if target_base_budget - user_only_tok < b_asst_min:
        for cand_tid in trimmable_asc:
            if cand_tid in protected_u:
                continue
            kept_set.remove(cand_tid)
            trimmed_u.append(cand_tid)
            kept_ordered = [tid for tid in u_list if tid in kept_set]
            user_only_tok = int(measure_user_only_tokens(kept_ordered))
            if target_base_budget - user_only_tok >= b_asst_min:
                break

    b_asst_avail = max(0, target_base_budget - user_only_tok)
    return {
        "kept_u_tids": kept_ordered,
        "protected_u_tids": sorted(protected_u),
        "trimmed_u_tids": trimmed_u,
        "user_only_tokens": user_only_tok,
        "b_asst_min": b_asst_min,
        "b_asst_avail": b_asst_avail,
        "reserve_satisfied": b_asst_avail >= b_asst_min,
    }


def compute_slot_soft_cap(orig_tokens: int, cfg: DynamicBudgetConfigV2) -> int:
    if orig_tokens <= cfg.short_assistant_limit:
        return orig_tokens
    return min(orig_tokens, max(cfg.slot_cap_min, int(cfg.slot_cap_frac * orig_tokens)), cfg.slot_cap_max)


def allocate_assistant_knapsack_v2(
    *,
    slots: Sequence[SlotCandidate],
    question: str,
    b_asst_avail: int,
    cfg: DynamicBudgetConfigV2,
    render_spans_fn: Callable[[str, Sequence[Any], Sequence[int]], tuple[str, tuple[str, ...]]],
    verify_fidelity_fn: Callable[[str, Sequence[str]], bool],
    format_and_count_fn: Callable[[dict[int, str]], tuple[str, int]],
    target_base_budget: int,
    count_tokens: Callable[[str], int],
) -> dict[str, Any]:
    """Rule 2 (v2): Two-Stage Elastic Floor + Temporal Anchor Sentence Hard Lock
    + Cross-Slot Utility Density Knapsack.
    """
    if not slots or b_asst_avail <= 0:
        mem_txt, mem_tok = format_and_count_fn({})
        return {
            "rendered_by_tid": {},
            "memory_text": mem_txt,
            "memory_tokens": mem_tok,
            "kept_a_tids": [],
            "tier_b_zeroed_tids": [],
            "selected_sent_records": [],
            "slot_diagnostics": {},
            "fidelity_failures": 0,
            "repack_mode": "user_only_floor",
            "asst_new_tokens": 0,
            "knapsack_selected_sents": 0,
            "temporal_locked_sents": 0,
            "temporal_lock_candidates": 0,
        }

    q_entities = extract_query_entities(question)

    # Stage 1: Compute slot utility u_i and classify Tier-A / Tier-B
    rank_scores = [float(s.rank_score) for s in slots]
    r_min, r_max = min(rank_scores), max(rank_scores)
    r_span = r_max - r_min

    slot_meta: dict[int, dict[str, Any]] = {}
    for s in slots:
        norm_rank = ((float(s.rank_score) - r_min) / r_span) if r_span > 1e-12 else 0.5
        max_p = 1.0 if s.is_short else (max((float(x) for x in s.scores), default=0.0))
        ent_hit = 1.0 if has_entity_hit(q_entities, s.orig_text) else 0.0
        u_i = cfg.slot_w_rank * norm_rank + cfg.slot_w_tree * max_p + cfg.slot_w_entity * ent_hit
        slot_meta[s.turn_id] = {
            "slot": s,
            "norm_rank": norm_rank,
            "max_p_tree": max_p,
            "entity_hit": ent_hit,
            "u_slot": u_i,
            "soft_cap": compute_slot_soft_cap(s.orig_tokens, cfg),
        }

    ordered_by_u = sorted(
        slots,
        key=lambda s: (-slot_meta[s.turn_id]["u_slot"], -float(s.rank_score), int(s.turn_id)),
    )

    tier_a_slots: list[SlotCandidate] = []
    tier_b_zeroed: list[int] = []
    for rank_1based, s in enumerate(ordered_by_u, 1):
        meta = slot_meta[s.turn_id]
        meta["slot_rank"] = rank_1based
        if (meta["max_p_tree"] < cfg.tier_b_max_tree_thresh) and (rank_1based > cfg.tier_b_protect_top_n):
            meta["tier"] = "Tier-B"
            tier_b_zeroed.append(s.turn_id)
        else:
            meta["tier"] = "Tier-A"
            tier_a_slots.append(s)

    # Build global sentence candidate pool for Tier-A slots
    candidates: list[dict[str, Any]] = []
    by_tid_cands: dict[int, list[dict[str, Any]]] = {}
    temporal_lock_candidates = 0

    for s in tier_a_slots:
        meta = slot_meta[s.turn_id]
        u_slot = float(meta["u_slot"])
        tid_list: list[dict[str, Any]] = []
        if s.is_short or not s.spans:
            tok = max(1, int(s.orig_tokens))
            tinfo = classify_temporal_sentence(
                s.orig_text, q_entities, p_tree=1.0, min_p_tree=cfg.temporal_lock_min_p_tree
            )
            if tinfo["lock_eligible"]:
                temporal_lock_candidates += 1
            item = {
                "turn_id": s.turn_id,
                "session_id": s.session_id,
                "sent_idx": 0,
                "is_whole_short": True,
                "p_tree": 1.0,
                "u_slot": u_slot,
                "tokens": tok,
                "content_set": content_token_set(s.orig_text),
                "base_density": (1.0 * (0.5 + 0.5 * u_slot)) / (max(tok, cfg.len_penalty_floor) ** cfg.len_penalty_exp),
                "max_jaccard": 0.0,
                "selected": False,
                "is_floor": False,
                "is_temporal_lock": False,
                "temporal_info": tinfo,
                "chosen_rho": 0.0,
            }
            candidates.append(item)
            tid_list.append(item)
        else:
            for idx, sp in enumerate(s.spans):
                p_val = float(s.scores[idx]) if idx < len(s.scores) else 0.0
                tok = max(1, int(s.sent_tokens[idx]))
                sp_text = sp.text if hasattr(sp, "text") else str(sp)
                tinfo = classify_temporal_sentence(
                    sp_text, q_entities, p_tree=p_val, min_p_tree=cfg.temporal_lock_min_p_tree
                )
                if tinfo["lock_eligible"]:
                    temporal_lock_candidates += 1
                item = {
                    "turn_id": s.turn_id,
                    "session_id": s.session_id,
                    "sent_idx": int(sp.idx) if hasattr(sp, "idx") else idx,
                    "is_whole_short": False,
                    "p_tree": p_val,
                    "u_slot": u_slot,
                    "tokens": tok,
                    "content_set": content_token_set(sp_text),
                    "base_density": (p_val * (0.5 + 0.5 * u_slot)) / (max(tok, cfg.len_penalty_floor) ** cfg.len_penalty_exp),
                    "max_jaccard": 0.0,
                    "selected": False,
                    "is_floor": False,
                    "is_temporal_lock": False,
                    "temporal_info": tinfo,
                    "chosen_rho": 0.0,
                }
                candidates.append(item)
                tid_list.append(item)
        by_tid_cands[s.turn_id] = tid_list

    slot_used_tok: dict[int, int] = {s.turn_id: 0 for s in tier_a_slots}
    selected_items: list[dict[str, Any]] = []
    total_used_tok = 0
    active_slots: set[int] = set()
    slot_header_est = 8

    def _can_fit(item: dict[str, Any], *, ignore_cap: bool = False) -> bool:
        tid = item["turn_id"]
        extra_hdr = slot_header_est if tid not in active_slots else 0
        if total_used_tok + item["tokens"] + extra_hdr > b_asst_avail:
            return False
        if not ignore_cap:
            cap = int(slot_meta[tid]["soft_cap"])
            if slot_used_tok[tid] + item["tokens"] > cap:
                return False
        return True

    def _effective_rho(item: dict[str, Any]) -> float:
        rho = item["base_density"] * (1.0 - cfg.jaccard_penalty_weight * item["max_jaccard"])
        if cfg.enable_temporal_lock and item["temporal_info"]["is_any_temporal"]:
            rho *= cfg.temporal_bid_boost
        return rho

    def _select_item(
        item: dict[str, Any],
        *,
        rho: float,
        is_floor: bool = False,
        is_temporal_lock: bool = False,
    ) -> None:
        nonlocal total_used_tok
        tid = item["turn_id"]
        extra_hdr = slot_header_est if tid not in active_slots else 0
        item["selected"] = True
        item["is_floor"] = is_floor
        item["is_temporal_lock"] = is_temporal_lock
        item["chosen_rho"] = rho
        active_slots.add(tid)
        slot_used_tok[tid] += item["tokens"]
        total_used_tok += item["tokens"] + extra_hdr
        selected_items.append(item)
        sel_set = item["content_set"]
        if sel_set:
            for other in candidates:
                if other["selected"]:
                    continue
                sim = jaccard_sim(other["content_set"], sel_set)
                if sim > other["max_jaccard"]:
                    other["max_jaccard"] = sim

    # Stage 2a: Elastic Floor — Top-2 Tier-A slots each get 1 guaranteed sentence (highest p_tree)
    for s in tier_a_slots[: cfg.top_n_floor_slots]:
        tid_cands = by_tid_cands.get(s.turn_id, [])
        if not tid_cands:
            continue
        ordered_cands = sorted(tid_cands, key=lambda it: (-it["p_tree"], -it["base_density"], it["sent_idx"]))
        for it in ordered_cands:
            if _can_fit(it, ignore_cap=False):
                _select_item(it, rho=_effective_rho(it), is_floor=True)
                break
        else:
            for it in sorted(tid_cands, key=lambda it: (it["tokens"], -it["p_tree"])):
                if _can_fit(it, ignore_cap=True):
                    _select_item(it, rho=_effective_rho(it), is_floor=True)
                    break

    # Stage 2a-Temporal (v2 Guardrail 2): Hard-lock high-value temporal anchor sentences in Tier-A
    temporal_locked_count = 0
    if cfg.enable_temporal_lock and cfg.max_temporal_locks_per_slot > 0 and cfg.temporal_lock_budget_frac > 0.0:
        temporal_budget_cap = int(b_asst_avail * cfg.temporal_lock_budget_frac)
        temporal_used_tok = 0
        slot_temporal_cnt: dict[int, int] = {s.turn_id: 0 for s in tier_a_slots}

        temp_pool = [it for it in candidates if (not it["selected"]) and it["temporal_info"]["lock_eligible"]]
        # Prioritize: entity_hit + update_temporal + strong_date + high p_tree + high u_slot
        temp_pool.sort(
            key=lambda it: (
                -int(it["temporal_info"]["entity_hit"]),
                -int(it["temporal_info"]["is_update_temporal"]),
                -int(it["temporal_info"]["is_strong_date"]),
                -float(it["p_tree"]),
                -float(it["u_slot"]),
                int(it["turn_id"]),
                int(it["sent_idx"]),
            )
        )
        for it in temp_pool:
            if it["selected"]:
                continue
            tid = it["turn_id"]
            if slot_temporal_cnt[tid] >= cfg.max_temporal_locks_per_slot:
                continue
            if temporal_used_tok + it["tokens"] > temporal_budget_cap:
                continue
            # Avoid locking near-exact duplicate temporal sentences
            if it["max_jaccard"] >= 0.80:
                continue
            if not _can_fit(it, ignore_cap=False):
                continue
            _select_item(it, rho=_effective_rho(it), is_floor=False, is_temporal_lock=True)
            slot_temporal_cnt[tid] += 1
            temporal_used_tok += it["tokens"]
            temporal_locked_count += 1

    # Stage 2b: Global Cross-Slot Utility Density Knapsack Bidding
    while True:
        best_item: dict[str, Any] | None = None
        best_rho = -1.0
        for it in candidates:
            if it["selected"]:
                continue
            if not _can_fit(it, ignore_cap=False):
                continue
            rho = _effective_rho(it)
            if rho > best_rho:
                best_rho = rho
                best_item = it
        if best_item is None or best_rho <= 0.0:
            break
        _select_item(best_item, rho=best_rho, is_floor=False, is_temporal_lock=False)

    # Optional single-sentence gap bridging within Tier-A slots if budget & cap allow
    if cfg.bridge_single_gaps:
        for s in tier_a_slots:
            if s.is_short or not s.spans:
                continue
            tid_cands = by_tid_cands.get(s.turn_id, [])
            by_sidx = {it["sent_idx"]: it for it in tid_cands}
            sel_idxs = sorted(it["sent_idx"] for it in tid_cands if it["selected"])
            for a, b in zip(sel_idxs, sel_idxs[1:]):
                if b == a + 2 and (a + 1) in by_sidx:
                    mid = by_sidx[a + 1]
                    if not mid["selected"] and _can_fit(mid, ignore_cap=False):
                        _select_item(mid, rho=_effective_rho(mid), is_floor=False)

    # Render strictly in original (session_id, turn_id, sent_idx) order with 100% substring fidelity
    slot_by_tid = {s.turn_id: s for s in tier_a_slots}
    fidelity_failures = 0

    def _render_current() -> tuple[dict[int, str], str, int]:
        nonlocal fidelity_failures
        by_tid_sel: dict[int, list[dict[str, Any]]] = {}
        for it in selected_items:
            by_tid_sel.setdefault(it["turn_id"], []).append(it)

        rendered_by_tid: dict[int, str] = {}
        for tid in sorted(by_tid_sel.keys()):
            s = slot_by_tid[tid]
            items = by_tid_sel[tid]
            if s.is_short or not s.spans:
                rendered_by_tid[tid] = s.orig_text
                continue
            kept_idxs = sorted(it["sent_idx"] for it in items)
            if len(kept_idxs) >= len(s.spans):
                rendered_by_tid[tid] = s.orig_text
                continue
            txt, segs = render_spans_fn(s.orig_text, s.spans, kept_idxs)
            if verify_fidelity_fn(s.orig_text, segs):
                rendered_by_tid[tid] = txt
            else:
                fidelity_failures += 1
        mem_txt, mem_tok = format_and_count_fn(rendered_by_tid)
        return rendered_by_tid, mem_txt, mem_tok

    rendered_by_tid, mem_txt, mem_tok = _render_current()

    # Strict budget enforcement: pop regular items first, then temporal locks, then floor items
    while mem_tok > target_base_budget and selected_items:
        drop_idx = min(
            range(len(selected_items)),
            key=lambda i: (
                2 if selected_items[i]["is_floor"] else (1 if selected_items[i]["is_temporal_lock"] else 0),
                selected_items[i]["chosen_rho"],
            ),
        )
        selected_items.pop(drop_idx)
        rendered_by_tid, mem_txt, mem_tok = _render_current()

    ordered_records = sorted(
        (
            {
                "session_id": it["session_id"],
                "turn_id": it["turn_id"],
                "sent_idx": it["sent_idx"],
                "p_tree": round(float(it["p_tree"]), 5),
                "rho": round(float(it["chosen_rho"]), 6),
                "is_floor": bool(it["is_floor"]),
                "is_temporal_lock": bool(it["is_temporal_lock"]),
            }
            for it in selected_items
        ),
        key=lambda r: (str(r["session_id"]), int(r["turn_id"]), int(r["sent_idx"])),
    )

    kept_a_tids = sorted(rendered_by_tid.keys())
    asst_new_tok = sum(int(count_tokens(rendered_by_tid[tid])) for tid in kept_a_tids)
    final_temporal_locked = sum(1 for it in selected_items if it["is_temporal_lock"])

    slot_diags: dict[int, dict[str, Any]] = {}
    for s in slots:
        m = slot_meta[s.turn_id]
        slot_diags[s.turn_id] = {
            "tier": m["tier"],
            "slot_rank": m["slot_rank"],
            "u_slot": round(float(m["u_slot"]), 4),
            "norm_rank": round(float(m["norm_rank"]), 4),
            "max_p_tree": round(float(m["max_p_tree"]), 4),
            "entity_hit": bool(m["entity_hit"] > 0.5),
            "soft_cap": int(m["soft_cap"]),
            "orig_tokens": int(s.orig_tokens),
            "kept_tokens": int(count_tokens(rendered_by_tid[s.turn_id])) if s.turn_id in rendered_by_tid else 0,
        }

    repack_mode = "dynamic_knapsack_v2" if kept_a_tids else "user_only_floor"
    return {
        "rendered_by_tid": rendered_by_tid,
        "memory_text": mem_txt,
        "memory_tokens": mem_tok,
        "kept_a_tids": kept_a_tids,
        "tier_b_zeroed_tids": sorted(tier_b_zeroed),
        "selected_sent_records": ordered_records,
        "slot_diagnostics": slot_diags,
        "fidelity_failures": fidelity_failures,
        "repack_mode": repack_mode,
        "asst_new_tokens": asst_new_tok,
        "knapsack_selected_sents": len(selected_items),
        "temporal_locked_sents": final_temporal_locked,
        "temporal_lock_candidates": temporal_lock_candidates,
    }
