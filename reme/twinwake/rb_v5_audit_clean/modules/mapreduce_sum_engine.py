"""Query-Guided K=3 Temporal Map-Reduce Synthesis Engine (Bilingual Header/Contract, Audit-Clean).

Hard Invariants:
1. Strict Full-Source Closure:
   - Every reduced fact MUST bind to 100% authorized, non-revoked, <= cutoff, <= now physical
     `turn_id`(s) belonging to the current segment. Unreferenced, cross-segment, or mixed-illegal
     citations are 100% rejected.
2. Zero Unknown Dates:
   - Physical timestamps (`session_timestamp` / `spoken_at` / `known_at` / `time`) are preserved
     and bound directly from physical records (never overwritten by LLM guesses or `unknown`).
3. Bilingual Adaptive Header & Contract with configurable generic role labels (zero hardcoded persona).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

try:
    from .budget_router import (
        TOTAL_BUDGET_TOKENS,
        _bm25_scores,
        _date_to_ordinal_ms,
        compute_dynamic_raw_budget,
        generic_tokenize,
    )
    from .macro_evidence import (
        _normalize_turn_row_for_raap,
        partition_turns_into_time_buckets,
        raap,
    )
except ImportError:
    from budget_router import (  # type: ignore[no-redef]
        TOTAL_BUDGET_TOKENS,
        _bm25_scores,
        _date_to_ordinal_ms,
        compute_dynamic_raw_budget,
        generic_tokenize,
    )
    from macro_evidence import (  # type: ignore[no-redef]
        _normalize_turn_row_for_raap,
        partition_turns_into_time_buckets,
        raap,
    )

MAPREDUCE_HEADER_PREFIX_ZH = "【跨时段主题事实脉络"
MAPREDUCE_HEADER_TITLE_ZH = "【跨时段主题事实脉络（早/中/晚三时段覆盖，细节以原话为准）】"
MAPREDUCE_CONTRACT_ZH = (
    "【作答契约】\n"
    "请综合上方按早/中/晚三时段抽取的主题事实脉络与下方对话原话，全面、准确、连贯地概括回答用户问题；"
    "务必保留具体名称、数字、日期、决策与演变细节，所有陈述须以原话与脉络为据，严禁编造未提及的事实；若未提及请明确说明。"
)

MAPREDUCE_HEADER_PREFIX_EN = "[Cross-Period Thematic Fact Timeline"
MAPREDUCE_HEADER_TITLE_EN = (
    "[Cross-Period Thematic Fact Timeline (Early / Mid / Late Coverage; Refer to Verbatim Transcript for Details)]"
)
MAPREDUCE_CONTRACT_EN = (
    "[Answer Contract]\n"
    "Synthesize the cross-period thematic fact timeline above (Early / Mid / Late segments) together with "
    "the verbatim conversation transcript below to provide a comprehensive, accurate, and coherent summary "
    "answering the user's question. Preserve concrete names, numbers, dates, decisions, and progression details. "
    "Ground every statement strictly in the timeline and transcript; never fabricate unmentioned facts, "
    "and explicitly state if something was not mentioned."
)

_SEGMENT_NAMES = ("Early (1/3)", "Mid (2/3)", "Late (3/3)")
_TURN_TAG_RE = re.compile(
    r"\[?\s*(?:(?P<date>\d{4}-\d{2}-\d{2}|unknown)\s*\|\s*)?(?:Turn\s*#?|T)(?P<tid>\d+)\s*\]?",
    re.IGNORECASE,
)
_LEADING_BULLET_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s*")
_NONE_LINE_RE = re.compile(r"^(?:none|n/a|null|无|无相关事实|无相关内容)\.?$", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_TUTORIAL_WALKTHROUGH_RE = re.compile(
    r"\bwalk\s+me\s+through\s+(?:how\s+to|[a-z]+ing\s+(?:up|in|out|a|an|the)?)\b",
    re.IGNORECASE,
)
_EXPLICIT_SUMMARY_RE = re.compile(r"(?:\bsummar(?:y|ize|ise)\b|\brecap\b|\boverview\b|总结|概括)", re.IGNORECASE)
_MEMORY_RECAP_CUE_RE = re.compile(
    r"(?:\bsummar(?:y|ize|ise)\b|\brecap\b|\boverview\b|\bover\s+time\b|\bso\s+far\b|"
    r"\bprogressed\b|\bdeveloped\b|\bthroughout\b|\bour\s+conversations?\b|\brecent\s+conversations?\b|"
    r"\bwe(?:'ve|\s+have)?\s+(?:discussed|talked\s+about)\b|\bmy\s+(?:progress|journey|plans|goals)\b|"
    r"总结|概括|回顾|梳理|脉络|进展|历程)",
    re.IGNORECASE,
)


def is_chinese_question(question: str) -> bool:
    """Return True if the question contains CJK characters (Chinese)."""
    return bool(_CJK_RE.search(question or ""))


def get_header_title_and_prefix(question: str) -> tuple[str, str]:
    """Return (header_title, header_prefix) matched to the question's language."""
    if is_chinese_question(question):
        return MAPREDUCE_HEADER_TITLE_ZH, MAPREDUCE_HEADER_PREFIX_ZH
    return MAPREDUCE_HEADER_TITLE_EN, MAPREDUCE_HEADER_PREFIX_EN


