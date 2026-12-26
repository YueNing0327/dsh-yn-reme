"""L3 Single Budget Arbiter & Single-Pass Packer.

Core guarantees:
1. Single global hard budget (`profile.total_budget`, default 4,500) checked via `l4_renderer.dry_run_tokens`.
2. Four-tier elastic borrow/return:
   - P0: Fixed headers & anti-fabrication contract.
   - P1: Primary DialogueUnits + anchored correction/update dependencies (protected by `total_budget - p2_floor`).
   - P2: Elastic supplement zone (default floor 600, can expand organically into unused P1 space up to 4,500).
         Includes Five4 verbatim, atomic date clues (zero orphan dates), Ch4 Broad, and Ch3 Events.
   - P3: Surplus refill zone (unused P2 space automatically returned to authorized `neighbor` / `recent`).
3. Single-pass long-assistant compression (RB-10.1/V11 style):
   - NEVER truncates user verbatim text; NEVER lowers RB-10.1 pressure threshold below 3,800 due to P2 reserve.
   - Only folds long assistant replies (> 120 tokens, > 3 sentences) when budget pressure is real,
     locking first/last sentences, temporal cues, and query-matched sentences (100% verbatim substring fidelity).
4. Three-layer deduplication:
   - (1) inline-date-stripped user text match, (2) same-path span and content coverage,
     (3) root_id dedup across P1/P2/P3.
5. Fixes Seat2 BackPack space-waste bug: skipping an oversized item NEVER aborts smaller subsequent items,
   and post-eviction slack triggers a priority-order retry pass.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
import logging
from math import isfinite
from pathlib import Path
import re
from typing import TYPE_CHECKING, Callable, Protocol, Sequence

from .contracts import (
    MAX_SUPPLEMENT_FLOOR,
    AdjudicationPlan,
    AuthorizedView,
    BudgetLedger,
    ChannelKind,
    EvidenceItem,
    PackingPlan,
)
from .l1_channels import bilingual_tokens
from .l4_renderer import ANTI_FABRICATION_CONTRACT, _format_item_block, count_tokens, dry_run_tokens, strip_inline_dates

if TYPE_CHECKING:
    from ..rb_v10_distill_bala.sentence_split import SentenceSpan

_LOG = logging.getLogger(__name__)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？.!?\n])\s*")
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_WS_RE = re.compile(r"\s+")
_G8_SENT_SPLIT_RE = re.compile(r"(?<=[。！？.!?\n])\s+|\n+")
_G8_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]{1,}|[\u4e00-\u9fff]{2,}")
_G8_NUM_DATE_AMT_RE = re.compile(
    r"(?:\$\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s*(?:%|percent|dollars?|usd|eur|gbp|km|miles?|lbs?|kg|"
    r"hours?|hrs?|mins?|minutes?|days?|weeks?|months?|years?|元|块|万|千|亿|小时|分钟|天|周|个月|年|公里|米|斤|公斤)\b|"
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*\d{4})?\b|"
    r"\b\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}[日号]?)?|\d{1,2}月\d{1,2}[日号]|\b\d{1,2}:\d{2}(?:\s*(?:am|pm))?\b|"
    r"\b\d+(?:,\d{3})*(?:\.\d+)?(?:st|nd|rd|th)?\b)",
    re.IGNORECASE,
)
_G8_PROPER_PHRASE_RE = re.compile(r"\b(?:[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+|[A-Z]{2,}[A-Z0-9]*)\b")
_G8_CAP_WORD_RE = re.compile(r"\b[A-Z][a-z]{2,}\b")
_G8_EN_STOPWORDS = frozenset({
    "the", "and", "for", "that", "with", "this", "from", "your", "have", "are", "was", "were",
    "will", "would", "could", "should", "can", "may", "might", "must", "shall", "not", "but",
    "you", "they", "them", "their", "our", "his", "her", "its", "she", "him", "who", "whom",
    "what", "which", "when", "where", "why", "how", "all", "any", "both", "each", "few", "more",
    "most", "other", "some", "such", "only", "own", "same", "than", "too", "very", "just", "also",
    "about", "above", "after", "again", "against", "between", "into", "through", "during", "before",
    "under", "over", "then", "once", "here", "there", "these", "those", "been", "being", "has",
    "had", "having", "does", "did", "doing", "make", "made", "get", "got", "use", "used", "using",
    "like", "well", "even", "back", "still", "way", "take", "want", "need", "help", "let", "know",
    "sure", "yes", "please", "thank", "thanks", "hello", "great", "good", "best", "feel", "free",
    "hope", "based", "however", "therefore", "furthermore", "additionally", "overall", "summary",
    "note", "remember", "important", "consider", "include", "including", "example", "examples",
})


def _g8_norm_ws(s: str) -> str:
    return _WS_RE.sub(" ", s).strip()


def _g8_split_sents(text: str) -> list[str]:
    if not text:
        return []
    return [p.strip() for p in _G8_SENT_SPLIT_RE.split(text) if p.strip()]


def _g8_extract_delta_text(full_text: str, pruned_text: str) -> str:
    if not full_text:
        return ""
    p_norm = _g8_norm_ws(pruned_text).lower()
    out: list[str] = []
    for s in _g8_split_sents(full_text):
        sn = _g8_norm_ws(s).lower()
        if not sn or sn in p_norm:
            continue
        sn_clean = re.sub(r"^[\-\*\•\d\.\)\s#]+", "", sn).strip()
        if sn_clean and len(sn_clean) >= 6 and sn_clean in p_norm:
            continue
        out.append(s)
    return "\n".join(out)


def _g8_extract_content_words(text: str) -> set[str]:
    out: set[str] = set()
    for m in _G8_WORD_RE.finditer(text.lower()):
        w = m.group(0).strip("'-")
        if w and (len(w) >= 3 or "\u4e00" <= w[0] <= "\u9fff") and w not in _G8_EN_STOPWORDS:
            out.add(w)
    return out


def _g8_extract_num_date_amt(text: str) -> set[str]:
    return {_g8_norm_ws(m.group(0)).lower() for m in _G8_NUM_DATE_AMT_RE.finditer(text) if m.group(0).strip()}


def _g8_extract_proper_nouns(text: str) -> set[str]:
    out: set[str] = set()
    for m in _G8_PROPER_PHRASE_RE.finditer(text):
        tok = _g8_norm_ws(m.group(0))
        if tok.lower() not in _G8_EN_STOPWORDS and len(tok) >= 2:
            out.add(tok.lower())
    for s in _g8_split_sents(text):
        words = s.split()
        if len(words) <= 1:
            continue
        mid = " ".join(words[1:])
        for m in _G8_CAP_WORD_RE.finditer(mid):
            w = m.group(0).lower()
            if w not in _G8_EN_STOPWORDS:
                out.add(w)
    return out


def _compute_unfold_new_info_proxy(
    item: EvidenceItem,
    pruned_text: str,
    p1_primary: Sequence[EvidenceItem],
    text_overrides: dict[str, str],
    query: str,
) -> int:
    """Compute NewInfo_proxy(full \\ pruned, packed_p1) for Phase 3b G8 unfold gating."""
    delta_txt = _g8_extract_delta_text(item.text, pruned_text)
    if not delta_txt:
        return 0
    base_txt = "\n".join(text_overrides.get(it.item_id, it.text) for it in p1_primary)
    q_words = _g8_extract_content_words(query or "")
    d_pn = _g8_extract_proper_nouns(delta_txt)
    d_nda = _g8_extract_num_date_amt(delta_txt)
    d_w = _g8_extract_content_words(delta_txt)
    b_pn = _g8_extract_proper_nouns(base_txt)
    b_nda = _g8_extract_num_date_amt(base_txt)
    b_w = _g8_extract_content_words(base_txt)
    return len(d_pn - b_pn) + len(d_nda - b_nda) + len((q_words & d_w) - b_w)
_TEMPORAL_CUE_RE = re.compile(
    r"(?:\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}[日号]?)?|\d{1,2}月\d{1,2}[日号]|\d{1,2}:\d{2}|"
    r"昨天|今天|明天|上周|本周|下周|改期|改为|改成|截止|到期|取消|"
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s*\d{4})?\b|"
    r"\bWeek\s+\d+\b|\b\d+\s+(?:days?|weeks?|months?)\b|"
    r"\b(?:yesterday|today|tomorrow|deadline|rescheduled|cancelled|updated|changed|milestone|testing\s+period|final\s+deployment)\b)",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def _load_rb10_pruner():
    """Load audit-clean zero-100K-leak OOD RB-10.1/10.2 Stacked-GBDT sentence pruner + bala_pack."""
    try:
        from ..rb_v10_distill_bala.bala_packer import bala_pack
        from ..rb_v10_distill_bala.features import extract_block_features, has_time_anchor
        from ..rb_v10_distill_bala.json_tree import PureJsonStackedGBDT
        from ..rb_v10_distill_bala.sentence_split import split_sentences

        wdir = Path(__file__).resolve().parent.parent / "rb_v10_distill_bala" / "weights"
        wpath = wdir / "student_pruner_stacked_gbdt_500k1m_ood.json"
        if not wpath.is_file():
            wpath = wdir / "student_pruner_stacked_gbdt.json"
        if wpath.is_file():
            return PureJsonStackedGBDT.load(wpath), extract_block_features, split_sentences, bala_pack, has_time_anchor
        _LOG.warning("RB-10.1 pruner weights not found at %s; falling back to lexical folding.", wpath)
    except Exception as exc:
        _LOG.warning("Failed to load RB-10.1 pruner (%s); falling back to lexical folding.", exc)
    return None


class Pruner(Protocol):
    """Score each source sentence once; L3 still controls the adjustments and Bala quota."""

    def __call__(
        self, query: str, spans: tuple[SentenceSpan, ...], *, same_turn_user: str
    ) -> Sequence[float]: ...


@dataclass(frozen=True, slots=True)
class CompressionObservation:
    """Coordinates and adjusted scores from the *accepted* original-text Bala proposal."""

    spans: tuple[SentenceSpan, ...]
    scores: tuple[float, ...]
    kept_indices: tuple[int, ...]
    anchor_indices: tuple[int, ...]


CompressionObserver = Callable[[EvidenceItem, CompressionObservation], None]


@dataclass(slots=True)
class _Prediction:
    spans: tuple[SentenceSpan, ...]
    features: list[list[float]]
    scores: list[float]
    reliable: bool


class _CompressionRequest:
    """Quota retries share prediction, never a previous quota's compressed text."""

    def __init__(self, pruner: Pruner | None, observer: CompressionObserver | None) -> None:
        self.pruner = pruner
        self.observer = observer
        self.predictions: dict[tuple[str, str], _Prediction] = {}
        self.proposals: dict[str, list[tuple[str, CompressionObservation]]] = defaultdict(list)

    def publish(self, primary: Sequence[EvidenceItem], overrides: dict[str, str]) -> None:
        if self.observer is None:
            return
        for item in primary:
            actual = overrides.get(item.item_id)
            for proposed, observation in self.proposals.get(item.item_id, ()):
                # Equal text at two quotas need not identify the same source indices.
                # Keep proposal objects alive until all evictions and unfolds have settled.
                if proposed is actual:
                    self.observer(item, observation)
                    break


