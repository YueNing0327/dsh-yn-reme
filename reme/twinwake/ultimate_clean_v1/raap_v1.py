"""RAAP-v1: Role-Aware Asymmetric Assistant Pruning + Temporal Anchor Protection + Budget-Aware Packing.

Upgrades RAAP-v0 with a pure general-purpose bilingual (EN/ZH) temporal/date anchor whitelist:
- Any assistant sentence containing:
  1. Explicit absolute dates (e.g. 202x-xx-xx, x月x日/号, xxxx年x月, Jan..Dec + day/year, MM/DD/YYYY),
  2. Explicit weekdays or relative temporal anchors (e.g. Monday..Sunday, 星期/周[一..日天],
     yesterday/tomorrow/last week/next month/昨天/明天/上周/下个月/前天/后天),
  3. Duration / relative time offsets / deadlines (e.g. days/weeks/months ago,
     小时/天/周/月前/后, by/before/until + time/date, deadline, 截止),
  is unconditionally locked as a hard anchor sentence with a +/-1 sentence context window!

All RAAP-v0 invariants are strictly preserved:
1. Adaptive trigger: non-overflow cases (<= 4500 and not b_same_as_a) are 100% untouched.
2. Role asymmetry:
   - role == "user": 100% verbatim preserved, never pruned.
   - role == "assistant" and tokens <= 120: 100% verbatim preserved.
   - role == "assistant" and tokens > 120: sentence-level surgical pruning only.
3. Single-sentence gaps (i and i+2 kept) automatically bridged; skipped spans marked with `[...]`.
4. 100% exact substring fidelity (zero character mutation inside kept spans).
5. Hard verification: <= 4500 tokens (0 violations), 0 loss of original A slices.

Pure local, zero external API calls, deterministic, zero domain/dataset-specific wordlists.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import math
import re
from typing import Callable

TOKEN_LIMIT = 4500
SHORT_ASSISTANT_LIMIT = 120
ELLIPSIS_MARKER = "[...]"

# Common abbreviations that should not trigger sentence split on '.'
_ABBREV_RE = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|Fig|No|Vol|Inc|Ltd|Co|U\.S|U\.K|a\.m|p\.m)\.)\s*$",
    re.IGNORECASE,
)
_ENUM_PREFIX_RE = re.compile(r"(?:^|\s)(?:\d{1,3}|[A-Za-z])\.\s*$")
_WORD_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
_FACT_SIGNAL_RE = re.compile(
    r"(?:\d+(?:[.,:/-]\d+)*|\$|€|£|¥|%|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b|\"[^\"]{2,40}\"|「[^」]{1,30}」)"
)

# ---------------------------------------------------------------------------
# Pure general-purpose EN/ZH temporal/date anchor patterns (zero dirty wordlists)
# ---------------------------------------------------------------------------
_EN_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_EN_WEEKDAY = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"

_TEMPORAL_ABS_DATE_RE = re.compile(
    r"(?:"
    # ISO / numeric dates: 2024-05-12, 2025/11/3, 2023.08.15, 2024-09
    r"\b(?:19|20)\d{2}[-/.]\d{1,2}(?:[-/.]\d{1,2})?\b"
    # US/EU numeric dates: 05/12/2024, 3/8/24
    r"|\b\d{1,2}/\d{1,2}/(?:(?:19|20)?\d{2})\b"
    # English Month + Day (optional year) or Month + Year: Jan 15, May 12th, March 3, 2024, Jan 2025
    rf"|\b{_EN_MONTH}\.?\s+(?:\d{{1,2}}(?:st|nd|rd|th)?(?:\s*,?\s*(?:19|20)\d{{2}})?|(?:19|20)\d{{2}})\b"
    # English Day + (of) + Month: 15 March, 3rd of October 2024
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_EN_MONTH}\.?(?:\s*,?\s*(?:19|20)\d{{2}})?\b"
    # Chinese dates: 5月12日, 10月3号, 2024年5月, 二零二四年, 五月十二日
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号]"
    r"|[一二三四五六七八九十两]{1,3}月[一二三四五六七八九十廿卅]{1,3}[日号]"
    r"|\d{4}\s*年(?:\s*\d{1,2}\s*月)?"
    r"|[零〇一二三四五六七八九]{4}\s*年"
    r")",
    re.IGNORECASE,
)

_TEMPORAL_WEEKDAY_REL_RE = re.compile(
    r"(?:"
    # English weekdays
    rf"\b{_EN_WEEKDAY}s?\b"
    # English relative day/period anchors
    r"|\b(?:yesterday|tomorrow|tonight|the\s+day\s+before\s+yesterday|the\s+day\s+after\s+tomorrow)\b"
    rf"|\b(?:last|next|this|past|coming|following|previous)\s+"
    rf"(?:week|weekend|month|year|quarter|semester|night|morning|afternoon|evening|{_EN_WEEKDAY}|{_EN_MONTH})\b"
    # Chinese weekdays
    r"|(?:星期|周|礼拜)[一二三四五六日天末]"
    # Chinese relative temporal anchors
    r"|(?:昨天|昨日|明天|明日|前天|后天|大前天|大后天|昨晚|明晚|今晚|"
    r"上周|下周|本周|这周|上星期|下星期|本星期|上个月|下个月|这个月|本月|上月|下月|"
    r"去年|明年|今年|前年|后年)"
    r")",
    re.IGNORECASE,
)

_TEMPORAL_DURATION_DEADLINE_RE = re.compile(
    r"(?:"
    # English duration / relative offset: 3 days ago, two weeks later, a month before
    r"\b(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|several|few|couple(?:\s+of)?)"
    r"\s+(?:minutes?|hours?|days?|weeks?|months?|years?)\s+(?:ago|later|earlier|before|after|from\s+now)\b"
    # English deadline / temporal boundary: by Friday, before 5pm, until next week, due on May 1, deadline
    r"|\b(?:by|before|until|till|since|due(?:\s+on|\s+by)?)\s+"
    rf"(?:\d{{1,2}}(?::\d{{2}})?\s*(?:am|pm|a\.m\.|p\.m\.)|\d{{4}}[-/.]\d{{1,2}}|{_EN_MONTH}\b|{_EN_WEEKDAY}\b|"
    r"tomorrow|yesterday|today|tonight|noon|midnight|"
    r"(?:the\s+)?end\s+of\s+(?:the\s+)?(?:day|week|month|year|quarter)|(?:next|last)\s+\w+)\b"
    r"|\bdeadline\b"
    # Chinese duration / relative offset: 3天前, 两周后, 半个月内, 2小时前
    r"|(?:\d+|[一二两三四五六七八九十百半几]+)\s*(?:分钟|小时|个小时|天|日|周|星期|个月|月|年)[前后内]"
    # Chinese deadline: 截止, 截止到, 不晚于, 最迟, 最晚
    r"|(?:截止(?:到|至|于|时间|日期)?|不晚于|最迟|最晚)"
    r")",
    re.IGNORECASE,
)


def is_temporal_anchor_sentence(text: str) -> bool:
    """Return True if sentence contains a general EN/ZH date, weekday/relative anchor, or duration/deadline."""
    if not text:
        return False
    return bool(
        _TEMPORAL_ABS_DATE_RE.search(text)
        or _TEMPORAL_WEEKDAY_REL_RE.search(text)
        or _TEMPORAL_DURATION_DEADLINE_RE.search(text)
    )


_EN_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
        "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
        "he", "her", "here", "him", "his", "how", "i", "if", "in", "into", "is",
        "it", "its", "just", "me", "more", "my", "of", "on", "or", "our", "out",
        "she", "should", "so", "some", "that", "the", "their", "them", "then",
        "there", "these", "they", "this", "to", "too", "up", "us", "very", "was",
        "we", "were", "what", "when", "where", "which", "who", "will", "with",
        "would", "you", "your",
    }
)


@dataclass(frozen=True)
class SentenceSpan:
    idx: int
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class PruneResult:
    text: str
    pruned: bool
    orig_tokens: int
    new_tokens: int
    kept_indices: tuple[int, ...]
    total_sentences: int
    segments: tuple[str, ...]
    anchor_indices: tuple[int, ...]
    core_indices: tuple[int, ...]
    temporal_anchor_indices: tuple[int, ...] = ()


def default_count_tokens(text: str) -> int:
    """Fallback lightweight token estimator when tiktoken counter is not passed."""
    if not text:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    non_cjk = re.sub(r"[\u4e00-\u9fff]", " ", text)
    words = len(non_cjk.split())
    return max(1, int(cjk * 1.2 + words * 1.35))


def split_sentences(text: str) -> list[SentenceSpan]:
    """Language-agnostic lossless sentence splitter preserving exact character offsets."""
    n = len(text)
    if n == 0:
        return []

    spans: list[SentenceSpan] = []
    seg_start = 0

    def _emit(raw_start: int, raw_end: int) -> None:
        s = raw_start
        e = raw_end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s < e:
            spans.append(SentenceSpan(idx=len(spans), start=s, end=e, text=text[s:e]))

    i = 0
    while i < n:
        ch = text[i]
        if ch == "\n":
            _emit(seg_start, i)
            i += 1
            seg_start = i
            continue

        if ch in "。！？":
            j = i + 1
            while j < n and text[j] in "。！？!?」』”’\"')】）":
                j += 1
            _emit(seg_start, j)
            i = j
            seg_start = i
            continue

        if ch in ".!?":
            if ch == "." and i > 0 and i + 1 < n and text[i - 1].isdigit() and text[i + 1].isdigit():
                i += 1
                continue
            if ch == "." and i + 1 < n and text[i + 1] == ".":
                i += 1
                continue

            j = i + 1
            while j < n and text[j] in "\"'”’)]}!?":
                j += 1

            if j == n or text[j].isspace():
                prefix = text[seg_start : i + 1]
                if ch == "." and (_ABBREV_RE.search(prefix) or _ENUM_PREFIX_RE.search(prefix)):
                    i = j
                    continue
                _emit(seg_start, j)
                i = j
                seg_start = i
                continue

        i += 1

    if seg_start < n:
        _emit(seg_start, n)

    if not spans and text.strip():
        s = 0
        e = n
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        spans.append(SentenceSpan(idx=0, start=s, end=e, text=text[s:e]))

    return spans


def tokenize_lexical(text: str) -> list[str]:
    """Fast multilingual lexical tokenizer (English lowercased words + CJK chars & bigrams)."""
    if not text:
        return []
    raw = _WORD_RE.findall(text.lower())
    tokens: list[str] = []
    cjk_run: list[str] = []

    def _flush_cjk() -> None:
        if not cjk_run:
            return
        for c in cjk_run:
            tokens.append(c)
        for k in range(len(cjk_run) - 1):
            tokens.append(cjk_run[k] + cjk_run[k + 1])
        cjk_run.clear()

    for tok in raw:
        if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
            cjk_run.append(tok)
        else:
            _flush_cjk()
            if len(tok) >= 2 and tok not in _EN_STOPWORDS:
                tokens.append(tok)
            elif tok.isdigit():
                tokens.append(tok)
    _flush_cjk()
    return tokens


def is_short_user_reply(text: str | None) -> bool:
    """Detect short user reply (<=15 CJK chars / <=15 chars, or <=12 short English words)."""
    if not text:
        return False
    stripped = text.strip()
    if not stripped:
        return False
    compact = re.sub(r"\s+", "", stripped)
    if len(compact) <= 15:
        return True
    cjk_cnt = len(re.findall(r"[\u4e00-\u9fff]", stripped))
    if cjk_cnt == 0:
        words = stripped.split()
        if len(words) <= 12 and len(stripped) <= 75:
            return True
    return False


def _bm25_sentence_scores(
    sentences: list[SentenceSpan],
    query_text: str,
    same_turn_user_text: str = "",
) -> list[float]:
    """Compute fast BM25 lexical relevance scores for each sentence."""
    n_docs = len(sentences)
    if n_docs == 0:
        return []

    q_weights: dict[str, float] = {}
    for t in tokenize_lexical(query_text):
        q_weights[t] = q_weights.get(t, 0.0) + 1.5
    for t in tokenize_lexical(same_turn_user_text):
        q_weights[t] = q_weights.get(t, 0.0) + 1.0

    doc_tfs: list[Counter[str]] = []
    doc_lens: list[int] = []
    df: Counter[str] = Counter()

    for s in sentences:
        toks = tokenize_lexical(s.text)
        tf = Counter(toks)
        doc_tfs.append(tf)
        doc_lens.append(len(toks))
        for term in tf:
            df[term] += 1

    avgdl = (sum(doc_lens) / n_docs) if n_docs else 1.0
    if avgdl <= 0:
        avgdl = 1.0

    k1 = 1.2
    b = 0.75
    scores: list[float] = []
    for idx, s in enumerate(sentences):
        tf = doc_tfs[idx]
        dl = doc_lens[idx]
        score = 0.0
        if q_weights and dl > 0:
            for term, qw in q_weights.items():
                f = tf.get(term, 0)
                if f == 0:
                    continue
                n_qi = df.get(term, 0)
                idf = math.log((n_docs - n_qi + 0.5) / (n_qi + 0.5) + 1.0)
                denom = f + k1 * (1.0 - b + b * dl / avgdl)
                score += qw * idf * (f * (k1 + 1.0)) / denom
        if _FACT_SIGNAL_RE.search(s.text):
            score += 0.15
        scores.append(score)
    return scores


def _bridge_single_gaps(kept: set[int]) -> set[int]:
    """LlamaIndex _fill_in_nodes: if i and i+2 are kept, unconditionally bridge i+1."""
    if len(kept) < 2:
        return kept
    ordered = sorted(kept)
    bridged = set(ordered)
    for a, b in zip(ordered, ordered[1:]):
        if b - a == 2:
            bridged.add(a + 1)
    return bridged


def _render_kept_sentences(
    original: str,
    sentences: list[SentenceSpan],
    kept: set[int],
    a_intervals: list[tuple[int, int]] | tuple[tuple[int, int], ...] = (),
) -> tuple[str, tuple[str, ...]]:
    """Assemble kept sentences as exact contiguous substrings separated by `[...]`."""
    if not kept or len(kept) >= len(sentences):
        return original, (original,)

    ordered = sorted(kept)
    runs: list[tuple[int, int]] = []
    run_s = ordered[0]
    run_e = ordered[0]
    for idx in ordered[1:]:
        if idx == run_e + 1:
            run_e = idx
        else:
            runs.append((run_s, run_e))
            run_s = idx
            run_e = idx
    runs.append((run_s, run_e))

    char_runs: list[list[int]] = [
        [sentences[s_i].start, sentences[e_i].end] for s_i, e_i in runs
    ]
    for lo, hi in a_intervals:
        if hi <= lo:
            continue
        for cr in char_runs:
            if min(cr[1], hi) > max(cr[0], lo):
                cr[0] = min(cr[0], lo)
                cr[1] = max(cr[1], hi)
                break

    merged_runs: list[tuple[int, int]] = []
    for cs, ce in sorted(char_runs):
        if merged_runs and cs <= merged_runs[-1][1]:
            merged_runs[-1] = (merged_runs[-1][0], max(ce, merged_runs[-1][1]))
        else:
            merged_runs.append((cs, ce))

    if len(merged_runs) == 1 and merged_runs[0][0] == 0 and merged_runs[0][1] == len(original):
        return original, (original,)

    segments: list[str] = []
    parts: list[str] = []
    for r_idx, (char_start, char_end) in enumerate(merged_runs):
        seg = original[char_start:char_end]
        segments.append(seg)
        if r_idx > 0:
            prev_end = merged_runs[r_idx - 1][1]
            between = original[prev_end:char_start]
            if "\n" in between:
                parts.append(f"\n{ELLIPSIS_MARKER}\n")
            else:
                parts.append(f" {ELLIPSIS_MARKER} ")
        parts.append(seg)

    prefix = f"{ELLIPSIS_MARKER} " if merged_runs[0][0] > sentences[0].start else ""
    suffix = f" {ELLIPSIS_MARKER}" if merged_runs[-1][1] < sentences[-1].end else ""
    rendered = prefix + "".join(parts) + suffix
    return rendered, tuple(segments)


def prune_assistant_text(
    text: str,
    *,
    question: str = "",
    same_turn_user_text: str = "",
    next_user_text: str | None = None,
    a_intervals: list[tuple[int, int]] | tuple[tuple[int, int], ...] = (),
    target_ratio: float = 0.40,
    min_assistant_tokens: int = SHORT_ASSISTANT_LIMIT,
    max_target_tokens: int | None = None,
    min_savings_ratio: float = 0.15,
    temporal_window: int = 1,
    count_tokens: Callable[[str], int] = default_count_tokens,
) -> PruneResult:
    """Prune a long assistant reply using RAAP-v1 sentence-level surgical scalpel.

    Hard anchors (never pruned):
    - First sentence (idx 0) and last sentence (idx n-1)
    - Every sentence intersecting any interval in `a_intervals`
    - Last 2 sentences (idx n-2, n-1) when `is_short_user_reply(next_user_text)`
    - [NEW in RAAP-v1] Every sentence matching `is_temporal_anchor_sentence(s.text)`,
      expanded by +/-`temporal_window` (default +/-1 sentence context window).
    """
    orig_tokens = count_tokens(text)
    if orig_tokens <= min_assistant_tokens:
        return PruneResult(
            text=text,
            pruned=False,
            orig_tokens=orig_tokens,
            new_tokens=orig_tokens,
            kept_indices=(),
            total_sentences=0,
            segments=(text,),
            anchor_indices=(),
            core_indices=(),
            temporal_anchor_indices=(),
        )

    sentences = split_sentences(text)
    n = len(sentences)
    if n <= 3:
        t_idx = tuple(s.idx for s in sentences if is_temporal_anchor_sentence(s.text))
        return PruneResult(
            text=text,
            pruned=False,
            orig_tokens=orig_tokens,
            new_tokens=orig_tokens,
            kept_indices=tuple(range(n)),
            total_sentences=n,
            segments=(text,),
            anchor_indices=tuple(range(n)),
            core_indices=(),
            temporal_anchor_indices=t_idx,
        )

    # 1. Hard anchors
    anchors: set[int] = {0, n - 1}
    if is_short_user_reply(next_user_text) and n >= 2:
        anchors.add(n - 2)
        anchors.add(n - 1)

    a_hit_indices: set[int] = set()
    for lo, hi in a_intervals:
        if hi <= lo:
            continue
        for s in sentences:
            if min(s.end, hi) > max(s.start, lo):
                a_hit_indices.add(s.idx)
    anchors.update(a_hit_indices)

    # 1b. RAAP-v1 bilingual temporal/date anchor whitelist (+ +/-1 context window)
    temporal_anchors: set[int] = set()
    for s in sentences:
        if is_temporal_anchor_sentence(s.text):
            temporal_anchors.add(s.idx)
            anchors.add(s.idx)
            for delta in range(1, temporal_window + 1):
                if s.idx - delta >= 0:
                    anchors.add(s.idx - delta)
                if s.idx + delta < n:
                    anchors.add(s.idx + delta)

    # 2. BM25 relevance scoring
    scores = _bm25_sentence_scores(sentences, question, same_turn_user_text)
    total_chars = max(1, sum(len(s.text) for s in sentences))
    tok_per_char = orig_tokens / total_chars
    sent_tokens = [max(1, int(round(len(s.text) * tok_per_char))) for s in sentences]

    target_tok = max(min_assistant_tokens, int(orig_tokens * target_ratio))
    if max_target_tokens is not None:
        target_tok = min(target_tok, max(min_assistant_tokens, max_target_tokens))

    kept: set[int] = set(anchors)
    kept = _bridge_single_gaps(kept)
    cur_tokens = sum(sent_tokens[i] for i in kept)

    # 3. Greedily add highest-scoring non-anchor sentences with +/-1 safety window
    core_selected: set[int] = set()
    if target_ratio > 0.0 and cur_tokens < target_tok:
        ranked = sorted(
            (i for i in range(n) if i not in kept),
            key=lambda i: (scores[i], -abs(i - n // 2)),
            reverse=True,
        )
        for cand in ranked:
            if scores[cand] <= 0.0 and len(core_selected) >= 1:
                break
            trial = set(kept)
            trial.add(cand)
            if cand - 1 >= 0:
                trial.add(cand - 1)
            if cand + 1 < n:
                trial.add(cand + 1)
            trial = _bridge_single_gaps(trial)
            trial_tokens = sum(sent_tokens[i] for i in trial)
            if trial_tokens <= target_tok or (
                not core_selected and scores[cand] > 0.15 and trial_tokens <= int(orig_tokens * 0.80)
            ):
                kept = trial
                core_selected.add(cand)
                cur_tokens = trial_tokens
            if cur_tokens >= target_tok:
                break

    # 4. Final bridge check & render
    kept = _bridge_single_gaps(kept)
    if len(kept) >= n:
        return PruneResult(
            text=text,
            pruned=False,
            orig_tokens=orig_tokens,
            new_tokens=orig_tokens,
            kept_indices=tuple(range(n)),
            total_sentences=n,
            segments=(text,),
            anchor_indices=tuple(sorted(anchors)),
            core_indices=tuple(sorted(core_selected)),
            temporal_anchor_indices=tuple(sorted(temporal_anchors)),
        )

    rendered, segments = _render_kept_sentences(text, sentences, kept, a_intervals=a_intervals)
    new_tokens = count_tokens(rendered)

    if new_tokens >= orig_tokens or (orig_tokens - new_tokens) < orig_tokens * min_savings_ratio:
        return PruneResult(
            text=text,
            pruned=False,
            orig_tokens=orig_tokens,
            new_tokens=orig_tokens,
            kept_indices=tuple(range(n)),
            total_sentences=n,
            segments=(text,),
            anchor_indices=tuple(sorted(anchors)),
            core_indices=tuple(sorted(core_selected)),
            temporal_anchor_indices=tuple(sorted(temporal_anchors)),
        )

    return PruneResult(
        text=rendered,
        pruned=True,
        orig_tokens=orig_tokens,
        new_tokens=new_tokens,
        kept_indices=tuple(sorted(kept)),
        total_sentences=n,
        segments=segments,
        anchor_indices=tuple(sorted(anchors)),
        core_indices=tuple(sorted(core_selected)),
        temporal_anchor_indices=tuple(sorted(temporal_anchors)),
    )


def verify_pruned_assistant(
    original: str,
    result: PruneResult,
    a_intervals: list[tuple[int, int]] | tuple[tuple[int, int], ...] = (),
) -> tuple[bool, str]:
    """Strict verification for a single pruned assistant reply:
    1. Every kept segment is an exact substring of `original` in strictly increasing order.
    2. Every original A interval `original[lo:hi]` is verbatim present in `result.text`.
    3. Every temporal anchor sentence detected in `original` (when sentences were split) is verbatim present.
    """
    cursor = 0
    for seg in result.segments:
        pos = original.find(seg, cursor)
        if pos < 0:
            return False, f"segment_not_exact_substring_at_cursor={cursor}"
        cursor = pos + len(seg)

    for lo, hi in a_intervals:
        if hi <= lo:
            continue
        piece = original[lo:hi]
        if piece not in result.text:
            return False, f"lost_a_interval=({lo},{hi})"

    if result.temporal_anchor_indices and result.total_sentences > 0:
        sents = split_sentences(original)
        for tidx in result.temporal_anchor_indices:
            if sents[tidx].text not in result.text:
                return False, f"lost_temporal_anchor_sent={tidx}"

    return True, "ok"


def _sort_role_keys(
    keys: set[tuple[int, str]] | list[tuple[int, str]],
    turns_by_id: dict[int, dict],
) -> list[tuple[int, str]]:
    """Sort (turn_id, role) keys in exact BEAM-100K B-layer chronological order."""
    return sorted(
        set(keys),
        key=lambda k: (
            datetime.fromisoformat(turns_by_id[k[0]]["time"]),
            turns_by_id[k[0]]["position"],
            turns_by_id[k[0]][k[1] + "_index"],
            k[0],
        ),
    )


def format_b_memory(
    role_texts: dict[tuple[int, str], str],
    turns_by_id: dict[int, dict],
    contract: str,
    *,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
) -> str:
    """Format (turn_id, role) -> text into canonical B-layer memory packet."""
    ordered = _sort_role_keys(role_texts.keys(), turns_by_id)
    parts: list[str] = []
    for n, role in ordered:
        row = turns_by_id[n]
        label = user_label if role == "user" else assistant_label
        parts.append(f'[{row["time"]}] {label}{role_texts[(n, role)]}')
    return "【相关记忆】\n" + "\n\n".join(parts) + "\n\n" + contract


def pack_raap_v1(
    *,
    orig_memory_text: str,
    orig_memory_tokens: int,
    b_same_as_a: bool,
    question: str,
    turns_by_id: dict[int, dict],
    a_source_spans: dict[tuple[int, str], list[tuple[int, int]]],
    contract: str,
    budget: int = TOKEN_LIMIT,
    user_label: str = "用户：",
    assistant_label: str = "助手：",
    count_tokens: Callable[[str], int] = default_count_tokens,
    ratio_schedule: tuple[tuple[float, int], ...] = (
        (0.40, 1),
        (0.25, 1),
        (0.12, 1),
        (0.0, 1),
        (0.0, 0),  # graceful fallback: keep exact temporal anchor sentences without +/-1 window before Phase B
    ),
) -> dict:
    """End-to-end RAAP-v1 adaptive packing for one case."""
    # Rule 1: Adaptive trigger - zero perturbation for non-overflow cases
    if not b_same_as_a and orig_memory_tokens <= budget:
        return {
            "status": "skipped_fit",
            "rescued": False,
            "changed": False,
            "memory_text": orig_memory_text,
            "memory_tokens": orig_memory_tokens,
            "role_texts": {},
            "prune_results": {},
            "assistant_orig_tokens": 0,
            "assistant_new_tokens": 0,
            "ratio_used": None,
            "temporal_anchors_kept": 0,
            "verified": True,
            "verify_reason": "skipped_fit",
        }

    all_keys = set(a_source_spans.keys())
    if not all_keys:
        return {
            "status": "empty_spans",
            "rescued": False,
            "changed": False,
            "memory_text": orig_memory_text,
            "memory_tokens": orig_memory_tokens,
            "role_texts": {},
            "prune_results": {},
            "assistant_orig_tokens": 0,
            "assistant_new_tokens": 0,
            "ratio_used": None,
            "temporal_anchors_kept": 0,
            "verified": True,
            "verify_reason": "empty_spans",
        }

    def _build_pruned_roles(
        target_ratio: float,
        temporal_window: int,
    ) -> tuple[dict[tuple[int, str], str], dict[tuple[int, str], PruneResult]]:
        role_texts: dict[tuple[int, str], str] = {}
        prune_results: dict[tuple[int, str], PruneResult] = {}
        for n, role in all_keys:
            row = turns_by_id[n]
            if role == "user":
                role_texts[(n, role)] = row["user"]
            else:
                next_turn = turns_by_id.get(n + 1)
                next_user = (
                    next_turn["user"]
                    if (next_turn is not None and next_turn.get("session") == row.get("session"))
                    else None
                )
                pr = prune_assistant_text(
                    row["assistant"],
                    question=question,
                    same_turn_user_text=row["user"],
                    next_user_text=next_user,
                    a_intervals=a_source_spans.get((n, "assistant"), ()),
                    target_ratio=target_ratio,
                    min_assistant_tokens=SHORT_ASSISTANT_LIMIT,
                    min_savings_ratio=0.10 if target_ratio <= 0.15 else 0.15,
                    temporal_window=temporal_window,
                    count_tokens=count_tokens,
                )
                role_texts[(n, role)] = pr.text
                prune_results[(n, role)] = pr
        return role_texts, prune_results

    # Phase A: Full-pruned B-format rescue across adaptive (ratio, temporal_window) schedule
    best_candidate = None
    for ratio, tw in ratio_schedule:
        role_texts, prune_results = _build_pruned_roles(ratio, tw)
        mem = format_b_memory(role_texts, turns_by_id, contract, user_label=user_label, assistant_label=assistant_label)
        toks = count_tokens(mem)
        if toks <= budget:
            best_candidate = (f"{ratio}:w{tw}", role_texts, prune_results, mem, toks)
            break

    if best_candidate is not None:
        ratio_tag, role_texts, prune_results, mem, toks = best_candidate
        ok, reason = verify_full_packet(
            memory_text=mem,
            memory_tokens=toks,
            budget=budget,
            turns_by_id=turns_by_id,
            a_source_spans=a_source_spans,
            role_texts=role_texts,
            prune_results=prune_results,
        )
        if ok:
            asst_orig = sum(pr.orig_tokens for pr in prune_results.values())
            asst_new = sum(pr.new_tokens for pr in prune_results.values())
            t_kept = sum(len(pr.temporal_anchor_indices) for pr in prune_results.values())
            return {
                "status": "rescued_full",
                "rescued": True,
                "changed": True,
                "memory_text": mem,
                "memory_tokens": toks,
                "role_texts": role_texts,
                "prune_results": prune_results,
                "assistant_orig_tokens": asst_orig,
                "assistant_new_tokens": asst_new,
                "ratio_used": ratio_tag,
                "temporal_anchors_kept": t_kept,
                "verified": True,
                "verify_reason": "ok",
            }

    # Phase B: Post-pruning progressive packing (100% verbatim users + minimal A-slice assistants,
    # then greedily upgrade assistants to temporal-protected pruned-anchor versions)
    role_texts_anchor, prune_results_anchor = _build_pruned_roles(0.0, 0)
    asst_minimal: dict[tuple[int, str], str] = {}
    asst_minimal_pr: dict[tuple[int, str], PruneResult] = {}
    for (n, role), ivs in a_source_spans.items():
        if role != "assistant":
            continue
        orig_a = turns_by_id[n]["assistant"]
        orig_t = count_tokens(orig_a)
        merged_ivs = _merge_intervals(ivs)
        segs = tuple(orig_a[lo:hi] for lo, hi in merged_ivs if hi > lo)
        if not segs:
            min_txt = orig_a
            segs = (orig_a,)
        else:
            min_txt = f" {ELLIPSIS_MARKER} ".join(segs)
            if merged_ivs[0][0] > 0:
                min_txt = f"{ELLIPSIS_MARKER} " + min_txt
            if merged_ivs[-1][1] < len(orig_a):
                min_txt = min_txt + f" {ELLIPSIS_MARKER}"
        min_t = count_tokens(min_txt)
        if min_t >= orig_t:
            min_txt = orig_a
            segs = (orig_a,)
            min_t = orig_t
        asst_minimal[(n, role)] = min_txt
        asst_minimal_pr[(n, role)] = PruneResult(
            text=min_txt,
            pruned=(min_txt != orig_a),
            orig_tokens=orig_t,
            new_tokens=min_t,
            kept_indices=(),
            total_sentences=0,
            segments=segs,
            anchor_indices=(),
            core_indices=(),
            temporal_anchor_indices=(),
        )

    cur_roles: dict[tuple[int, str], str] = {}
    cur_prs: dict[tuple[int, str], PruneResult] = {}
    for n, role in all_keys:
        if role == "user":
            cur_roles[(n, role)] = turns_by_id[n]["user"]
        else:
            cur_roles[(n, role)] = asst_minimal[(n, role)]
            cur_prs[(n, role)] = asst_minimal_pr[(n, role)]

    base_mem = format_b_memory(cur_roles, turns_by_id, contract)
    base_toks = count_tokens(base_mem)

    if base_toks <= budget:
        upgrade_cands = []
        for k in asst_minimal:
            pr_up = prune_results_anchor[k]
            delta = pr_up.new_tokens - cur_prs[k].new_tokens
            if delta >= 0 and pr_up.text != cur_roles[k]:
                upgrade_cands.append((delta, k, pr_up))
        upgrade_cands.sort(key=lambda x: x[0])

        for _delta, k, pr_up in upgrade_cands:
            prev_txt = cur_roles[k]
            prev_pr = cur_prs[k]
            cur_roles[k] = pr_up.text
            cur_prs[k] = pr_up
            trial_mem = format_b_memory(cur_roles, turns_by_id, contract)
            trial_toks = count_tokens(trial_mem)
            if trial_toks <= budget:
                base_mem = trial_mem
                base_toks = trial_toks
            else:
                cur_roles[k] = prev_txt
                cur_prs[k] = prev_pr

        ok, reason = verify_full_packet(
            memory_text=base_mem,
            memory_tokens=base_toks,
            budget=budget,
            turns_by_id=turns_by_id,
            a_source_spans=a_source_spans,
            role_texts=cur_roles,
            prune_results=cur_prs,
        )
        if ok:
            asst_orig = sum(pr.orig_tokens for pr in cur_prs.values())
            asst_new = sum(pr.new_tokens for pr in cur_prs.values())
            t_kept = sum(len(pr.temporal_anchor_indices) for pr in cur_prs.values())
            return {
                "status": "rescued_partial_pruned",
                "rescued": True,
                "changed": True,
                "memory_text": base_mem,
                "memory_tokens": base_toks,
                "role_texts": cur_roles,
                "prune_results": cur_prs,
                "assistant_orig_tokens": asst_orig,
                "assistant_new_tokens": asst_new,
                "ratio_used": "phase_b",
                "temporal_anchors_kept": t_kept,
                "verified": True,
                "verify_reason": "ok",
            }

    return {
        "status": "still_overflow_fallback",
        "rescued": False,
        "changed": False,
        "memory_text": orig_memory_text,
        "memory_tokens": orig_memory_tokens,
        "role_texts": {},
        "prune_results": {},
        "assistant_orig_tokens": 0,
        "assistant_new_tokens": 0,
        "ratio_used": None,
        "temporal_anchors_kept": 0,
        "verified": True,
        "verify_reason": "fallback_orig",
    }


def _merge_intervals(intervals: list[tuple[int, int]] | tuple[tuple[int, int], ...]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    ordered = sorted((int(lo), int(hi)) for lo, hi in intervals if hi > lo)
    if not ordered:
        return []
    merged = [ordered[0]]
    for lo, hi in ordered[1:]:
        if lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def verify_full_packet(
    *,
    memory_text: str,
    memory_tokens: int,
    budget: int,
    turns_by_id: dict[int, dict],
    a_source_spans: dict[tuple[int, str], list[tuple[int, int]]],
    role_texts: dict[tuple[int, str], str],
    prune_results: dict[tuple[int, str], PruneResult],
) -> tuple[bool, str]:
    """End-to-end hard verification of RAAP-v1 output packet."""
    if memory_tokens > budget:
        return False, f"budget_exceeded:{memory_tokens}>{budget}"

    for (n, role), txt in role_texts.items():
        if role == "user":
            orig_u = turns_by_id[n]["user"]
            if txt != orig_u or orig_u not in memory_text:
                return False, f"user_not_verbatim:turn={n}"

    for (n, role), pr in prune_results.items():
        orig_a = turns_by_id[n]["assistant"]
        ok, why = verify_pruned_assistant(orig_a, pr, a_source_spans.get((n, role), ()))
        if not ok:
            return False, f"assistant_verify_fail:turn={n}:{why}"
        if pr.text not in memory_text:
            return False, f"assistant_missing_from_memory:turn={n}"

    for (n, role), ivs in a_source_spans.items():
        orig = turns_by_id[n][role]
        for lo, hi in ivs:
            if hi <= lo:
                continue
            if orig[lo:hi] not in memory_text:
                return False, f"a_slice_lost:turn={n},role={role},iv=({lo},{hi})"

    return True, "ok"