def get_answer_contract(question: str) -> str:
    """Return answer contract matched to the question's language."""
    if is_chinese_question(question):
        return MAPREDUCE_CONTRACT_ZH
    return MAPREDUCE_CONTRACT_EN


def is_mapreduce_sum_route(question: str, decision: Any) -> bool:
    """General semantic gate for SUM Map-Reduce channel (zero category peeking).

    Triggers strictly on macro synthesis queries that are NOT event-ordering queries
    (allowing explicit summary requests that happen to mention words like 'timeline'),
    while excluding non-historical procedural walkthrough tutorials (`walk me through how to ...`).
    """
    if decision is None:
        return False
    if getattr(decision, "mode", None) != "macro":
        return False
    if not getattr(decision, "synthesis_grammar_hit", False):
        return False
    q = question or ""
    if getattr(decision, "ordering_grammar_hit", False) and not _EXPLICIT_SUMMARY_RE.search(q):
        return False
    if _TUTORIAL_WALKTHROUGH_RE.search(q) and not _MEMORY_RECAP_CUE_RE.search(q):
        return False
    return True


def _compact_anchor(text: str, max_chars: int = 120) -> str:
    s = _WS_RE.sub(" ", (text or "").strip())
    if not s:
        return ""
    if len(s) <= max_chars:
        return s
    cut = s[:max_chars].rsplit(" ", 1)[0]
    if len(cut) < max_chars // 2:
        cut = s[:max_chars]
    return cut.rstrip(" ,;:-") + "..."


_ISO_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _extract_physical_iso_date(norm_row: Mapping[str, Any]) -> str:
    """Extract canonical YYYY-MM-DD from physical turn timestamp fields (never returns 'unknown')."""
    for k in ("session_timestamp", "spoken_at", "known_at", "time"):
        val = norm_row.get(k)
        if val is None:
            continue
        if isinstance(val, (int, float)):
            ms = int(round(float(val) * 1000.0)) if abs(float(val)) < 1e11 else int(round(float(val)))
            return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        s = str(val).strip()
        if not s or s.lower() == "unknown":
            continue
        m = _ISO_DATE_RE.search(s)
        if m:
            return m.group(1)
    raise ValueError(f"Physical turn {norm_row.get('id')} is missing a valid ISO date")