def _compress_long_assistant(
    item: EvidenceItem,
    query: str,
    target_ratio: float = 0.62,
    *,
    max_asst_tokens: int | None = None,
    min_asst_trigger: int = 120,
    request: _CompressionRequest | None = None,
) -> str | None:
    """Fold ONLY long assistant replies using RB-10.1 38KB Stacked-GBDT (with clean lexical fallback).

    100% verbatim substring fidelity; user text is NEVER truncated.
    """
    if not item.allow_assistant_compress or not item.assistant_text:
        return None
    orig_asst_tok = count_tokens(item.assistant_text)
    if orig_asst_tok <= min_asst_trigger:
        return None

    from .temporal_broad import is_temporal_order_query

    temporal_q = is_temporal_order_query(query)
    asst_work = item.assistant_text
    if "```" in asst_work and (temporal_q or max_asst_tokens is not None):
        asst_work = _CODE_BLOCK_RE.sub(
            lambda m: "[code block omitted]" if count_tokens(m.group(0)) >= 55 else m.group(0),
            asst_work,
        )
        folded_tok = count_tokens(asst_work)
        target_chk = max(45, int(orig_asst_tok * target_ratio))
        if max_asst_tokens is not None:
            target_chk = min(target_chk, max(40, int(max_asst_tokens)))
        if folded_tok <= target_chk and folded_tok < orig_asst_tok - 10:
            return f"用户：{item.user_text}\n助手：{asst_work}" if item.user_text else f"助手：{asst_work}"

    custom = request.pruner if request is not None else None
    if custom is None:
        rb10 = _load_rb10_pruner()
    else:
        from ..rb_v10_distill_bala import bala_pack, extract_block_features, has_time_anchor, split_sentences

        rb10 = (None, extract_block_features, split_sentences, bala_pack, has_time_anchor)
    if rb10 is not None:
        pruner, extract_feats, split_fn, bala_pack_fn, has_time_anchor_fn = rb10
        previous = request.predictions.get((item.item_id, asst_work)) if request is not None else None
        spans = previous.spans if previous else split_fn(asst_work)
        if len(spans) <= 2:
            if asst_work != item.assistant_text:
                return f"用户：{item.user_text}\n助手：{asst_work}" if item.user_text else f"助手：{asst_work}"
            return None
        if previous:
            feats, base_scores, reliable = previous.features, previous.scores, previous.reliable
        else:
            if request is not None:
                spans = tuple(spans)
            feats = extract_feats(query, spans, same_turn_user=item.user_text or "")
            reliable = True
            try:
                if custom is None:
                    raw_scores, _ = pruner.predict_block(feats)
                else:
                    raw_scores = custom(query, spans, same_turn_user=item.user_text or "")
                base_scores = [float(x) for x in raw_scores]
                if request is not None and (len(base_scores) != len(spans) or not all(map(isfinite, base_scores))):
                    raise ValueError("Expected one finite score per sentence")
            except Exception:
                # Preserve native folding on model failure, but never offer fallback scores for refill.
                reliable = False
                base_scores = [0.5] * len(spans)
            if request is not None:
                request.predictions[item.item_id, asst_work] = _Prediction(spans, feats, base_scores, reliable)

        target_tok = max(45, int(orig_asst_tok * target_ratio))
        if max_asst_tokens is not None:
            eff_max = max(max_asst_tokens, 260) if temporal_q else max_asst_tokens
            target_tok = min(target_tok, max(40, int(eff_max)))

        # Track A1 universal fact-preservation scoring + Bala submodular packing
        adj_scores: list[float] = []
        hard_anchors: list[int] = []
        time_anchors: list[int] = []
        q_match_anchors: list[int] = []
        for i, sp in enumerate(spans):
            f = feats[i]
            s = sp.text
            q_cov, q_num_ov = f[2], f[4]
            is_turn, is_boiler, is_list = f[16], f[17], f[18]
            has_time = (f[20] > 0.0) or bool(_TEMPORAL_CUE_RE.search(s)) or has_time_anchor_fn(s)
            has_num_unit, pn_dens = f[21] > 0.0, f[22]
            sc = max(0.0, base_scores[i])
            if has_time:
                sc += 0.60 if temporal_q else 0.42
                time_anchors.append(i)
            if q_num_ov > 0.0:
                sc += 0.45 * q_num_ov
                q_match_anchors.append(i)
            if q_cov > 0.0:
                sc += 0.30 * q_cov
                if q_cov >= 0.35:
                    q_match_anchors.append(i)
            if has_num_unit:
                sc += 0.18
            if pn_dens > 0.0:
                sc += 0.16 * min(1.0, pn_dens * 4.0)
            if is_list > 0.0:
                sc += 0.18
            if is_turn > 0.0:
                sc += 0.12
            if is_boiler > 0.0:
                sc = max(0.01, sc - 0.35)
            adj_scores.append(sc)

        q_match_anchors = sorted(set(q_match_anchors), key=lambda idx: (-adj_scores[idx], idx))
        time_anchors = sorted(set(time_anchors), key=lambda idx: (-adj_scores[idx], idx))
        if temporal_q:
            hard_anchors.extend(time_anchors)
            hard_anchors.extend(q_match_anchors)
        else:
            hard_anchors.extend(q_match_anchors[:3])
            hard_anchors.extend(time_anchors[:6])
        if feats[0][17] <= 0.0:
            hard_anchors.append(0)

        pack_res = bala_pack_fn(
            asst_work,
            adj_scores,
            target_tok,
            spans=spans,
            hard_anchor_indices=hard_anchors,
            lock_boundaries=False,
            lock_time_anchors=False,
            bridge_single_gaps=True,
            novelty_weight=0.25,
            cost_exponent=0.65,
            token_counter=count_tokens,
        )
        folded_asst = pack_res.text
        if not folded_asst or count_tokens(folded_asst) >= orig_asst_tok - 10:
            return None
        folded = f"用户：{item.user_text}\n助手：{folded_asst}" if item.user_text else f"助手：{folded_asst}"
        if (
            request is not None
            and request.observer is not None
            and reliable
            and asst_work == item.assistant_text
            and "```" not in asst_work
            and "[...]" not in asst_work
            and pack_res.fidelity_ok
            and pack_res.new_tokens <= target_tok
            and set(pack_res.anchor_indices) <= set(pack_res.kept_indices)
        ):
            observation = CompressionObservation(
                spans, tuple(adj_scores), pack_res.kept_indices, pack_res.anchor_indices
            )
            request.proposals[item.item_id].append((folded, observation))
        return folded

    sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(asst_work) if s.strip()]
    if len(sents) <= 2:
        return None
    model_scores = None

    q_toks = set(bilingual_tokens(query))
    scored: list[tuple[int, float, int, bool, bool]] = []
    for idx, s in enumerate(sents):
        is_first = idx == 0
        is_last = idx == len(sents) - 1
        has_time = bool(_TEMPORAL_CUE_RE.search(s))
        lock_time = has_time and (temporal_q or max_asst_tokens is None)
        locked = is_first or (is_last and max_asst_tokens is None) or lock_time
        time_bonus = 0.65 if (has_time and temporal_q) else (0.35 if has_time else 0.0)
        if model_scores is not None and idx < len(model_scores):
            util = model_scores[idx] + time_bonus
        else:
            s_toks = set(bilingual_tokens(s))
            overlap = len(q_toks & s_toks) / max(1, len(q_toks)) if q_toks else 0.0
            util = overlap + time_bonus
        scored.append((idx, util, count_tokens(s), locked, has_time))

    target_tok = max(45, int(orig_asst_tok * target_ratio))
    if max_asst_tokens is not None:
        eff_max = max(max_asst_tokens, 260) if temporal_q else max_asst_tokens
        target_tok = min(target_tok, max(40, int(eff_max)))

    date_cap = 320 if temporal_q else target_tok
    chosen_indices: set[int] = set()
    used_tok = 0
    locked_items = [x for x in scored if x[3]]
    locked_items.sort(key=lambda x: (0 if x[4] else 1, x[0]))
    for idx, _, t, _, _ in locked_items:
        if used_tok + t <= date_cap or not chosen_indices:
            chosen_indices.add(idx)
            used_tok += t

    unlocked = [x for x in scored if x[0] not in chosen_indices]
    unlocked.sort(key=lambda x: (-x[1], x[0]))
    for idx, _, t, _, _ in unlocked:
        if used_tok + t <= target_tok:
            chosen_indices.add(idx)
            used_tok += t

    kept_sents = [sents[i] for i in sorted(chosen_indices)]
    folded_asst = " ".join(kept_sents)
    if count_tokens(folded_asst) >= orig_asst_tok - 10:
        return None

    if item.user_text:
        return f"用户：{item.user_text}\n助手：{folded_asst}"
    return f"助手：{folded_asst}"


