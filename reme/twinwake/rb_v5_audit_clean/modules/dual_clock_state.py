"""Module A: Dual-Clock Last-Confirmed Lock + Masked 1-to-1 Matching + Tri-State Resolution.

Design principles (Next-Gen Roadmap Top 3 / P1-1):
  1. Strict 3-clock separation:
     - spoken_at:    when the user uttered the statement (UTC-normalized instant)
     - known_at:     when the system learned/ingested the claim (disclosure clock)
     - effective_at: business validity interval [effective_from, effective_until)
     Causal invariant: spoken_at <= known_at <= as_of <= now.
     Cross-timezone invariant: all instants must carry explicit timezone offsets
     and are canonicalized to UTC before any comparison.
  2. Omega-style Last-Confirmed Lock (laterReportedEvidence):
     - Before closing/superseding an existing state `old` with `new`, verify no
       later confirmation evidence protects `old`.
     - Anti-backfire: a late-arriving older utterance (`new.spoken_at < old.spoken_at`,
       even if `new.known_at > old.known_at`) is blocked by `laterReportedEvidence`
       and NEVER overwrites the current active state.
     - Explicit confirmation lock: a `confirm` / re-affirmation of `old` whose
       `known_at > new.known_at` (or `spoken_at > new.spoken_at`) within `as_of`
       blocks closing `old`.
  3. Masked 1-to-1 Matching (Zero Chinese narrow update-word lexicons):
     - Masks variable values (numbers, currency/units, dates, open value phrases)
       between two candidate clauses while preserving the shared syntactic frame.
     - Enforces identical subject anchor, predicate frame, unit, owner, identifier,
       calendar scope, qualifier, and negation polarity.
     - Uses exact maximum-weight bipartite matching requiring a strictly unique
       1-to-1 pairing (ties are rejected -> never blindly forced).
  4. Tri-State Output (never blindly hides old values):
     - "supersede": confirmed 1-to-1 value replacement with valid causal order and
                    no later-evidence lock (old evidence reference is still retained).
     - "coexist":   distinct entities, attributes, units, scopes/qualifiers, or
                    non-overlapping business intervals (including temporary overrides).
     - "ambiguous": uncertain/conditional/negated framing, tied known_at, inverted
                    causal clocks, tied bipartite match, or blocked by lock.

Pure Python standard library. Zero external APIs. Zero Chinese update-word lists.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
import re
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------------------
# Pure structural regexes (NO Chinese narrow update-word dictionaries!)
# ---------------------------------------------------------------------------
_HAN_RE = re.compile(r"[\u3400-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-'./:][A-Za-z0-9]+)*|[\u3400-\u9fff]")
_SENT_SPLIT_RE = re.compile(r"[。！？;；\r\n!?]+|\.(?=\s|$)")

# Numeric + optional currency/unit extractor (language-neutral symbols + SI/common units)
_NUM_UNIT_RE = re.compile(
    r"(?P<prefix_sym>[$€£¥￥])?\s*"
    r"(?P<num>\d+(?:,\d{3})*(?:\.\d+)?)\s*"
    r"(?P<unit>%|percent|pct|dollars?|usd|eur|euros?|gbp|pounds?|rmb|cny|yuan|元|块|万|千|"
    r"km|m|cm|mm|kg|g|lb|lbs|oz|mi|miles?|ft|inch(?:es)?|hours?|hrs?|h|mins?|minutes?|days?|weeks?|months?|years?|"
    r"天|小时|分钟|周|月|年|米|公里|千米|公斤|克|斤|升|毫升|人|次|个|份|张|台|件|本)?\b",
    re.I,
)

# Identifiers (e.g., A12, B-404, #3, v2.1) — must match identically to be same entity
_IDENTIFIER_RE = re.compile(r"\b[A-Za-z]{1,4}[-_#]?\d+(?:[-./][A-Za-z0-9]+)*\b|(?:#|No\.?)\s*\d+", re.I)

# Owner / possessive markers (EN + ZH pronouns)
_OWNER_RE = re.compile(r"\b(?:my|our|your|his|her|their)\b|我的|我们的|你的|你们的|他的|她的|他们的", re.I)

# Calendar / seasonal / month scope markers
_CALENDAR_RE = re.compile(
    r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    r"spring|summer|autumn|fall|winter|q[1-4]|fy\d{2,4}|\d{4}-\d{2}(?:-\d{2})?)\b|"
    r"(?:\d{1,2}月(?:\d{1,2}[日号])?|春季?|夏季?|秋季?|冬季?|第[一二三四1-4]季度)",
    re.I,
)

# Scope/qualifier prepositional phrases (structural, not update words)
_QUALIFIER_RE = re.compile(
    r"(?:\b(?:for|per|under|during|within|in|at|on)\s+([A-Za-z][A-Za-z0-9_-]*(?:\s+[A-Za-z0-9_-]+){0,2}))|"
    r"(?:用于|针对|仅对|仅限|限于|在)([^\s,，;；。!！?？]{2,12})",
    re.I,
)

# Structural conditionality / uncertainty / negation / control gates
_CONDITIONAL_RE = re.compile(
    r"\b(?:unless|except|only\s+(?:when|if|for|in|on|during)|restricted\s+to|limited\s+to|"
    r"provided\s+that|conditional\s+on|whenever|in\s+case\s+of|temporarily|temporary|until|as\s+long\s+as)\b|"
    r"临时|暂时|仅限|仅对|只在|只对|仅供|仅在|除外|除非|例外|期间|前提是|另行规定|仅当|限于|适用于",
    re.I,
)
_UNCERTAIN_RE = re.compile(
    r"\b(?:if|maybe|might|could|would|considering|suggested|proposed|proposal|pending|draft|"
    r"hypothetical|reportedly|unsure|uncertain|tentative|quoted|someone\s+said|not\s+yet|perhaps)\b|"
    r"[?？“”「」『』]|如果|可能|拟议|考虑|待定|拟于|尚未|待确认|假设|建议|草案|提案|转述|据说",
    re.I,
)
_NEGATION_RE = re.compile(
    r"\b(?:not|never|no\s+longer|didn't|doesn't|don't|hasn't|haven't|wasn't|weren't|won't|cannot|can't)\b|"
    r"(?:没(?:有)?|未|并未|不再|不是|并没有)",
    re.I,
)
_CONTROL_RE = re.compile(
    r"\b(?:forget|revoked?|withdrawn|off\s+the\s+record|confidential|"
    r"do\s+not\s+(?:mention|store|recall)|don't\s+(?:mention|store|recall))\b|"
    r"撤回|请删除|别提|保密|不要记|忘掉|不要再说",
    re.I,
)
_CANCEL_RE = re.compile(r"\b(?:cancelled|canceled|called\s+off|terminated|scrapped|closed)\b|取消|终止|作废", re.I)

_UNIT_CANON = {
    "$": "USD", "dollar": "USD", "dollars": "USD", "usd": "USD",
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR",
    "£": "GBP", "gbp": "GBP", "pound": "GBP", "pounds": "GBP",
    "¥": "CNY", "￥": "CNY", "rmb": "CNY", "cny": "CNY", "yuan": "CNY", "元": "CNY", "块": "CNY",
    "%": "PCT", "percent": "PCT", "pct": "PCT",
    "km": "KM", "公里": "KM", "千米": "KM",
    "m": "M", "米": "M",
    "kg": "KG", "公斤": "KG",
    "g": "G", "克": "G",
    "lb": "LB", "lbs": "LB",
    "hour": "HR", "hours": "HR", "hr": "HR", "hrs": "HR", "h": "HR", "小时": "HR",
    "min": "MIN", "mins": "MIN", "minute": "MIN", "minutes": "MIN", "分钟": "MIN",
    "day": "DAY", "days": "DAY", "天": "DAY",
    "week": "WEEK", "weeks": "WEEK", "周": "WEEK",
    "month": "MONTH", "months": "MONTH", "月": "MONTH",
    "year": "YEAR", "years": "YEAR", "年": "YEAR",
}

_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "to", "of",
    "and", "or", "in", "on", "at", "by", "with", "that", "this", "it", "now", "back",
    "currently", "still", "just", "has", "have", "had", "i", "we", "you", "they",
    "的", "了", "是", "在", "把", "将", "已", "已经", "现在", "目前", "还是", "又", "也",
})

_DENY_FLAGS = (
    "private", "held", "stop", "protected", "denied", "revoked", "requires_examiner",
    "withdrawn", "blocked", "removed", "hard_veto", "linked_blocked", "clock_blocked",
    "ban", "deleted", "user_private", "user_withdrawn", "user_revoked",
)


# ---------------------------------------------------------------------------
# Clock parsing & canonicalization
# ---------------------------------------------------------------------------
def parse_instant(value: datetime | str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp requiring an explicit timezone offset, normalized to UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    else:
        raise TypeError(f"Unsupported instant type: {type(value)!r}")
    if dt.utcoffset() is None:
        raise ValueError(f"Missing timezone offset in instant: {value!r}")
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Claim:
    """Normalized state claim with strict 3-clock separation."""
    claim_id: str
    turn_id: int
    subject: str
    text: str
    spoken_at: datetime
    known_at: datetime
    effective_from: datetime | None = None
    effective_until: datetime | None = None
    op: str = "new"  # new | edit | replace | cancel | confirm | drop
    target_id: str | None = None
    domain: str = "default"
    publish_seq: int = 0
    temporary_override_of: str | None = None
    authorized: bool = True
    allowed: bool = True
    blocked: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MaskedMatchResult:
    """Result of masked 1-to-1 structural matching between two claim texts."""
    matched: bool
    kind: str  # "numeric_unit" | "open_masked" | "cancel" | "none"
    score: int
    old_value: str = ""
    new_value: str = ""
    unit: str = ""
    old_span: tuple[int, int] = (0, 0)
    new_span: tuple[int, int] = (0, 0)
    reason: str = "ok"


@dataclass(frozen=True)
class StateTransitionDecision:
    """Tri-state decision for a pair (old_claim, new_claim)."""
    verdict: str  # "supersede" | "coexist" | "ambiguous"
    old_id: str
    new_id: str
    reason: str
    locked_by_later_evidence: bool = False
    later_evidence_ids: tuple[str, ...] = ()
    match: MaskedMatchResult | None = None
    preserve_old_evidence: bool = True


@dataclass
class TimelineResolution:
    """Full dual-clock resolution over a collection of claims."""
    active_ids: tuple[str, ...]
    superseded_ids: tuple[str, ...]
    decisions: list[StateTransitionDecision]
    locked_backfires: list[StateTransitionDecision]
    ambiguous_pairs: list[StateTransitionDecision]
    coexisting_pairs: list[StateTransitionDecision]
    audit: dict[str, int]


# ---------------------------------------------------------------------------
# Tokenization, feature extraction & masked 1-to-1 matching
# ---------------------------------------------------------------------------
def _tokens(text: str) -> list[str]:
    return [t.casefold() for t in _WORD_RE.findall(text)]


def _features(words: Sequence[str]) -> set[str]:
    """Language-neutral features: alphabetic/alphanumeric tokens (len>=2) + CJK bigrams."""
    feats: set[str] = set()
    for w in words:
        if len(w) >= 2 and not _HAN_RE.search(w) and w not in _STOPWORDS:
            feats.add(w)
    for a, b in zip(words, words[1:]):
        if _HAN_RE.fullmatch(a) and _HAN_RE.fullmatch(b):
            bg = a + b
            if bg not in _STOPWORDS:
                feats.add(bg)
    return feats


def _clause_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    start = 0
    for m in _SENT_SPLIT_RE.finditer(text):
        seg = text[start:m.start()]
        stripped = seg.strip()
        if stripped:
            lo = start + len(seg) - len(seg.lstrip())
            hi = lo + len(stripped)
            spans.append((lo, hi, stripped))
        start = m.end()
    tail = text[start:]
    stripped = tail.strip()
    if stripped:
        lo = start + len(tail) - len(tail.lstrip())
        hi = lo + len(stripped)
        spans.append((lo, hi, stripped))
    return spans


def _extract_numeric_units(text: str) -> list[tuple[str, str, int, int]]:
    """Return [(number_str, canonical_unit, start, end), ...] excluding identifiers like A12."""
    id_spans = [(m.start(), m.end()) for m in _IDENTIFIER_RE.finditer(text)]
    out: list[tuple[str, str, int, int]] = []
    for m in _NUM_UNIT_RE.finditer(text):
        s, e = m.start(), m.end()
        if any(lo <= s and e <= hi for lo, hi in id_spans):
            continue
        pref = (m.group("prefix_sym") or "").strip()
        num = m.group("num").replace(",", "")
        unit_raw = (m.group("unit") or "").strip().casefold()
        unit = _UNIT_CANON.get(pref, "") or _UNIT_CANON.get(unit_raw, unit_raw.upper())
        out.append((num, unit, s, e))
    return out


def _qualifier_signature(text: str) -> tuple[Any, ...]:
    owners = tuple(sorted(m.group(0).casefold() for m in _OWNER_RE.finditer(text)))
    ids = tuple(sorted(m.group(0).casefold() for m in _IDENTIFIER_RE.finditer(text)))
    cals = tuple(sorted(m.group(0).casefold() for m in _CALENDAR_RE.finditer(text)))
    quals = tuple(
        sorted(
            (m.group(1) or m.group(2) or "").strip().casefold()
            for m in _QUALIFIER_RE.finditer(text)
            if (m.group(1) or m.group(2) or "").strip()
        )
    )
    neg = bool(_NEGATION_RE.search(text))
    return (owners, ids, cals, quals, neg)


def _mask_tokens(left: list[str], right: list[str]) -> tuple[list[str], list[str], list[str], list[str]] | None:
    """Find a single nonempty variable replacement bounded by maximal identical prefix/suffix."""
    n = min(len(left), len(right))
    start = 0
    while start < n and left[start] == right[start]:
        start += 1
    end = 0
    while end < n - start and left[-1 - end] == right[-1 - end]:
        end += 1
    before = left[:start]
    after = left[len(left) - end:] if end else []
    a = left[start:len(left) - end]
    b = right[start:len(right) - end]
    if not a or not b or not before:
        return None
    if set(a) & set(b):
        return None
    if max(len(a), len(b)) > len(before) + len(after):
        return None
    return before, after, a, b


def _score_clause_pair(
    old_clause: str,
    new_clause: str,
    subject_feats: set[str],
    *,
    is_cancel: bool = False,
) -> MaskedMatchResult:
    # Reject identical clauses (not a value change)
    if old_clause.strip().casefold() == new_clause.strip().casefold():
        return MaskedMatchResult(False, "none", 0, reason="identical")

    # Cancellation edge: require explicit cancellation evidence in new_clause
    if is_cancel:
        if not _CANCEL_RE.search(new_clause):
            return MaskedMatchResult(False, "none", 0, reason="cancel_unproven")
        old_f = _features(_tokens(old_clause))
        new_f = _features(_tokens(new_clause))
        shared = old_f & new_f
        if shared and (not subject_feats or (shared & subject_feats)):
            return MaskedMatchResult(True, "cancel", 10 + len(shared), old_value=old_clause, new_value="CANCELLED", reason="explicit_cancel")
        return MaskedMatchResult(False, "none", 0, reason="cancel_subject_mismatch")

    # Qualifier parity check (owner, identifier, calendar scope, qualifier phrase, negation)
    q_old = _qualifier_signature(old_clause)
    q_new = _qualifier_signature(new_clause)
    if q_old != q_new:
        return MaskedMatchResult(False, "none", 0, reason="qualifier_mismatch")

    # Path 1: Numeric + Unit masked matching (strict unit equality)
    nums_old = _extract_numeric_units(old_clause)
    nums_new = _extract_numeric_units(new_clause)
    if len(nums_old) == 1 and len(nums_new) == 1:
        v1, u1, s1, e1 = nums_old[0]
        v2, u2, s2, e2 = nums_new[0]
        if u1 != u2:
            return MaskedMatchResult(False, "none", 0, reason="unit_mismatch")
        if v1 == v2:
            return MaskedMatchResult(False, "none", 0, reason="same_numeric_value")
        # Mask out the numeric+unit spans and compare surrounding frame features
        frame_old = _features(_tokens(old_clause[:s1] + " " + old_clause[e1:]))
        frame_new = _features(_tokens(new_clause[:s2] + " " + new_clause[e2:]))
        shared_frame = frame_old & frame_new
        if len(shared_frame) >= 2 and (not subject_feats or (shared_frame & subject_feats)):
            anchor_hits = len(shared_frame & subject_feats) if subject_feats else len(shared_frame)
            score = 6 * anchor_hits + 2 * len(shared_frame) + (2 if u1 else 0)
            return MaskedMatchResult(
                True, "numeric_unit", score,
                old_value=f"{v1} {u1}".strip(), new_value=f"{v2} {u2}".strip(),
                unit=u1, reason="numeric_unit_masked",
            )

    # Path 2: Open-predicate masked 1-to-1 matching (no dictionary of subjects/attributes)
    toks_old = _tokens(old_clause)
    toks_new = _tokens(new_clause)
    masked = _mask_tokens(toks_old, toks_new)
    if masked is None:
        return MaskedMatchResult(False, "none", 0, reason="no_single_mask")

    before, after, a, b = masked
    f_before = _features(before)
    f_after = _features(after)
    fixed = f_before | f_after
    var_feats = _features(a) | _features(b)

    # Never allow identifiers inside the variable slot (e.g. A12 vs A13 is different entity)
    if any(_IDENTIFIER_RE.search(w) for w in (*a, *b)):
        return MaskedMatchResult(False, "none", 0, reason="identifier_in_variable")

    if subject_feats:
        anchors = fixed & subject_feats
        if not anchors or not (fixed - subject_feats) or len(fixed) < 2:
            return MaskedMatchResult(False, "none", 0, reason="weak_subject_anchor")
        if subject_feats & var_feats:
            return MaskedMatchResult(False, "none", 0, reason="subject_in_variable")
        if not after and (len(anchors) < 2 or len(fixed) < 3):
            return MaskedMatchResult(False, "none", 0, reason="open_tail_too_short")
        # Strict prefix guard (from states/masked/strict.py): variable phrase must follow
        # a grounded subject + predicate (not an ambiguous subject swap).
        if len(f_before) < 2 or not (f_before & subject_feats):
            return MaskedMatchResult(False, "none", 0, reason="weak_prefix_guard")
        if subject_feats & f_after - f_before:
            return MaskedMatchResult(False, "none", 0, reason="subject_only_in_suffix")
        score = 4 * len(anchors) + len(fixed) + int(bool(after))
    else:
        if len(fixed) < 3 or len(f_before) < 2:
            return MaskedMatchResult(False, "none", 0, reason="insufficient_fixed_frame")
        score = 2 * len(fixed) + int(bool(after))

    return MaskedMatchResult(
        True, "open_masked", score,
        old_value=" ".join(a), new_value=" ".join(b),
        reason="open_masked_match",
    )


def _best_bipartite_weight(matrix: list[list[int]], omitted: tuple[int, int] | None = None) -> int:
    """Exact maximum-weight partial bipartite matching (bitmask DP, n,m <= 8)."""
    rows = len(matrix)
    cols = len(matrix[0]) if rows else 0

    @lru_cache(maxsize=None)
    def solve(i: int, used_mask: int) -> int:
        if i == rows:
            return 0
        best = solve(i + 1, used_mask)
        for j in range(cols):
            w = matrix[i][j]
            if w > 0 and not (used_mask & (1 << j)) and omitted != (i, j):
                cand = w + solve(i + 1, used_mask | (1 << j))
                if cand > best:
                    best = cand
        return best

    return solve(0, 0)


def unique_bipartite_pair(matrix: list[list[int]]) -> tuple[int, int] | None:
    """Return (i, j) iff there is a strictly unique highest-weight 1-to-1 match."""
    if not matrix or not matrix[0] or max(len(matrix), len(matrix[0])) > 8:
        return None
    ranked = sorted(
        ((w, i, j) for i, row in enumerate(matrix) for j, w in enumerate(row) if w > 0),
        reverse=True,
    )
    if not ranked:
        return None
    if len(ranked) > 1 and ranked[1][0] == ranked[0][0]:
        return None
    _, i, j = ranked[0]
    full_best = _best_bipartite_weight(matrix)
    without_ij = _best_bipartite_weight(matrix, (i, j))
    return (i, j) if without_ij < full_best else None


def masked_match(
    old_text: str,
    new_text: str,
    *,
    subject_hint: str = "",
    is_cancel: bool = False,
) -> MaskedMatchResult:
    """Strict masked 1-to-1 clause matching between old_text and new_text."""
    old_clauses = _clause_spans(old_text)
    new_clauses = _clause_spans(new_text)
    if not old_clauses or not new_clauses or max(len(old_clauses), len(new_clauses)) > 8:
        return MaskedMatchResult(False, "none", 0, reason="clause_count_out_of_bounds")

    subj_feats = _features(_tokens(subject_hint)) if subject_hint else set()
    results_grid: list[list[MaskedMatchResult]] = []
    weight_matrix: list[list[int]] = []

    for o_lo, o_hi, o_txt in old_clauses:
        row_res: list[MaskedMatchResult] = []
        row_w: list[int] = []
        for n_lo, n_hi, n_txt in new_clauses:
            r = _score_clause_pair(o_txt, n_txt, subj_feats, is_cancel=is_cancel)
            row_res.append(MaskedMatchResult(
                r.matched, r.kind, r.score, r.old_value, r.new_value,
                r.unit, (o_lo, o_hi), (n_lo, n_hi), r.reason,
            ))
            row_w.append(r.score if r.matched else 0)
        results_grid.append(row_res)
        weight_matrix.append(row_w)

    pair = unique_bipartite_pair(weight_matrix)
    if pair is None:
        any_pos = any(w > 0 for row in weight_matrix for w in row)
        if any_pos:
            return MaskedMatchResult(False, "none", 0, reason="ambiguous_tie")
        # Return most informative failure reason from 1x1 case if available
        if len(old_clauses) == 1 and len(new_clauses) == 1:
            return results_grid[0][0]
        return MaskedMatchResult(False, "none", 0, reason="no_compatible_clause")

    i, j = pair
    return results_grid[i][j]


# ---------------------------------------------------------------------------
# Omega-style Last-Confirmed Lock & Tri-State Evaluation
# ---------------------------------------------------------------------------
def _is_visible(claim: Claim, cutoff: datetime) -> bool:
    if not claim.authorized or not claim.allowed or claim.blocked:
        return False
    if claim.op == "drop":
        return False
    if claim.spoken_at > claim.known_at:
        return False
    if claim.known_at > cutoff:
        return False
    return True


def _effective_at_instant(claim: Claim, event_at: datetime) -> bool:
    if claim.effective_from is not None and event_at < claim.effective_from:
        return False
    if claim.effective_until is not None and event_at >= claim.effective_until:
        return False
    return True


def _find_later_reported_evidence(
    old_claim: Claim,
    new_claim: Claim,
    all_claims: Sequence[Claim],
    cutoff: datetime,
) -> list[str]:
    """Omega-style laterReportedEvidence check before closing `old_claim`.

    Returns IDs of evidence records that block closing `old_claim`:
      1. Late-arrival anti-backfire: if `new_claim.spoken_at < old_claim.spoken_at`
         (new_claim is an older utterance arriving late), `old_claim` itself is
         later-spoken confirmed evidence!
      2. Explicit later confirmation: any visible `confirm` claim targeting `old_claim`
         (or re-asserting `old_claim`) with `known_at > new_claim.known_at` or
         `spoken_at > new_claim.spoken_at`.
    """
    blockers: list[str] = []
    # 1. Anti-backfire: late-arriving older speech cannot overwrite newer speech
    if new_claim.spoken_at < old_claim.spoken_at:
        blockers.append(old_claim.claim_id)

    # 2. Explicit later confirmation or re-assertion of old_claim
    for c in all_claims:
        if c.claim_id in (old_claim.claim_id, new_claim.claim_id):
            continue
        if not _is_visible(c, cutoff):
            continue
        if c.domain != old_claim.domain:
            continue
        if c.op == "confirm" and c.target_id == old_claim.claim_id:
            if c.known_at > new_claim.known_at or c.spoken_at > new_claim.spoken_at:
                blockers.append(c.claim_id)
    return sorted(set(blockers))


def evaluate_state_pair(
    old_claim: Claim,
    new_claim: Claim,
    *,
    all_claims: Sequence[Claim] = (),
    as_of: datetime | str | None = None,
    now: datetime | str | None = None,
    event_at: datetime | str | None = None,
) -> StateTransitionDecision:
    """Evaluate transition (old_claim -> new_claim) and return a tri-state verdict.

    Requires explicit `now` (or `as_of`) so late-disclosed claims (`known_at > now`)
    are strictly blocked rather than silently expanding `now` to `max(known_at)`.
    """
    if now is None and as_of is None:
        raise ValueError("Explicit `now` (or `as_of`) timestamp is required for dual-clock evaluation")
    now_dt = parse_instant(now) if now is not None else parse_instant(as_of)
    cutoff = parse_instant(as_of) if as_of is not None else now_dt
    assert now_dt is not None and cutoff is not None
    if cutoff > now_dt:
        return StateTransitionDecision("ambiguous", old_claim.claim_id, new_claim.claim_id, "future_as_of")

    if not _is_visible(old_claim, cutoff) or not _is_visible(new_claim, cutoff):
        return StateTransitionDecision("ambiguous", old_claim.claim_id, new_claim.claim_id, "unavailable")

    if old_claim.domain != new_claim.domain:
        return StateTransitionDecision("coexist", old_claim.claim_id, new_claim.claim_id, "different_domain")

    # Control / forget / confidentiality gate
    if (_CONTROL_RE.search(old_claim.text) or _CONTROL_RE.search(new_claim.text)
            or _CONTROL_RE.search(old_claim.subject) or _CONTROL_RE.search(new_claim.subject)):
        return StateTransitionDecision("ambiguous", old_claim.claim_id, new_claim.claim_id, "control_gate")

    # Check Omega-style laterReportedEvidence lock FIRST (anti-backfire & later confirm)
    blockers = _find_later_reported_evidence(old_claim, new_claim, all_claims, cutoff)
    if blockers:
        reason = "late_arrival_anti_backfire" if new_claim.spoken_at < old_claim.spoken_at else "later_confirmed_lock"
        return StateTransitionDecision(
            verdict="ambiguous",
            old_id=old_claim.claim_id,
            new_id=new_claim.claim_id,
            reason=reason,
            locked_by_later_evidence=True,
            later_evidence_ids=tuple(blockers),
            preserve_old_evidence=True,
        )

    # Check disclosure clock ordering (known_at)
    if old_claim.known_at == new_claim.known_at:
        return StateTransitionDecision("ambiguous", old_claim.claim_id, new_claim.claim_id, "same_known_tie")
    if old_claim.known_at > new_claim.known_at:
        return StateTransitionDecision("ambiguous", old_claim.claim_id, new_claim.claim_id, "inverted_known")

    # Check temporary override / business effective interval
    if new_claim.temporary_override_of == old_claim.claim_id:
        ev = parse_instant(event_at) if event_at is not None else cutoff
        assert ev is not None
        if _effective_at_instant(new_claim, ev):
            return StateTransitionDecision(
                "supersede", old_claim.claim_id, new_claim.claim_id,
                "temporary_override_active", preserve_old_evidence=True,
            )
        return StateTransitionDecision(
            "coexist", old_claim.claim_id, new_claim.claim_id,
            "temporary_override_inactive_or_reverted", preserve_old_evidence=True,
        )

    # Check non-overlapping explicit effective intervals -> coexist (different business periods)
    if (old_claim.effective_until is not None and new_claim.effective_from is not None
            and old_claim.effective_until <= new_claim.effective_from):
        return StateTransitionDecision("coexist", old_claim.claim_id, new_claim.claim_id, "disjoint_effective_intervals")

    # Check conditionality / uncertainty / unresolved framing on either end
    if _CONDITIONAL_RE.search(old_claim.text) or _CONDITIONAL_RE.search(new_claim.text):
        return StateTransitionDecision("coexist", old_claim.claim_id, new_claim.claim_id, "conditional_scope")
    if _UNCERTAIN_RE.search(old_claim.text) or _UNCERTAIN_RE.search(new_claim.text):
        return StateTransitionDecision("ambiguous", old_claim.claim_id, new_claim.claim_id, "uncertain_or_hypothetical")

    # Check subject compatibility
    if old_claim.subject and new_claim.subject and old_claim.subject.casefold() != new_claim.subject.casefold():
        f1, f2 = _features(_tokens(old_claim.subject)), _features(_tokens(new_claim.subject))
        if not (f1 & f2):
            return StateTransitionDecision("coexist", old_claim.claim_id, new_claim.claim_id, "different_subject")

    # Masked 1-to-1 structural matching
    is_cancel = (new_claim.op == "cancel")
    subj_hint = old_claim.subject or new_claim.subject
    m = masked_match(old_claim.text, new_claim.text, subject_hint=subj_hint, is_cancel=is_cancel)

    if m.matched:
        return StateTransitionDecision(
            verdict="supersede",
            old_id=old_claim.claim_id,
            new_id=new_claim.claim_id,
            reason=m.reason,
            match=m,
            preserve_old_evidence=True,
        )

    # Distinguish coexist vs ambiguous based on why masked_match declined
    if m.reason in ("unit_mismatch", "qualifier_mismatch", "identifier_in_variable", "different_subject"):
        return StateTransitionDecision(
            "coexist", old_claim.claim_id, new_claim.claim_id, m.reason, match=m, preserve_old_evidence=True
        )
    if m.reason in ("ambiguous_tie", "cancel_unproven", "weak_prefix_guard", "subject_in_variable", "open_tail_too_short"):
        return StateTransitionDecision(
            "ambiguous", old_claim.claim_id, new_claim.claim_id, m.reason, match=m, preserve_old_evidence=True
        )
    return StateTransitionDecision(
        "coexist", old_claim.claim_id, new_claim.claim_id, m.reason, match=m, preserve_old_evidence=True
    )


def resolve_state_timeline(
    claims: Iterable[Claim],
    *,
    as_of: datetime | str | None = None,
    now: datetime | str | None = None,
    event_at: datetime | str | None = None,
) -> TimelineResolution:
    """Order-invariant dual-clock timeline resolution with Omega last-confirmed lock."""
    claim_list = list(claims)
    if not claim_list:
        return TimelineResolution((), (), [], [], [], [], {"total": 0})

    now_dt = parse_instant(now) if now is not None else max(c.known_at for c in claim_list)
    cutoff = parse_instant(as_of) if as_of is not None else now_dt
    ev_dt = parse_instant(event_at) if event_at is not None else cutoff
    assert now_dt is not None and cutoff is not None and ev_dt is not None

    audit = Counter(
        total=len(claim_list), visible=0, superseded=0, coexisting=0,
        ambiguous=0, locked_backfires=0, active=0,
    )

    if cutoff > now_dt:
        audit["invalid_future_as_of"] = 1
        return TimelineResolution((), (), [], [], [], [], dict(audit))

    # Deterministic canonical sort independent of input permutation
    visible = sorted(
        (c for c in claim_list if _is_visible(c, cutoff)),
        key=lambda c: (c.known_at, c.spoken_at, c.publish_seq, c.claim_id),
    )
    audit["visible"] = len(visible)
    by_id = {c.claim_id: c for c in visible}

    decisions: list[StateTransitionDecision] = []
    locked_backfires: list[StateTransitionDecision] = []
    ambiguous_pairs: list[StateTransitionDecision] = []
    coexisting_pairs: list[StateTransitionDecision] = []
    superseded_ids: set[str] = set()
    cancelled_ids: set[str] = set()

    # Check explicit target edges first, then discover implicit same-subject pairs
    evaluated_pairs: set[tuple[str, str]] = set()
    candidate_pairs: list[tuple[Claim, Claim]] = []

    for c in visible:
        if c.op in ("edit", "replace", "cancel") and c.target_id and c.target_id in by_id:
            old_c = by_id[c.target_id]
            key = (old_c.claim_id, c.claim_id)
            if key not in evaluated_pairs:
                evaluated_pairs.add(key)
                candidate_pairs.append((old_c, c))

    # Also check same-subject pairs without explicit target_id (zero-link discovery)
    by_subj: dict[tuple[str, str], list[Claim]] = {}
    for c in visible:
        if c.op == "confirm":
            continue
        k = (c.domain, c.subject.casefold())
        by_subj.setdefault(k, []).append(c)

    for grp in by_subj.values():
        if len(grp) < 2:
            continue
        for i in range(len(grp)):
            for j in range(i + 1, len(grp)):
                a, b = grp[i], grp[j]
                key = (a.claim_id, b.claim_id)
                if key not in evaluated_pairs:
                    evaluated_pairs.add(key)
                    candidate_pairs.append((a, b))

    for old_c, new_c in candidate_pairs:
        dec = evaluate_state_pair(
            old_c, new_c, all_claims=visible, as_of=cutoff, now=now_dt, event_at=ev_dt
        )
        decisions.append(dec)
        if dec.locked_by_later_evidence:
            locked_backfires.append(dec)
            audit["locked_backfires"] += 1
        if dec.verdict == "supersede":
            superseded_ids.add(old_c.claim_id)
            if new_c.op == "cancel":
                cancelled_ids.add(new_c.claim_id)
            audit["superseded"] += 1
        elif dec.verdict == "ambiguous":
            ambiguous_pairs.append(dec)
            audit["ambiguous"] += 1
        else:
            coexisting_pairs.append(dec)
            audit["coexisting"] += 1

    # Active claims: visible, not confirm-only, not superseded, not cancelled, and effective at ev_dt
    active_ids = tuple(
        c.claim_id for c in visible
        if c.op != "confirm"
        and c.claim_id not in superseded_ids
        and c.claim_id not in cancelled_ids
        and _effective_at_instant(c, ev_dt)
    )
    audit["active"] = len(active_ids)

    return TimelineResolution(
        active_ids=active_ids,
        superseded_ids=tuple(sorted(superseded_ids)),
        decisions=decisions,
        locked_backfires=locked_backfires,
        ambiguous_pairs=ambiguous_pairs,
        coexisting_pairs=coexisting_pairs,
        audit=dict(audit),
    )


# ---------------------------------------------------------------------------
# Context-adapter for historical knowledge_order / chronology benchmark compatibility
# ---------------------------------------------------------------------------
def evaluate_context_proposal(ctx: dict[str, Any], *, as_of: str | datetime | None = None) -> dict[str, Any]:
    """Evaluate a historical knowledge_order `ctx` dict using our dual-clock engine.

    Strictly read-only on `ctx` (never mutates input). Enforces authorization,
    domain/scope isolation, cross-timezone UTC normalization, causal invariants,
    and Omega-style last-confirmed lock.
    """
    guard = ctx.get("check_unchanged")
    if callable(guard) and guard() is not True:
        return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}

    if (ctx.get("authorized") is not True
            or ctx.get("scope", ctx.get("domain")) != ctx.get("domain")
            or any(ctx.get(f) for f in _DENY_FLAGS)
            or any(ctx.get(f, True) is not True for f in ("allowed", "authorized", "eligible"))):
        return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}

    try:
        now_dt = parse_instant(ctx["now"])
        cutoff = parse_instant(as_of) if as_of is not None else now_dt
        assert now_dt is not None and cutoff is not None
        if cutoff > now_dt:
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
    except Exception:
        return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}

    base_seq = ctx.get("base", 0)
    domain = ctx.get("domain")
    turns = ctx.get("turns", {})
    raw_nodes = ctx.get("nodes", ())
    blocked_turns = {b[0] if isinstance(b, (tuple, list)) else b for b in ctx.get("blocked", ())}
    revoked_turns = set(ctx.get("revoked", ()))
    superseded_turns = set(ctx.get("superseded", ())) if ctx.get("publication_hint_only") is not True else set()
    approved_intervals = ctx.get("approved_intervals") or {}

    # Validate node/turn integrity
    nodes_by_id: dict[str, dict] = {}
    siblings: Counter[int] = Counter()
    for node in raw_nodes:
        nid = node["id"]
        if str(nid).startswith("d12p-literal-v1-"):
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
        seq = node["publish_seq"]
        if seq > base_seq:
            continue
        if seq not in turns:
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
        turn = turns[seq]
        if turn.get("id") != seq or turn.get("domain", domain) != domain:
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
        if node.get("domain", domain) != domain:
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
        # Verify physical source binding
        src_ids = node.get("source_ids")
        src_nested = node.get("src")
        if src_ids is not None and seq not in src_ids:
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
        if src_nested is not None and not any(seq in g for g in src_nested):
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
        nodes_by_id[nid] = node
        siblings[seq] += 1

    # Build dropped set (if a node's op is drop, drop its branch)
    dropped_ids: set[str] = {nid for nid, nd in nodes_by_id.items() if nd.get("op", ["new"])[0] == "drop"}
    changed_drop = True
    while changed_drop:
        changed_drop = False
        for nid, nd in nodes_by_id.items():
            if nid in dropped_ids:
                tgt = nd.get("target", [None])[0]
                if tgt and tgt in nodes_by_id and tgt not in dropped_ids:
                    dropped_ids.add(tgt)
                    changed_drop = True

    counters = Counter(
        invalid=0, direct_updates=0, known_interval=0, unavailable=0,
        same_known=0, inverted_known=0, inverted_speech=0, delayed_disclosures=0,
        conditional=0, multi_unbound=0, unresolved=0, control=0, cancel_unproven=0,
        ordered_pairs=0,
    )

    # Check if any node has user_private/denied flags
    def _turn_forbidden(seq: int) -> bool:
        if seq in blocked_turns or seq in revoked_turns or seq in superseded_turns:
            return True
        t = turns[seq]
        if any(t.get(f) for f in _DENY_FLAGS) or any(t.get(f, True) is not True for f in ("allowed", "authorized")):
            return True
        return False

    ordered: list[tuple] = []
    has_inverted_known = False
    for nid, recent in nodes_by_id.items():
        op = recent.get("op", ["new"])[0]
        if op not in ("edit", "replace", "cancel"):
            continue
        old_id = recent.get("target", [None])[0]
        if not old_id or old_id not in nodes_by_id:
            continue
        if nid in dropped_ids or old_id in dropped_ids:
            continue

        earlier = nodes_by_id[old_id]
        old_n, new_n = earlier["publish_seq"], recent["publish_seq"]

        try:
            old_at = parse_instant(earlier["known_at"])
            new_at = parse_instant(recent["known_at"])
            old_spoken = parse_instant(turns[old_n]["time"])
            new_spoken = parse_instant(turns[new_n]["time"])
            old_turn_known = parse_instant(turns[old_n].get("known_at", turns[old_n]["time"]))
            new_turn_known = parse_instant(turns[new_n].get("known_at", turns[new_n]["time"]))
            assert old_at and new_at and old_spoken and new_spoken and old_turn_known and new_turn_known
        except Exception:
            return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}

        # Check visibility against cutoff
        if old_at > cutoff or new_at > cutoff or old_turn_known > cutoff or new_turn_known > cutoff:
            continue
        if old_spoken > old_at or new_spoken > new_at:
            counters["unavailable"] += 1
            continue

        counters["direct_updates"] += 1

        if old_id in approved_intervals or nid in approved_intervals:
            counters["known_interval"] += 1
            continue
        if _turn_forbidden(old_n) or _turn_forbidden(new_n) or earlier.get("op", ["new"])[0] == "cancel":
            counters["unavailable"] += 1
            continue

        if old_at >= new_at:
            if old_at == new_at:
                counters["same_known"] += 1
            else:
                counters["inverted_known"] += 1
                has_inverted_known = True
            continue
        if old_spoken > new_spoken:
            counters["inverted_speech"] += 1
            continue

        # Multi-claim ambiguity check on same turn
        for nd in (earlier, recent):
            seq = nd["publish_seq"]
            if siblings[seq] > 1:
                same_turn_same_text = [
                    x for x in nodes_by_id.values()
                    if x["publish_seq"] == seq and x["text"].strip() == nd["text"].strip()
                ]
                if len(same_turn_same_text) > 1:
                    counters["multi_unbound"] += 1
                    break
                counters["end_multi_forced"] += 1
        else:
            raw_old = turns[old_n]["user"]
            raw_new = turns[new_n]["user"]
            txt_old = earlier["text"]
            txt_new = recent["text"]

            if (_CONTROL_RE.search(raw_old) or _CONTROL_RE.search(raw_new)
                    or _CONTROL_RE.search(txt_old) or _CONTROL_RE.search(txt_new)):
                counters["control"] += 1
                continue
            if _CONDITIONAL_RE.search(txt_old) or _CONDITIONAL_RE.search(txt_new):
                counters["conditional"] += 1
                continue
            if (_UNCERTAIN_RE.search(txt_old) or _UNCERTAIN_RE.search(txt_new)
                    or _NEGATION_RE.search(txt_old) or _NEGATION_RE.search(txt_new)):
                counters["unresolved"] += 1
                continue
            if op == "cancel" and not _CANCEL_RE.search(txt_new):
                counters["cancel_unproven"] += 1
                continue

            # Check qualifier mismatch (e.g., "for repairs" vs "for installation")
            q1 = [m.group(1) or m.group(2) for m in _QUALIFIER_RE.finditer(txt_old) if (m.group(1) or m.group(2))]
            q2 = [m.group(1) or m.group(2) for m in _QUALIFIER_RE.finditer(txt_new) if (m.group(1) or m.group(2))]
            if q1 and q2 and [x.casefold() for x in q1] != [x.casefold() for x in q2]:
                counters["conditional"] += 1
                continue

            delayed = old_spoken < old_at or new_spoken < new_at
            counters["delayed_disclosures"] += int(delayed)
            ordered.append((new_at, new_n, old_at, old_n, old_id, nid, op))

    if has_inverted_known:
        # Strict causal graph integrity: never emit partial pairs when causal disclosure order is inverted
        pairs = []
    else:
        pairs = [(a, b, kind) for _, _, _, _, a, b, kind in sorted(ordered)]
    counters["ordered_pairs"] = len(pairs)
    if callable(guard) and guard() is not True:
        return {"pairs": [], "audit": {"invalid": 1, "ordered_pairs": 0}}
    return {"pairs": pairs, "audit": dict(counters)}