def _format_map_turn_line(tid: int, norm_row: Mapping[str, Any], asst_anchor_chars: int = 120) -> str:
    date_s = _extract_physical_iso_date(norm_row)
    u_txt = str(norm_row.get("user") or "").strip()
    a_brief = _compact_anchor(str(norm_row.get("assistant") or ""), max_chars=asst_anchor_chars)
    if a_brief:
        return f"[{date_s} | Turn #{tid}] User: {u_txt}\n  [Asst brief: {a_brief}]"
    return f"[{date_s} | Turn #{tid}] User: {u_txt}"


@dataclass
class TemporalSegment:
    seg_idx: int
    seg_name: str
    turn_ids: tuple[int, ...]
    date_start: str
    date_end: str
    text: str
    tokens: int


def split_authorized_turns_into_k_segments(
    turns_by_id: Mapping[int, Mapping[str, Any]],
    *,
    count_tokens: Callable[[str], int],
    k: int = 3,
    now: str | int | float | datetime | None = None,
    cutoff_turn: int | None = None,
    denied_turn_ids: Iterable[int] | None = None,
    asst_anchor_chars: int = 120,
) -> tuple[dict[int, dict[str, Any]], list[TemporalSegment]]:
    """Strictly filter authorized turns (permission, revocation, cutoff, now) and partition into K segments."""
    denied = {int(x) for x in (denied_turn_ids or ())}
    now_ms = _date_to_ordinal_ms(now) if now is not None else None
    norm_turns: dict[int, dict[str, Any]] = {}
    for raw_tid, row in turns_by_id.items():
        tid = int(raw_tid)
        if tid in denied:
            continue
        if cutoff_turn is not None and tid > cutoff_turn:
            continue
        if row.get("authorized") is False or row.get("revoked") is True:
            continue
        norm_row = _normalize_turn_row_for_raap(tid, row)
        if now_ms is not None:
            known_ts = _date_to_ordinal_ms(norm_row.get("known_at") or norm_row.get("session_timestamp"))
            if known_ts is None or known_ts > now_ms:
                continue
        norm_turns[tid] = norm_row

    ordered_tids = [tid for tid in sorted(norm_turns.keys()) if norm_turns[tid]["user"].strip()]
    if not ordered_tids:
        return norm_turns, []

    turn_lines: list[tuple[int, str, int, str]] = []
    total_toks = 0
    for tid in ordered_tids:
        d_s = _extract_physical_iso_date(norm_turns[tid])
        line = _format_map_turn_line(tid, norm_turns[tid], asst_anchor_chars=asst_anchor_chars)
        t_tok = max(1, count_tokens(line))
        turn_lines.append((tid, line, t_tok, d_s))
        total_toks += t_tok

    n = len(turn_lines)
    eff_k = min(k, n)
    target_per_seg = total_toks / float(eff_k)

    buckets: list[list[tuple[int, str, int, str]]] = [[] for _ in range(eff_k)]
    cur_seg = 0
    cur_toks = 0
    for idx, item in enumerate(turn_lines):
        remaining_items = n - idx
        remaining_segs = eff_k - cur_seg
        if cur_seg < eff_k - 1 and buckets[cur_seg] and (
            cur_toks >= target_per_seg or remaining_items <= remaining_segs - 1
        ):
            cur_seg += 1
            cur_toks = 0
        buckets[cur_seg].append(item)
        cur_toks += item[2]

    segments: list[TemporalSegment] = []
    for s_idx, items in enumerate(buckets):
        if not items:
            continue
        seg_name = _SEGMENT_NAMES[s_idx] if s_idx < len(_SEGMENT_NAMES) else f"Part ({s_idx+1}/{eff_k})"
        seg_text = "\n".join(x[1] for x in items)
        dates = [x[3] for x in items if x[3] and x[3] != "unknown"]
        segments.append(
            TemporalSegment(
                seg_idx=s_idx,
                seg_name=seg_name,
                turn_ids=tuple(x[0] for x in items),
                date_start=min(dates) if dates else "unknown",
                date_end=max(dates) if dates else "unknown",
                text=seg_text,
                tokens=count_tokens(seg_text),
            )
        )
    return norm_turns, segments