def _covers_fragment(packed: EvidenceItem, cand: EvidenceItem) -> bool:
    outer, inner = packed.span, cand.span
    if outer.path != inner.path or inner.start_line < outer.start_line:
        return False
    last = max(inner.start_line, inner.end_line)
    if last > max(outer.start_line, outer.end_line):
        return False
    if (
        outer.char_start is not None and outer.char_end is not None
        and inner.char_start is not None and inner.char_end is not None
    ):
        return outer.char_start <= inner.char_start <= inner.char_end <= outer.char_end and cand.text in packed.text

    # Markdown can split one physical line into several chunks without column offsets.
    # In that case compare whole lines, not arbitrary substrings ("ALPHA" vs "not ALPHA").
    if cand.text == packed.text:
        return True
    start = inner.start_line - outer.start_line
    stop = last - outer.start_line + 1
    return "\n" in packed.text and packed.text.split("\n")[start:stop] == cand.text.split("\n")


def _is_duplicate_of_packed(
    cand: EvidenceItem,
    packed_roots: set[str],
    packed_coords: list[EvidenceItem],
    packed_user_texts: set[str],
) -> bool:
    """Three-layer deduplication: root_id -> covered fragment -> stripped user verbatim."""
    if cand.span.root_id in packed_roots:
        return True
    if cand.span.path and cand.span.start_line > 0:
        for packed in packed_coords:
            if _covers_fragment(packed, cand):
                return True
    if cand.user_text:
        u_clean = strip_inline_dates(cand.user_text).strip()
        if u_clean:
            if len(u_clean) < 12:
                if u_clean in packed_user_texts:
                    return True
            elif any(u_clean in existing for existing in packed_user_texts):
                return True
    return False