def build_map_messages(
    *,
    question: str,
    now_date: str,
    segment: TemporalSegment,
) -> list[dict[str, str]]:
    """Build Query-Guided Extractive Map prompt for one temporal segment."""
    sys_prompt = (
        "You are a precision Query-Guided Extractive Mapper for a multi-session personal memory system.\n"
        "You are given ONE chronological segment of a user's conversation history and a summarization question.\n"
        "Your ONLY job is to extract concrete, query-relevant facts mentioned in THIS segment.\n"
        "STRICT RULES:\n"
        "1. Output AT MOST 8 to 10 ultra-concise bullet points relevant to the Question.\n"
        "2. Every bullet MUST start with exact provenance from the transcript: "
        "`- [YYYY-MM-DD | Turn #T] <compact concrete fact>`.\n"
        "3. Prioritize concrete details: specific names, numbers, prices, dates, tools, places, people, "
        "decisions, problems, advice received, and changes/transitions.\n"
        "4. ONLY extract facts explicitly present in THIS segment. NEVER invent, extrapolate, or assume "
        "anything outside the provided transcript.\n"
        "5. If THIS segment contains NO facts relevant to the Question, output ONLY the single word: NONE\n"
        "6. Match the language of the Question (English for English questions, Chinese for Chinese questions). "
        "No intro, no outro, no markdown headings."
    )

    user_prompt = (
        f"Current Date: {now_date[:10]}\n"
        f"Time Segment: {segment.seg_name} ({segment.date_start} to {segment.date_end})\n"
        f"Question: {question}\n\n"
        "=== Conversation Segment Transcript ===\n"
        f"{segment.text}\n\n"
        "Extract up to 8-10 ultra-concise query-relevant facts with `[YYYY-MM-DD | Turn #T]`, or output `NONE`:"
    )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_prompt},
    ]


@dataclass
class ReducedFact:
    seg_idx: int
    date: str
    turn_id: int
    fact: str
    norm_key: str
    source_turn_ids: tuple[int, ...] = ()

    def render_line(self) -> str:
        return f"- [{self.date} | Turn #{self.turn_id}] {self.fact}"


def parse_and_reduce_map_outputs(
    segment_outputs: Sequence[tuple[TemporalSegment, str]],
    norm_turns: Mapping[int, Mapping[str, Any]],
    *,
    max_per_segment: int = 10,
) -> list[ReducedFact]:
    """Deterministically parse, full-source-closure validate, bind physical dates, and deduplicate Map outputs.

    Strict P0 Closure Rules:
    - Every fact MUST cite at least one valid physical `turn_id` in `norm_turns` AND in the current segment.
    - Unreferenced lines (0 citations) are 100% REJECTED.
    - Mixed citations containing ANY unauthorized, revoked, post-cutoff, or cross-segment `turn_id`
      are 100% REJECTED (full-source closure).
    - Physical date is ALWAYS bound from `norm_turns[primary_tid]` (never `unknown`, never LLM-hallucinated).
    """
    collected: list[ReducedFact] = []
    seen_keys: set[str] = set()

    for seg, raw_text in segment_outputs:
        txt = (raw_text or "").strip()
        if not txt or _NONE_LINE_RE.match(txt):
            continue
        seg_tid_set = set(seg.turn_ids)
        seg_count = 0

        for raw_line in txt.splitlines():
            line = raw_line.strip()
            if not line or _NONE_LINE_RE.match(line):
                continue
            if line.startswith("#") or line.startswith("```"):
                continue

            line = _LEADING_BULLET_RE.sub("", line).strip()
            if not line or _NONE_LINE_RE.match(line):
                continue

            matches = list(_TURN_TAG_RE.finditer(line))
            # Strict Rule 1: Reject unreferenced lines completely
            if not matches:
                continue

            cited_tids: list[int] = []
            closure_ok = True
            for m in matches:
                tid_val = int(m.group("tid"))
                # Strict Rule 2: EVERY cited turn_id must be authorized AND inside the current segment
                if tid_val not in norm_turns or tid_val not in seg_tid_set:
                    closure_ok = False
                    break
                if tid_val not in cited_tids:
                    cited_tids.append(tid_val)

            if not closure_ok or not cited_tids:
                continue

            # Strip leading provenance tag cleanly
            fact_body = line
            if matches[0].start() <= 3:
                fact_body = line[matches[0].end() :].lstrip(" :|-—–")
            fact_body = _WS_RE.sub(" ", fact_body).strip()
            if len(fact_body) < 6 or _NONE_LINE_RE.match(fact_body):
                continue

            primary_tid = cited_tids[0]
            try:
                eff_date = _extract_physical_iso_date(norm_turns[primary_tid])
            except ValueError:
                continue

            norm_key = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", fact_body.lower())
            if not norm_key or norm_key in seen_keys:
                continue
            seen_keys.add(norm_key)

            collected.append(
                ReducedFact(
                    seg_idx=seg.seg_idx,
                    date=eff_date,
                    turn_id=primary_tid,
                    fact=fact_body,
                    norm_key=norm_key,
                    source_turn_ids=tuple(cited_tids),
                )
            )
            seg_count += 1
            if seg_count >= max_per_segment:
                break

    # Deterministic chronological sort: (physical_date, turn_id, seg_idx)
    collected.sort(key=lambda r: (r.date, r.turn_id, r.seg_idx))
    return collected


def render_reduced_header(
    facts: Sequence[ReducedFact],
    question: str,
    *,
    budget: int,
    count_tokens: Callable[[str], int],
) -> tuple[str, list[ReducedFact], int]:
    """Render chronologically merged Map-Reduce facts strictly within `budget` tokens (bilingual, NO `#1..#N`)."""
    title, _prefix = get_header_title_and_prefix(question)
    if not facts:
        return title, [], count_tokens(title)

    kept = list(facts)

    def _render(items: Sequence[ReducedFact]) -> str:
        return title + "\n" + "\n".join(x.render_line() for x in items)

    text = _render(kept)
    tok = count_tokens(text)
    if tok <= budget:
        return text, kept, tok

    q_toks = generic_tokenize(question)
    docs = [generic_tokenize(f.fact) for f in kept]
    scores = _bm25_scores(q_toks, docs)
    score_map = {f.norm_key: sc for f, sc in zip(kept, scores)}

    while tok > budget and len(kept) > 1:
        seg_counts: dict[int, int] = {}
        for f in kept:
            seg_counts[f.seg_idx] = seg_counts.get(f.seg_idx, 0) + 1
        droppable = [i for i, f in enumerate(kept) if seg_counts[f.seg_idx] > 1]
        if not droppable:
            droppable = list(range(len(kept)))
        drop_i = min(droppable, key=lambda i: (score_map.get(kept[i].norm_key, 0.0), -i))
        kept.pop(drop_i)
        text = _render(kept)
        tok = count_tokens(text)

    if tok > budget:
        words = text.split()
        while words and count_tokens(" ".join(words) + " ...") > budget:
            words.pop()
        text = (" ".join(words) + " ...").strip()
        tok = count_tokens(text)

    assert tok <= budget, f"Reduced header exceeded budget: {tok} > {budget}"
    return text, kept, tok