def _register_packed(
    item: EvidenceItem,
    packed_roots: set[str],
    packed_coords: list[EvidenceItem],
    packed_user_texts: set[str],
) -> None:
    packed_roots.add(item.span.root_id)
    if item.span.path and item.span.start_line > 0:
        packed_coords.append(item)
    if item.user_text:
        u_clean = strip_inline_dates(item.user_text).strip()
        if u_clean:
            packed_user_texts.add(u_clean)


def arbitrate_and_pack(
    view: AuthorizedView,
    adj: AdjudicationPlan,
    *,
    pruner: Pruner | None = None,
    observer: CompressionObserver | None = None,
) -> PackingPlan:
    """Pack once. An optional observer sees only final, source-reversible P1 folds."""
    request = _CompressionRequest(pruner, observer) if pruner is not None or observer is not None else None
    profile = view.profile
    total_budget = int(profile.total_budget)
    include_contract = bool(profile.include_contract)

    # Determine P2 elastic floor: 0 when scoped filter active or no P2 candidates at all
    has_p2_work = len(adj.supplement_candidates) > 0
    if view.scoped_filter_active or not has_p2_work:
        p2_floor = 0
    else:
        p2_floor = max(0, min(int(profile.supplement_floor), MAX_SUPPLEMENT_FLOOR, total_budget // 3))

    p1_cap = total_budget - p2_floor

    p1_primary: list[EvidenceItem] = []
    p1_anchored: list[EvidenceItem] = []
    p2_verbatim: list[EvidenceItem] = []
    p2_date_clues: list[tuple[str, tuple[str, ...]]] = []
    p2_events: list[EvidenceItem] = []
    p2_broad: list[EvidenceItem] = []
    p3_neighbors: list[EvidenceItem] = []
    p3_recent: list[EvidenceItem] = []
    text_overrides: dict[str, str] = {}
    dropped: dict[str, str] = {}

    packed_roots: set[str] = set()
    packed_coords: list[EvidenceItem] = []
    packed_user_texts: set[str] = set()

    dry_runs = 0
    dedup_skipped = 0
    compressed_items = 0
    saved_by_compression = 0
    eviction_refill_recovered = 0

    # Refill can retry the very same rejected draft. Cache only plain primary drafts
    # within this request; adj retains every primary, so object identities stay valid.
    primary_costs: dict[tuple[int, ...], int] = {}

    def measure() -> int:
        nonlocal dry_runs
        key = None
        if not any(
            (text_overrides, p1_anchored, p2_verbatim, p2_date_clues, p2_events, p2_broad, p3_neighbors, p3_recent)
        ):
            key = tuple(map(id, p1_primary))
            if key in primary_costs:
                return primary_costs[key]
        dry_runs += 1
        tokens = dry_run_tokens(
            p1_primary=p1_primary,
            p1_anchored=p1_anchored,
            p2_verbatim=p2_verbatim,
            p2_date_clues=p2_date_clues,
            p2_events=p2_events,
            p2_broad=p2_broad,
            p3_neighbors=p3_neighbors,
            p3_recent=p3_recent,
            text_overrides=text_overrides,
            include_contract=include_contract,
        )

        if key is not None:
            primary_costs[key] = tokens
        return tokens

    p0_tokens = count_tokens(ANTI_FABRICATION_CONTRACT) if include_contract else 0

    # Phase 1: batch the easy prefix to avoid retokenizing a growing draft for every primary.
    # Block costs only predict the batch boundary: section titles, separators and BPE joins
    # are accounted for by the exact renderer before admitting the prefix.
    estimated = p0_tokens
    for item in adj.primary_items:
        if _is_duplicate_of_packed(item, packed_roots, packed_coords, packed_user_texts):
            break
        estimated += count_tokens(_format_item_block(item, text_overrides) + "\n\n")
        if estimated > p1_cap:
            break
        p1_primary.append(item)
        _register_packed(item, packed_roots, packed_coords, packed_user_texts)

    if p1_primary and measure() > p1_cap:
        # Replay from the first unconfirmed rank through normal compression/skip logic.
        # Only the speculative prefix exists here: no dependencies or clues to unwind.
        p1_primary.pop()
        while p1_primary and measure() > p1_cap:
            p1_primary.pop()
        packed_roots.clear()
        packed_coords.clear()
        packed_user_texts.clear()
        for item in p1_primary:
            _register_packed(item, packed_roots, packed_coords, packed_user_texts)

    skipped_primary_for_space: list[EvidenceItem] = []
    stage1b_compressed: set[str] = set()
    for item in adj.primary_items[len(p1_primary) :]:
        if _is_duplicate_of_packed(item, packed_roots, packed_coords, packed_user_texts):
            dedup_skipped += 1
            dropped[item.item_id] = "dedup_primary_duplicate"
            continue
        p1_primary.append(item)
        if measure() <= p1_cap:
            _register_packed(item, packed_roots, packed_coords, packed_user_texts)
            continue

        # Stage 1A: Single-item 62% long-assistant folding (keeps 100% verbatim user text)
        if profile.enable_compression_proposals and item.allow_assistant_compress:
            folded = _compress_long_assistant(item, view.query, target_ratio=0.62, request=request)
            if folded is not None:
                orig_t = count_tokens(item.text)
                new_t = count_tokens(folded)
                text_overrides[item.item_id] = folded
                if measure() <= p1_cap:
                    compressed_items += 1
                    saved_by_compression += max(0, orig_t - new_t)
                    _register_packed(item, packed_roots, packed_coords, packed_user_texts)
                    continue
                text_overrides.pop(item.item_id, None)

        # Stage 1B (Track A1 Two-Pass Tail-First Progressive Reallocation):
        # Pass 0 compresses lowest-rank primaries first and stops as soon as measure() <= p1_cap;
        # Pass 1 falls back to tight baseline quotas so no primary is evicted unnecessarily.
        if profile.enable_compression_proposals:
            fit_after_1b = False
            for pass_idx in (0, 1):
                for rank_idx in range(len(p1_primary) - 1, -1, -1):
                    prev = p1_primary[rank_idx]
                    tag = f"{prev.item_id}:p{pass_idx}"
                    if not prev.allow_assistant_compress or tag in stage1b_compressed:
                        continue
                    if pass_idx == 0:
                        if rank_idx >= 8:
                            ratio, max_asst, min_trig = 0.18, 90, 70
                        elif rank_idx >= 4:
                            ratio, max_asst, min_trig = 0.30, 160, 80
                        elif rank_idx >= 2:
                            ratio, max_asst, min_trig = 0.45, 260, 100
                        else:
                            ratio, max_asst, min_trig = 0.60, 380, 120
                    else:
                        ratio = 0.35 if rank_idx < 4 else (0.20 if rank_idx < 8 else 0.12)
                        max_asst = 220 if rank_idx < 4 else (110 if rank_idx < 8 else 65)
                        min_trig = 70
                    folded_prev = _compress_long_assistant(
                        prev,
                        view.query,
                        target_ratio=ratio,
                        max_asst_tokens=max_asst,
                        min_asst_trigger=min_trig,
                        request=request,
                    )
                    stage1b_compressed.add(tag)
                    if folded_prev is not None:
                        prev_cur = text_overrides.get(prev.item_id, prev.text)
                        orig_t = count_tokens(prev_cur)
                        new_t = count_tokens(folded_prev)
                        if new_t < orig_t - 8:
                            text_overrides[prev.item_id] = folded_prev
                            compressed_items += 1
                            saved_by_compression += max(0, orig_t - new_t)
                            actual = measure()
                            if actual <= p1_cap:
                                fit_after_1b = True
                                break
                if fit_after_1b:
                    break
            if fit_after_1b:
                _register_packed(item, packed_roots, packed_coords, packed_user_texts)
                continue

        # Still doesn't fit in p1_cap -> skip this oversized item and continue trying smaller primaries
        p1_primary.pop()
        text_overrides.pop(item.item_id, None)
        skipped_primary_for_space.append(item)
        dropped[item.item_id] = "p1_exceeded_cap"

    # Cut 2 (D5-L1b): Phase 1 Giant-Turn Anti-Collapse Hard Guard (0% gold FER)
    # If any compressed item still > 2,000 tok AND collapsed p1_primary below 12 seats while
    # subsequent primaries were skipped for space, evict the giant(s) and pack the skipped primaries.
    if len(p1_primary) < 12 and skipped_primary_for_space:
        giants = [
            it for it in p1_primary
            if count_tokens(text_overrides.get(it.item_id, it.text)) > 2000
        ]
        if giants:
            giant_ids = {g.item_id for g in giants}
            p1_primary = [it for it in p1_primary if it.item_id not in giant_ids]
            for g in giants:
                text_overrides.pop(g.item_id, None)
                dropped[g.item_id] = "p1_giant_anticollapse"
            packed_roots.clear()
            packed_coords.clear()
            packed_user_texts.clear()
            for it in p1_primary:
                _register_packed(it, packed_roots, packed_coords, packed_user_texts)
            retry_skipped = list(skipped_primary_for_space)
            skipped_primary_for_space = []
            for item in retry_skipped:
                if _is_duplicate_of_packed(item, packed_roots, packed_coords, packed_user_texts):
                    dedup_skipped += 1
                    dropped[item.item_id] = "dedup_primary_duplicate"
                    continue
                p1_primary.append(item)
                if measure() <= p1_cap:
                    _register_packed(item, packed_roots, packed_coords, packed_user_texts)
                    dropped.pop(item.item_id, None)
                    continue
                if profile.enable_compression_proposals and item.allow_assistant_compress:
                    folded = _compress_long_assistant(item, view.query, target_ratio=0.62, request=request)
                    if folded is not None:
                        orig_t = count_tokens(item.text)
                        new_t = count_tokens(folded)
                        text_overrides[item.item_id] = folded
                        if measure() <= p1_cap:
                            compressed_items += 1
                            saved_by_compression += max(0, orig_t - new_t)
                            _register_packed(item, packed_roots, packed_coords, packed_user_texts)
                            dropped.pop(item.item_id, None)
                            continue
                        text_overrides.pop(item.item_id, None)
                if profile.enable_compression_proposals:
                    fit_after_1b = False
                    for pass_idx in (0, 1):
                        for rank_idx in range(len(p1_primary) - 1, -1, -1):
                            prev = p1_primary[rank_idx]
                            tag = f"{prev.item_id}:p{pass_idx}"
                            if not prev.allow_assistant_compress or tag in stage1b_compressed:
                                continue
                            if pass_idx == 0:
                                if rank_idx >= 8:
                                    ratio, max_asst, min_trig = 0.18, 90, 70
                                elif rank_idx >= 4:
                                    ratio, max_asst, min_trig = 0.30, 160, 80
                                elif rank_idx >= 2:
                                    ratio, max_asst, min_trig = 0.45, 260, 100
                                else:
                                    ratio, max_asst, min_trig = 0.60, 380, 120
                            else:
                                ratio = 0.35 if rank_idx < 4 else (0.20 if rank_idx < 8 else 0.12)
                                max_asst = 220 if rank_idx < 4 else (110 if rank_idx < 8 else 65)
                                min_trig = 70
                            folded_prev = _compress_long_assistant(
                                prev,
                                view.query,
                                target_ratio=ratio,
                                max_asst_tokens=max_asst,
                                min_asst_trigger=min_trig,
                                request=request,
                            )
                            stage1b_compressed.add(tag)
                            if folded_prev is not None:
                                prev_cur = text_overrides.get(prev.item_id, prev.text)
                                orig_t = count_tokens(prev_cur)
                                new_t = count_tokens(folded_prev)
                                if new_t < orig_t - 8:
                                    text_overrides[prev.item_id] = folded_prev
                                    compressed_items += 1
                                    saved_by_compression += max(0, orig_t - new_t)
                                    actual = measure()
                                    if actual <= p1_cap:
                                        fit_after_1b = True
                                        break
                        if fit_after_1b:
                            break
                    if fit_after_1b:
                        _register_packed(item, packed_roots, packed_coords, packed_user_texts)
                        dropped.pop(item.item_id, None)
                        continue
                p1_primary.pop()
                text_overrides.pop(item.item_id, None)
                skipped_primary_for_space.append(item)
                dropped[item.item_id] = "p1_exceeded_cap"

    # Pack anchored dependencies bound to delivered primaries (dedup against already-packed primaries)
    for dep in adj.anchored_dependencies:
        if _is_duplicate_of_packed(dep, packed_roots, packed_coords, packed_user_texts):
            # Even if verbatim text is already covered in P1 primary, bind date clue strictly to root_id
            if dep.date_clue_text:
                p2_date_clues.append((dep.date_clue_text, (dep.span.root_id,)))
                if measure() > total_budget:
                    p2_date_clues.pop()
            dedup_skipped += 1
            dropped[dep.item_id] = "dedup_covered_by_primary"
            continue
        p1_anchored.append(dep)
        added_clue = False
        if dep.date_clue_text:
            p2_date_clues.append((dep.date_clue_text, (dep.item_id,)))
            added_clue = True
        if measure() <= total_budget:
            _register_packed(dep, packed_roots, packed_coords, packed_user_texts)
        else:
            if added_clue:
                p2_date_clues.pop()
                # Retry verbatim without date clue before giving up
                if measure() <= total_budget:
                    _register_packed(dep, packed_roots, packed_coords, packed_user_texts)
                    continue
            p1_anchored.pop()
            dropped[dep.item_id] = "anchored_exceeded_budget"

    tokens_after_p1 = measure()

    # --- Phase 2: Pack P2 Elastic Supplement Zone up to full total_budget (4,500) ---
    # Priority inside P2: temporal MemAnchor timeline (if active) -> Broad (cross-period) -> Verbatim -> ordinary Events
    broad_cands = [it for it in adj.supplement_candidates if it.channel == ChannelKind.BROAD]
    verb_cands = [it for it in adj.supplement_candidates if it.channel == ChannelKind.VERBATIM]
    temp_event_cands = [it for it in adj.supplement_candidates if it.channel == ChannelKind.EVENT and it.metadata.get("temporal_mode")]
    ord_event_cands = [it for it in adj.supplement_candidates if it.channel == ChannelKind.EVENT and not it.metadata.get("temporal_mode")]

    # Cut 1A (True L1 Dedup): skip temporal events whose root_id is already packed in P1,
    # preserving any leading date_window_note for the first non-skipped temporal event.
    pending_date_window_note = ""
    for eit in temp_event_cands:
        if eit.span.root_id in packed_roots:
            txt = eit.text or ""
            if not pending_date_window_note and "\n" in txt and not txt.startswith("["):
                pending_date_window_note = txt[: txt.index("\n") + 1]
            dedup_skipped += 1
            dropped[eit.item_id] = "dedup_covered_by_p1"
            continue
        eit_use = eit
        if pending_date_window_note and not (eit.text or "").startswith(pending_date_window_note):
            eit_use = replace(eit, text=pending_date_window_note + (eit.text or ""))
        p2_events.append(eit_use)
        if measure() > total_budget:
            p2_events.pop()
            dropped[eit.item_id] = "p2_event_exceeded_budget"
        else:
            pending_date_window_note = ""

    broad_seg_counts: dict[str, int] = defaultdict(int)
    broad_packed_roots: set[str] = set()
    for bit in broad_cands:
        if bit.span.root_id in packed_roots or bit.span.root_id in broad_packed_roots:
            dedup_skipped += 1
            dropped[bit.item_id] = "dedup_broad_covered_by_p1"
            continue
        seg = str(bit.metadata.get("segment") or "")
        if seg and broad_seg_counts[seg] >= 3:
            dropped[bit.item_id] = "p2_broad_bucket_cap"
            continue
        p2_broad.append(bit)
        if measure() <= total_budget:
            if seg:
                broad_seg_counts[seg] += 1
            broad_packed_roots.add(bit.span.root_id)
        else:
            p2_broad.pop()
            dropped[bit.item_id] = "p2_broad_exceeded_budget"

    for vit in verb_cands:
        if _is_duplicate_of_packed(vit, packed_roots, packed_coords, packed_user_texts):
            dedup_skipped += 1
            dropped[vit.item_id] = "dedup_covered"
            continue
        p2_verbatim.append(vit)
        added_clue = False
        if vit.date_clue_text:
            p2_date_clues.append((vit.date_clue_text, (vit.item_id,)))
            added_clue = True
        if measure() <= total_budget:
            _register_packed(vit, packed_roots, packed_coords, packed_user_texts)
        else:
            # Atomic date-clue fallback: never emit orphan date clue; try salvaging verbatim alone
            if added_clue:
                p2_date_clues.pop()
                if measure() <= total_budget:
                    _register_packed(vit, packed_roots, packed_coords, packed_user_texts)
                    continue
            p2_verbatim.pop()
            dropped[vit.item_id] = "p2_verbatim_exceeded_budget"

    for eit in ord_event_cands:
        if eit.span.root_id in packed_roots:
            dedup_skipped += 1
            dropped[eit.item_id] = "dedup_covered"
            continue
        p2_events.append(eit)
        if measure() <= total_budget:
            packed_roots.add(eit.span.root_id)
        else:
            p2_events.pop()
            dropped[eit.item_id] = "p2_event_exceeded_budget"

    tokens_after_p2 = measure()
    p2_tokens_used = max(0, tokens_after_p2 - tokens_after_p1)
    p2_floor_returned = max(0, p2_floor - p2_tokens_used)

    # --- Phase 3: Surplus Refill (return unused P2 slack + post-eviction small-item recovery) ---
    reclaimed_items = 0

    # 3a. Post-eviction small-item recovery for primary items that only missed p1_cap but fit now in total_budget
    if profile.allow_eviction_refill and skipped_primary_for_space:
        for item in skipped_primary_for_space:
            if _is_duplicate_of_packed(item, packed_roots, packed_coords, packed_user_texts):
                continue
            p1_primary.append(item)
            if measure() <= total_budget:
                _register_packed(item, packed_roots, packed_coords, packed_user_texts)
                dropped.pop(item.item_id, None)
                eviction_refill_recovered += 1
                continue
            if profile.enable_compression_proposals and item.allow_assistant_compress:
                folded = _compress_long_assistant(
                    item, view.query, target_ratio=0.25, max_asst_tokens=100, min_asst_trigger=60, request=request
                )
                if folded is not None:
                    orig_t = count_tokens(item.text)
                    new_t = count_tokens(folded)
                    text_overrides[item.item_id] = folded
                    if measure() <= total_budget:
                        compressed_items += 1
                        saved_by_compression += max(0, orig_t - new_t)
                        _register_packed(item, packed_roots, packed_coords, packed_user_texts)
                        dropped.pop(item.item_id, None)
                        eviction_refill_recovered += 1
                        continue
                    text_overrides.pop(item.item_id, None)
            p1_primary.pop()

    # 3b. Admit up to 2 highest-priority neighbors first (preserves cross-turn recall),
    # then use remaining slack to un-fold compressed P1 primaries in rank order (Rank 0 -> 1 -> ...),
    # then admit any remaining neighbors & recents.
    primary_roots = {item.span.root_id for item in p1_primary}
    neighbors = [
        it for it in adj.refill_candidates
        if it.channel == ChannelKind.NEIGHBOR and (not it.anchor_ids or primary_roots.intersection(it.anchor_ids))
    ]
    recents = [it for it in adj.refill_candidates if it.channel == ChannelKind.RECENT]

    admitted_pre_neighbors = 0
    remaining_neighbors: list[EvidenceItem] = []
    for nit in neighbors:
        if admitted_pre_neighbors < 2:
            if _is_duplicate_of_packed(nit, packed_roots, packed_coords, packed_user_texts):
                dedup_skipped += 1
                dropped[nit.item_id] = "dedup_covered"
                continue
            p3_neighbors.append(nit)
            if measure() <= total_budget:
                _register_packed(nit, packed_roots, packed_coords, packed_user_texts)
                reclaimed_items += 1
                admitted_pre_neighbors += 1
                continue
            p3_neighbors.pop()
        remaining_neighbors.append(nit)

    # Cut 3 (L2 Phase 3b G8 Unfold Risk Control): only allow unfolding rank <= 1 compressed items
    # whose excluded delta carries positive NewInfo_proxy against packed P1.
    if text_overrides:
        cur_tok = measure()
        if cur_tok < total_budget - 30:
            for rank_idx, item in enumerate(p1_primary):
                if rank_idx > 1:
                    break
                if item.item_id not in text_overrides:
                    continue
                if _compute_unfold_new_info_proxy(
                    item, text_overrides[item.item_id], p1_primary, text_overrides, view.query
                ) <= 0:
                    continue
                saved_override = text_overrides.pop(item.item_id)
                new_tok = measure()
                if new_tok <= total_budget:
                    cur_tok = new_tok
                    if cur_tok >= total_budget - 30:
                        break
                else:
                    text_overrides[item.item_id] = saved_override

    for nit in remaining_neighbors:
        if _is_duplicate_of_packed(nit, packed_roots, packed_coords, packed_user_texts):
            dedup_skipped += 1
            dropped[nit.item_id] = "dedup_covered"
            continue
        p3_neighbors.append(nit)
        if measure() <= total_budget:
            _register_packed(nit, packed_roots, packed_coords, packed_user_texts)
            reclaimed_items += 1
        else:
            p3_neighbors.pop()
            dropped[nit.item_id] = "p3_neighbor_exceeded_budget"

    for rit in recents:
        if _is_duplicate_of_packed(rit, packed_roots, packed_coords, packed_user_texts):
            dedup_skipped += 1
            dropped[rit.item_id] = "dedup_covered"
            continue
        p3_recent.append(rit)
        if measure() <= total_budget:
            _register_packed(rit, packed_roots, packed_coords, packed_user_texts)
            reclaimed_items += 1
        else:
            p3_recent.pop()
            dropped[rit.item_id] = "p3_recent_exceeded_budget"

    final_tokens = measure()
    p3_refill_tokens = max(0, final_tokens - tokens_after_p2)

    ledger = BudgetLedger(
        total_budget=total_budget,
        p0_tokens=p0_tokens,
        p1_tokens=tokens_after_p1,
        p2_floor_requested=p2_floor,
        p2_tokens_used=p2_tokens_used,
        p2_floor_returned=p2_floor_returned,
        p3_refill_tokens=p3_refill_tokens,
        final_tokens=final_tokens,
        dry_run_calls=dry_runs,
        reclaimed_items=reclaimed_items,
        eviction_refill_recovered=eviction_refill_recovered,
        compressed_items=compressed_items,
        saved_by_compression=saved_by_compression,
        dedup_skipped=dedup_skipped,
    )

    if request is not None:
        request.publish(p1_primary, text_overrides)
    return PackingPlan(
        p1_primary=tuple(p1_primary),
        p1_anchored=tuple(p1_anchored),
        p2_verbatim=tuple(p2_verbatim),
        p2_date_clues=tuple(p2_date_clues),
        p2_events=tuple(p2_events),
        p2_broad=tuple(p2_broad),
        p3_neighbors=tuple(p3_neighbors),
        p3_recent=tuple(p3_recent),
        text_overrides=text_overrides,
        dropped_reasons=dropped,
        ledger=ledger,
    )