@dataclass
class MapReduceAssemblyResult:
    memory_text: str
    total_tokens: int
    header_tokens: int
    header_budget_allocated: int
    raw_tokens: int
    raw_budget: int
    total_budget: int
    header_lang: str = "en"
    kept_facts: list[ReducedFact] = field(default_factory=list)
    v2_locked_user_turns: tuple[int, ...] = ()
    v2_dropped_user_turns: tuple[int, ...] = ()
    selected_user_turns: tuple[int, ...] = ()
    selected_assistant_turns: tuple[int, ...] = ()
    added_user_turns: tuple[int, ...] = ()
    map_provenance_turns_included: tuple[int, ...] = ()
    raap_status: str = "unknown"
    role_texts: dict[tuple[int, str], str] = field(default_factory=dict)
    prune_results: dict[tuple[int, str], Any] = field(default_factory=dict)
    verified: bool = True
    verify_reason: str = "ok"


def assemble_mapreduce_context(
    *,
    question: str,
    reduced_facts: Sequence[ReducedFact],
    norm_turns: Mapping[int, Mapping[str, Any]],
    v2_user_tids: Sequence[int],
    v2_asst_tids: Sequence[int] = (),
    contract: str | None = None,
    total_budget: int = TOTAL_BUDGET_TOKENS,
    target_header_cap: int = 1100,
    min_header_floor: int = 380,
    fill_target_tokens: int = 4450,
    count_tokens: Callable[[str], int] | None = None,
    denied_turn_ids: Iterable[int] | None = None,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
) -> MapReduceAssemblyResult:
    """Assemble bilingual K=3 Map-Reduce header + lossless locked v2 quotes + Map provenance turns <= 4,500 tok."""
    cnt_fn = count_tokens or raap.default_count_tokens
    denied = {int(x) for x in (denied_turn_ids or ())}
    header_lang = "zh" if is_chinese_question(question) else "en"
    eff_contract = contract if contract is not None else get_answer_contract(question)

    locked_u_tids = sorted({int(t) for t in v2_user_tids if int(t) in norm_turns and norm_turns[int(t)]["user"].strip()})
    valid_v2_a_tids = sorted({int(t) for t in v2_asst_tids if int(t) in norm_turns and norm_turns[int(t)]["assistant"].strip()})

    tier0_roles = {(tid, "user"): norm_turns[tid]["user"] for tid in locked_u_tids}
    tier0_mem = raap.format_b_memory(
        tier0_roles, norm_turns, eff_contract, user_label=user_label, assistant_label=assistant_label
    )
    v2_user_core_tokens = cnt_fn(tier0_mem)

    avail_for_hdr = total_budget - v2_user_core_tokens - 60
    if avail_for_hdr >= target_header_cap:
        hdr_budget = target_header_cap
    elif avail_for_hdr >= min_header_floor:
        hdr_budget = avail_for_hdr
    else:
        hdr_budget = max(180, avail_for_hdr)

    hdr_block, kept_facts, hdr_tokens = render_reduced_header(
        reduced_facts, question, budget=hdr_budget, count_tokens=cnt_fn
    )
    hdr_clean = hdr_block.rstrip()
    hdr_tokens = cnt_fn(hdr_clean)

    sep_str = "\n\n"
    sep_overhead = max(2, cnt_fn(hdr_clean + sep_str + "X") - hdr_tokens - cnt_fn("X") + 4)

    if cnt_fn(hdr_clean + sep_str + tier0_mem) > total_budget:
        tight_budget = max(120, total_budget - v2_user_core_tokens - sep_overhead - 12)
        hdr_block, kept_facts, hdr_tokens = render_reduced_header(
            reduced_facts, question, budget=tight_budget, count_tokens=cnt_fn
        )
        hdr_clean = hdr_block.rstrip()
        hdr_tokens = cnt_fn(hdr_clean)
        sep_overhead = max(2, cnt_fn(hdr_clean + sep_str + "X") - hdr_tokens - cnt_fn("X") + 4)

    raw_budget = compute_dynamic_raw_budget(
        hdr_tokens,
        sep_tokens=sep_overhead,
        total_budget=total_budget,
        max_skeleton_budget=max(target_header_cap, hdr_tokens),
    )

    prov_turns: list[int] = []
    seen_prov: set[int] = set()
    for f in kept_facts:
        if f.turn_id is not None and f.turn_id in norm_turns and norm_turns[f.turn_id]["user"].strip():
            if f.turn_id not in seen_prov:
                seen_prov.add(f.turn_id)
                prov_turns.append(f.turn_id)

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
            raw_roles, norm_turns, eff_contract, user_label=user_label, assistant_label=assistant_label
        )
        unpruned_toks = cnt_fn(unpruned_mem)

        if unpruned_toks <= raw_budget:
            spliced = hdr_clean + sep_str + unpruned_mem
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
            contract=eff_contract,
            orig_memory_text=unpruned_mem,
            orig_memory_tokens=unpruned_toks,
            b_same_as_a=True,
            budget=raw_budget,
            count_tokens=cnt_fn,
            user_label=user_label,
            assistant_label=assistant_label,
        )
        if out.get("rescued") and out["memory_tokens"] <= raw_budget:
            spliced = hdr_clean + sep_str + out["memory_text"]
            spliced_tok = cnt_fn(spliced)
            if spliced_tok <= total_budget:
                out["spliced_tokens"] = spliced_tok
                return out
        return None

    # Tier 0: Locked v2 user turns
    accepted_u: list[int] = list(locked_u_tids)
    accepted_u_set = set(accepted_u)
    accepted_a: list[int] = []
    accepted_pack = _try_pack_split(accepted_u, accepted_a)

    # Tier 1: Map reverse-provenance user turns
    for tid in prov_turns:
        if tid in accepted_u_set:
            continue
        trial_u = accepted_u + [tid]
        res = _try_pack_split(trial_u, accepted_a)
        if res is not None:
            accepted_u = trial_u
            accepted_u_set.add(tid)
            accepted_pack = res

    # Tier 2: Preserve v2 assistant turns (with RAAP-v1 surgical pruning if tight)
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

    # Tier 3: Fill remaining budget up to ~fill_target_tokens with uncovered buckets + BM25 user turns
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
            tid for tid in sorted(user_bearing_tids, key=lambda t: (turn_bm25.get(t, 0.0), -t), reverse=True)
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
        final_mem = (hdr_clean + sep_str + eff_contract).strip()
        final_tok = cnt_fn(final_mem)
        assert final_tok <= total_budget
        return MapReduceAssemblyResult(
            memory_text=final_mem,
            total_tokens=final_tok,
            header_tokens=hdr_tokens,
            header_budget_allocated=hdr_budget,
            raw_tokens=cnt_fn(eff_contract),
            raw_budget=raw_budget,
            total_budget=total_budget,
            header_lang=header_lang,
            kept_facts=list(kept_facts),
            v2_locked_user_turns=tuple(locked_u_tids),
            v2_dropped_user_turns=tuple(locked_u_tids),
            raap_status="empty_fallback",
        )

    raw_block = accepted_pack["memory_text"]
    final_mem = hdr_clean + sep_str + raw_block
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

    assert final_tok <= total_budget, f"MapReduce total budget exceeded: {final_tok} > {total_budget}"
    assert hdr_clean in final_mem, "MapReduce header missing from final memory"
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

    return MapReduceAssemblyResult(
        memory_text=final_mem,
        total_tokens=final_tok,
        header_tokens=hdr_tokens,
        header_budget_allocated=hdr_budget,
        raw_tokens=raw_tok,
        raw_budget=raw_budget,
        total_budget=total_budget,
        header_lang=header_lang,
        kept_facts=list(kept_facts),
        v2_locked_user_turns=tuple(locked_u_tids),
        v2_dropped_user_turns=dropped_u,
        selected_user_turns=sel_u,
        selected_assistant_turns=sel_a,
        added_user_turns=added_u,
        map_provenance_turns_included=prov_inc,
        raap_status=str(accepted_pack.get("status", "unknown")),
        role_texts=role_texts,
        prune_results=prune_results,
        verified=True,
        verify_reason="ok",
    )
