"""Pure-Generic, Zero-Lexicon Temporal Evidence Forest (TEF) + Co-Source Combined-Key Retrieval.

Core architecture (Roadmap Top 2):
1. Strict Authorization / Revocation / Future-Timestamp Gate:
   Filters out any unauthorized, denied, revoked, post-cutoff, or future-timestamp
   (> now) physical records and structured facts BEFORE indexing or bucketing.
2. Co-Source Combined-Key Indexing (同源合键检索):
   Concatenates five-field structured facts (item / text / target / op) with their
   co-source physical raw text ONLY as an auxiliary retrieval key (BM25 + optional
   co-source dense similarity). NEVER delivers summary/fact text as raw quotes —
   every returned candidate is strictly a physical raw block slot/ID.
3. Pre-Truncation Temporal Evidence Forest Bucketing (首检截断前分时段分区保底):
   Partitions authorized visible history uniformly into 4-6 chronological time
   buckets by `session_timestamp`. Before truncation, guarantees Top-2~3 physical
   candidates from every time bucket that has a high-score hit (strictly deduplicated
   by physical source ID; zero digit-protection rules; zero task/domain lexicons).
4. Non-Destructive Merge with Original Fused Order:
   Zero-replacement first (uses free headroom up to protocol cap 60), then only
   replaces low-scoring duplicate-turn tail blocks (strictly protecting the top-K
   prefix and never dropping any unique physical turn).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import re
from typing import Any, Callable, Iterable, Sequence

try:
    import numpy as np
except ImportError:  # pragma: no cover - optional for pure-lexical L0 tests
    np = None  # type: ignore[assignment]


_WORD_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def generic_tokenize(text: str) -> list[str]:
    """Universal, zero-lexicon multilingual tokenizer (ASCII alnum + CJK unigrams/bigrams)."""
    if not text:
        return []
    lower = text.lower()
    tokens: list[str] = _WORD_RE.findall(lower)
    for run in _CJK_RUN_RE.findall(lower):
        if len(run) == 1:
            tokens.append(run)
        else:
            for ch in run:
                tokens.append(ch)
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
    return tokens


def parse_timestamp_ms(ts: Any) -> int:
    """Parse ISO-8601 string, datetime, or numeric epoch into integer UTC milliseconds."""
    if ts is None:
        raise ValueError("Timestamp cannot be None")
    if isinstance(ts, (int, float)):
        val = float(ts)
        # Heuristic: values < 1e11 are seconds, otherwise milliseconds
        return int(round(val * 1000.0)) if abs(val) < 1e11 else int(round(val))
    if isinstance(ts, datetime):
        dt = ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000.0))
    if isinstance(ts, str):
        s = ts.strip()
        if not s:
            raise ValueError("Empty timestamp string")
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000.0))
    raise TypeError(f"Unsupported timestamp type: {type(ts).__name__}")


@dataclass(frozen=True)
class PhysicalRecord:
    """A single physical raw memory chunk/turn."""

    slot: int
    source_id: str
    turn_id: int
    session_id: str
    session_timestamp: str | int | float | datetime
    raw_text: str
    role: str = "user"
    authorized: bool = True
    revoked: bool = False


@dataclass(frozen=True)
class StructuredFact:
    """A five-field structured fact (index-only auxiliary key; NEVER delivered as quote)."""

    fact_id: str
    item: str
    text: str
    target: tuple[str | None, ...] | list[str | None]
    op: tuple[str, ...] | list[str]
    source_ids: tuple[int, ...] | list[int]
    known_at: str | int | float | datetime
    authorized: bool = True
    revoked: bool = False


@dataclass(frozen=True)
class TEFConfig:
    """Pure-generic configuration for TEF + Co-Source Combined-Key retrieval."""

    num_buckets: int = 5
    per_bucket_k: int = 2
    global_rescue_k: int = 6
    max_pool_cap: int = 60
    max_inject: int = 10
    protect_top_k: int = 12
    dense_weight: float = 0.65
    lexical_weight: float = 0.35
    rel_dense_margin: float = 0.10
    abs_dense_floor: float = 0.40
    rel_bm25_ratio: float = 0.45
    abs_bm25_floor: float = 2.0
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    allow_duplicate_tail_replace: bool = True


@dataclass
class CanonicalSource:
    """One deduplicated physical source (turn) with its auxiliary combined-key tokens."""

    turn_id: int
    canonical_slot: int
    source_id: str
    session_id: str
    timestamp_ms: int
    role: str
    raw_text: str
    all_slots: tuple[int, ...]
    fact_ids: tuple[str, ...]
    fact_indices: tuple[int, ...]
    combined_key_tokens: tuple[str, ...]
    raw_tokens: tuple[str, ...]


@dataclass
class CombinedKeyIndex:
    """Authorized, deduplicated physical-source index with auxiliary combined-key BM25."""

    now_ms: int
    cutoff_turn: int | None
    canonical_sources: list[CanonicalSource]
    source_by_turn: dict[int, CanonicalSource]
    record_by_slot: dict[int, PhysicalRecord]
    excluded_record_count: int
    excluded_fact_count: int
    # BM25 structures over combined_key_tokens
    doc_freqs: dict[str, int]
    doc_lens: list[int]
    avg_dl: float
    term_freqs: list[Counter[str]]
    # BM25 structures over raw_tokens (for audit / lexical-rescue attribution)
    raw_doc_freqs: dict[str, int]
    raw_doc_lens: list[int]
    raw_avg_dl: float
    raw_term_freqs: list[Counter[str]]
    tokenizer: Callable[[str], list[str]]


@dataclass
class RescuedCandidate:
    """A physical candidate rescued by TEF bucketing and/or co-source combined-key retrieval."""

    slot: int
    turn_id: int
    source_id: str
    session_id: str
    timestamp_ms: int
    bucket_idx: int
    combined_score: float
    dense_score: float | None
    bm25_combined: float
    bm25_raw: float
    reasons: tuple[str, ...]


@dataclass
class TEFResult:
    """Output of TEF + Co-Source Combined-Key retrieval (strictly physical slots/IDs)."""

    rescued: list[RescuedCandidate]
    num_buckets: int
    bucket_turn_counts: list[int]
    bucket_hit_counts: list[int]
    top1_dense: float | None
    top1_bm25: float
    excluded_record_count: int
    excluded_fact_count: int


@dataclass
class MergeResult:
    """Output of non-destructive merge into baseline fused order."""

    new_base_slots: list[int]
    new_cap: int
    added_slots: list[int]
    added_turns: list[int]
    replaced_slots: list[int]
    changed: bool
    zero_replacement_count: int
    tail_duplicate_replacement_count: int


def filter_authorized(
    records: Sequence[PhysicalRecord],
    facts: Sequence[StructuredFact],
    *,
    now: str | int | float | datetime,
    cutoff_turn: int | None = None,
    denied_source_ids: Iterable[str] | None = None,
    denied_turn_ids: Iterable[int] | None = None,
) -> tuple[list[PhysicalRecord], list[StructuredFact], int, int]:
    """100% hard gate: drop unauthorized, denied, revoked, post-cutoff, or future-timestamp items."""
    now_ms = parse_timestamp_ms(now)
    denied_s = set(denied_source_ids or ())
    denied_t = set(denied_turn_ids or ())

    valid_records: list[PhysicalRecord] = []
    excluded_records = 0
    for rec in records:
        ts_ms = parse_timestamp_ms(rec.session_timestamp)
        if (
            not rec.authorized
            or rec.revoked
            or rec.source_id in denied_s
            or rec.turn_id in denied_t
            or ts_ms > now_ms
            or (cutoff_turn is not None and rec.turn_id > cutoff_turn)
        ):
            excluded_records += 1
            continue
        valid_records.append(rec)

    allowed_turns = {r.turn_id for r in valid_records}
    all_fact_ids = {f.fact_id for f in facts}

    # First pass: strict full-source closure (every referenced source_id must be authorized,
    # non-revoked, <= cutoff_turn, and <= now). Empty source_ids are rejected.
    candidate_facts: list[StructuredFact] = []
    excluded_facts = 0
    for fact in facts:
        ts_ms = parse_timestamp_ms(fact.known_at)
        if (
            not fact.authorized
            or fact.revoked
            or fact.fact_id in denied_s
            or ts_ms > now_ms
        ):
            excluded_facts += 1
            continue
        src_ids = tuple(int(tid) for tid in (fact.source_ids or ()))
        if not src_ids:
            excluded_facts += 1
            continue
        if cutoff_turn is not None and any(tid > cutoff_turn for tid in src_ids):
            excluded_facts += 1
            continue
        if not all(tid in allowed_turns for tid in src_ids):
            excluded_facts += 1
            continue
        candidate_facts.append(fact)

    # Second pass: target-relation closure — invalidate any fact whose referenced target
    # exists in the fact store but was revoked/denied/post-cutoff/future.
    valid_fact_ids = {f.fact_id for f in candidate_facts}
    changed = True
    while changed:
        changed = False
        next_facts: list[StructuredFact] = []
        for fact in candidate_facts:
            targets = [t for t in (fact.target or ()) if t]
            if any((t in all_fact_ids and t not in valid_fact_ids) or (t in denied_s) for t in targets):
                excluded_facts += 1
                valid_fact_ids.discard(fact.fact_id)
                changed = True
                continue
            next_facts.append(fact)
        candidate_facts = next_facts

    valid_facts = candidate_facts
    return valid_records, valid_facts, excluded_records, excluded_facts


def _role_priority(role: str) -> int:
    if role == "user":
        return 0
    if role == "multiple":
        return 1
    return 2


def _build_bm25_stats(token_lists: list[tuple[str, ...]]) -> tuple[dict[str, int], list[int], float, list[Counter[str]]]:
    doc_freqs: dict[str, int] = defaultdict(int)
    doc_lens: list[int] = []
    term_freqs: list[Counter[str]] = []
    for toks in token_lists:
        tf = Counter(toks)
        term_freqs.append(tf)
        doc_lens.append(len(toks))
        for term in tf:
            doc_freqs[term] += 1
    avg_dl = (sum(doc_lens) / len(doc_lens)) if doc_lens else 0.0
    return dict(doc_freqs), doc_lens, avg_dl, term_freqs


def build_combined_key_index(
    records: Sequence[PhysicalRecord],
    facts: Sequence[StructuredFact],
    *,
    now: str | int | float | datetime,
    cutoff_turn: int | None = None,
    denied_source_ids: Iterable[str] | None = None,
    denied_turn_ids: Iterable[int] | None = None,
    tokenizer: Callable[[str], list[str]] | None = None,
) -> CombinedKeyIndex:
    """Build an authorized, deduplicated physical index with auxiliary co-source combined keys.

    Structured facts (item/text/target/op) are concatenated ONLY into `combined_key_tokens`
    for retrieval scoring. They are NEVER stored as deliverable raw text.
    """
    tok_fn = tokenizer or generic_tokenize
    now_ms = parse_timestamp_ms(now)

    valid_records, valid_facts, excl_rec, excl_fact = filter_authorized(
        records,
        facts,
        now=now_ms,
        cutoff_turn=cutoff_turn,
        denied_source_ids=denied_source_ids,
        denied_turn_ids=denied_turn_ids,
    )

    record_by_slot: dict[int, PhysicalRecord] = {r.slot: r for r in valid_records}

    # Map fact_id -> (idx, StructuredFact) among authorized facts so `target` links resolve safely
    fact_by_id: dict[str, StructuredFact] = {f.fact_id: f for f in valid_facts}
    facts_by_turn: dict[int, list[tuple[int, StructuredFact]]] = defaultdict(list)
    for f_idx, fact in enumerate(valid_facts):
        for tid in fact.source_ids:
            facts_by_turn[tid].append((f_idx, fact))

    # Group physical records by physical turn_id (strict physical source deduplication)
    recs_by_turn: dict[int, list[PhysicalRecord]] = defaultdict(list)
    for rec in valid_records:
        recs_by_turn[rec.turn_id].append(rec)

    canonical_sources: list[CanonicalSource] = []
    source_by_turn: dict[int, CanonicalSource] = {}

    for turn_id in sorted(recs_by_turn):
        turn_recs = sorted(recs_by_turn[turn_id], key=lambda r: (_role_priority(r.role), r.slot))
        primary = turn_recs[0]
        ts_ms = parse_timestamp_ms(primary.session_timestamp)

        # Combine raw user/primary chunks for lexical indexing (never concatenating assistant bloat
        # when a user chunk exists, keeping raw key clean and faithful to user statements)
        user_chunks = [r.raw_text for r in turn_recs if r.role in ("user", "multiple")]
        raw_index_text = "\n".join(user_chunks) if user_chunks else primary.raw_text

        # Build auxiliary co-source five-field key text (index-only!)
        fact_parts: list[str] = []
        linked_fact_ids: list[str] = []
        linked_fact_indices: list[int] = []
        for f_idx, fact in facts_by_turn.get(turn_id, ()):
            linked_fact_ids.append(fact.fact_id)
            linked_fact_indices.append(f_idx)
            if fact.item:
                fact_parts.append(fact.item)
            # Resolve authorized target fact items so updates/adds inherit topic labels
            for tgt_id in fact.target:
                if tgt_id and tgt_id in fact_by_id:
                    tgt_item = fact_by_id[tgt_id].item
                    if tgt_item and tgt_item != fact.item:
                        fact_parts.append(tgt_item)
            if fact.op:
                fact_parts.append(" ".join(str(o) for o in fact.op if o))
            if fact.text:
                fact_parts.append(fact.text)

        raw_tokens = tuple(tok_fn(raw_index_text))
        if fact_parts:
            combined_tokens = tuple(tok_fn(raw_index_text + "\n" + "\n".join(fact_parts)))
        else:
            combined_tokens = raw_tokens

        cs = CanonicalSource(
            turn_id=turn_id,
            canonical_slot=primary.slot,
            source_id=primary.source_id,
            session_id=primary.session_id,
            timestamp_ms=ts_ms,
            role=primary.role,
            raw_text=primary.raw_text,
            all_slots=tuple(r.slot for r in turn_recs),
            fact_ids=tuple(linked_fact_ids),
            fact_indices=tuple(linked_fact_indices),
            combined_key_tokens=combined_tokens,
            raw_tokens=raw_tokens,
        )
        canonical_sources.append(cs)
        source_by_turn[turn_id] = cs

    # Sort canonically by (timestamp_ms, turn_id)
    canonical_sources.sort(key=lambda s: (s.timestamp_ms, s.turn_id))

    doc_freqs, doc_lens, avg_dl, term_freqs = _build_bm25_stats(
        [s.combined_key_tokens for s in canonical_sources]
    )
    raw_df, raw_dl, raw_avg_dl, raw_tf = _build_bm25_stats(
        [s.raw_tokens for s in canonical_sources]
    )

    return CombinedKeyIndex(
        now_ms=now_ms,
        cutoff_turn=cutoff_turn,
        canonical_sources=canonical_sources,
        source_by_turn=source_by_turn,
        record_by_slot=record_by_slot,
        excluded_record_count=excl_rec,
        excluded_fact_count=excl_fact,
        doc_freqs=doc_freqs,
        doc_lens=doc_lens,
        avg_dl=avg_dl,
        term_freqs=term_freqs,
        raw_doc_freqs=raw_df,
        raw_doc_lens=raw_dl,
        raw_avg_dl=raw_avg_dl,
        raw_term_freqs=raw_tf,
        tokenizer=tok_fn,
    )


def _bm25_score_all(
    query_tokens: Sequence[str],
    doc_freqs: dict[str, int],
    doc_lens: list[int],
    avg_dl: float,
    term_freqs: list[Counter[str]],
    k1: float,
    b: float,
) -> list[float]:
    n_docs = len(doc_lens)
    if n_docs == 0 or not query_tokens or avg_dl <= 0.0:
        return [0.0] * n_docs
    q_terms = Counter(query_tokens)
    idfs: dict[str, float] = {}
    for term in q_terms:
        df = doc_freqs.get(term, 0)
        if df > 0:
            idfs[term] = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
    if not idfs:
        return [0.0] * n_docs

    scores = [0.0] * n_docs
    for idx in range(n_docs):
        tf_map = term_freqs[idx]
        dl = doc_lens[idx]
        if dl == 0:
            continue
        norm = k1 * (1.0 - b + b * (dl / avg_dl))
        s = 0.0
        for term, idf in idfs.items():
            tf = tf_map.get(term, 0)
            if tf > 0:
                s += idf * (tf * (k1 + 1.0)) / (tf + norm)
        scores[idx] = s
    return scores


def partition_time_buckets(
    canonical_sources: Sequence[CanonicalSource],
    num_buckets: int = 5,
) -> list[list[int]]:
    """Partition authorized canonical source indices uniformly into chronological time buckets.

    Returns a list of non-empty buckets (each bucket is a list of indices into `canonical_sources`).
    - When distinct `session_timestamp` count > `num_buckets`: equal-width time-span bucketing
      across [min_ts, max_ts]. If extreme timestamp skew leaves fewer than min(4, len(U))
      non-empty buckets, falls back to equal-count bucketing over *distinct timestamps* U
      (never over turn count, so recent high-frequency bursts remain isolated in the last bucket).
    - When 1 < distinct timestamps <= `num_buckets`: 1 bucket per distinct `session_timestamp`.
    - When distinct timestamps <= 1: equal-count chronological turn-order bucketing.
    """
    n = len(canonical_sources)
    if n == 0:
        return []
    k = max(1, min(6, int(num_buckets)))

    distinct_ts = sorted({s.timestamp_ms for s in canonical_sources})
    if len(distinct_ts) <= 1:
        b_cnt = min(k, n)
        buckets: list[list[int]] = [[] for _ in range(b_cnt)]
        for idx in range(n):
            b = min(b_cnt - 1, (idx * b_cnt) // n)
            buckets[b].append(idx)
        return [b for b in buckets if b]

    if len(distinct_ts) <= k:
        ts_to_b = {ts: i for i, ts in enumerate(distinct_ts)}
        buckets = [[] for _ in range(len(distinct_ts))]
        for idx, s in enumerate(canonical_sources):
            buckets[ts_to_b[s.timestamp_ms]].append(idx)
        return [b for b in buckets if b]

    # Equal-width time span over [min_ts, max_ts]
    min_ts = distinct_ts[0]
    max_ts = distinct_ts[-1]
    span = float(max_ts - min_ts)
    buckets = [[] for _ in range(k)]
    for idx, s in enumerate(canonical_sources):
        pos = (s.timestamp_ms - min_ts) / span
        b = min(k - 1, int(pos * k))
        buckets[b].append(idx)
    non_empty = [b for b in buckets if b]

    # Guard against extreme outlier skew collapsing most history into 1-2 buckets:
    # fall back to uniform partitioning over distinct timestamps (NOT turn counts!)
    min_desired = min(4, len(distinct_ts))
    if len(non_empty) < min_desired:
        ts_to_b = {ts: min(k - 1, (i * k) // len(distinct_ts)) for i, ts in enumerate(distinct_ts)}
        buckets = [[] for _ in range(k)]
        for idx, s in enumerate(canonical_sources):
            buckets[ts_to_b[s.timestamp_ms]].append(idx)
        non_empty = [b for b in buckets if b]

    return non_empty


def _z_normalize(values: Sequence[float]) -> list[float]:
    n = len(values)
    if n == 0:
        return []
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / n
    std = math.sqrt(var)
    if std <= 1e-12:
        return [0.0] * n
    return [(v - mean) / std for v in values]


def retrieve_tef_candidates(
    index: CombinedKeyIndex,
    query: str,
    *,
    config: TEFConfig | None = None,
    qvec: Any | None = None,
    raw_turn_vectors: dict[int, Any] | None = None,
    summary_fact_vectors: dict[str, Any] | None = None,
    native_slot_vectors: dict[int, Any] | None = None,
) -> TEFResult:
    """Run Co-Source Combined-Key scoring + TEF per-bucket floor retrieval.

    Strictly returns physical raw slots/IDs (never structured fact text).
    """
    cfg = config or TEFConfig()
    sources = index.canonical_sources
    n = len(sources)
    if n == 0:
        return TEFResult(
            rescued=[],
            num_buckets=0,
            bucket_turn_counts=[],
            bucket_hit_counts=[],
            top1_dense=None,
            top1_bm25=0.0,
            excluded_record_count=index.excluded_record_count,
            excluded_fact_count=index.excluded_fact_count,
        )

    # 1. Combined-key BM25 & raw-only BM25
    q_tokens = index.tokenizer(query)
    bm25_comb = _bm25_score_all(
        q_tokens,
        index.doc_freqs,
        index.doc_lens,
        index.avg_dl,
        index.term_freqs,
        cfg.bm25_k1,
        cfg.bm25_b,
    )
    bm25_raw = _bm25_score_all(
        q_tokens,
        index.raw_doc_freqs,
        index.raw_doc_lens,
        index.raw_avg_dl,
        index.raw_term_freqs,
        cfg.bm25_k1,
        cfg.bm25_b,
    )
    top1_bm25 = max(bm25_comb) if bm25_comb else 0.0

    # 2. Optional Co-Source Dense Similarity (max over raw turn vec, co-source summary vecs, native slot vec)
    has_dense = (
        qvec is not None
        and np is not None
        and (raw_turn_vectors is not None or summary_fact_vectors is not None or native_slot_vectors is not None)
    )
    dense_scores: list[float | None] = [None] * n
    top1_dense: float | None = None
    if has_dense:
        qv = np.asarray(qvec, dtype=np.float32)
        d_vals: list[float] = []
        for idx, s in enumerate(sources):
            best = -1e9
            found = False
            if raw_turn_vectors is not None and s.turn_id in raw_turn_vectors:
                sim = float(np.dot(raw_turn_vectors[s.turn_id], qv))
                if sim > best:
                    best = sim
                    found = True
            if summary_fact_vectors is not None:
                for fid in s.fact_ids:
                    if fid in summary_fact_vectors:
                        sim = float(np.dot(summary_fact_vectors[fid], qv))
                        if sim > best:
                            best = sim
                            found = True
            if native_slot_vectors is not None and s.canonical_slot in native_slot_vectors:
                sim = float(np.dot(native_slot_vectors[s.canonical_slot], qv))
                if sim > best:
                    best = sim
                    found = True
            val = best if found else 0.0
            dense_scores[idx] = val
            d_vals.append(val)
        top1_dense = max(d_vals) if d_vals else 0.0
        z_dense = _z_normalize(d_vals)
        z_bm25 = _z_normalize(bm25_comb)
        comb_scores = [
            cfg.dense_weight * zd + cfg.lexical_weight * zb
            for zd, zb in zip(z_dense, z_bm25)
        ]
    else:
        comb_scores = list(bm25_comb)

    # 3. Partition authorized visible history into chronological TEF time buckets
    buckets = partition_time_buckets(sources, num_buckets=cfg.num_buckets)
    idx_to_bucket: dict[int, int] = {}
    for b_idx, members in enumerate(buckets):
        for m in members:
            idx_to_bucket[m] = b_idx

    # High-score hit predicate (purely geometric, zero lexicons)
    def _qualifies(idx: int) -> list[str]:
        reasons: list[str] = []
        d_sc = dense_scores[idx]
        b_sc = bm25_comb[idx]
        r_sc = bm25_raw[idx]
        if has_dense and d_sc is not None and top1_dense is not None:
            if d_sc >= max(cfg.abs_dense_floor, top1_dense - cfg.rel_dense_margin):
                reasons.append("combined_key_dense")
        if top1_bm25 > 0.0 and b_sc >= max(cfg.abs_bm25_floor, top1_bm25 * cfg.rel_bm25_ratio):
            if b_sc > r_sc + 1e-6:
                reasons.append("combined_key_lexical_rescue")
            else:
                reasons.append("lexical_hit")
        return reasons

    selected_reasons: dict[int, list[str]] = defaultdict(list)
    bucket_hit_counts: list[int] = []

    # 4. Per-bucket TEF floor: guarantee Top-per_bucket_k qualifying physical sources per bucket
    for b_idx, members in enumerate(buckets):
        ranked = sorted(members, key=lambda i: (comb_scores[i], bm25_comb[i], -sources[i].turn_id), reverse=True)
        hits_in_bucket = 0
        for idx in ranked:
            rs = _qualifies(idx)
            if not rs:
                continue
            selected_reasons[idx].append(f"tef_bucket_{b_idx}")
            for r in rs:
                if r not in selected_reasons[idx]:
                    selected_reasons[idx].append(r)
            hits_in_bucket += 1
            if hits_in_bucket >= cfg.per_bucket_k:
                break
        bucket_hit_counts.append(hits_in_bucket)

    # 5. Global co-source combined-key top-K rescue (catches colloquial turns rescued by five-field facts)
    global_ranked = sorted(range(n), key=lambda i: (comb_scores[i], bm25_comb[i], -sources[i].turn_id), reverse=True)
    global_added = 0
    for idx in global_ranked:
        if global_added >= cfg.global_rescue_k:
            break
        rs = _qualifies(idx)
        if not rs:
            continue
        if "global_combined_key" not in selected_reasons[idx]:
            selected_reasons[idx].append("global_combined_key")
        for r in rs:
            if r not in selected_reasons[idx]:
                selected_reasons[idx].append(r)
        global_added += 1

    # 6. Order rescued candidates by (TEF bucket round-robin priority, combined_score desc)
    # Strict physical source deduplication is already guaranteed because `sources` has 1 entry per turn_id.
    rescued_list: list[RescuedCandidate] = []
    for idx, rs in selected_reasons.items():
        s = sources[idx]
        rescued_list.append(
            RescuedCandidate(
                slot=s.canonical_slot,
                turn_id=s.turn_id,
                source_id=s.source_id,
                session_id=s.session_id,
                timestamp_ms=s.timestamp_ms,
                bucket_idx=idx_to_bucket[idx],
                combined_score=comb_scores[idx],
                dense_score=dense_scores[idx],
                bm25_combined=bm25_comb[idx],
                bm25_raw=bm25_raw[idx],
                reasons=tuple(rs),
            )
        )
    # Sort: prioritize candidates that carry a TEF bucket guarantee first, then by combined_score desc
    rescued_list.sort(
        key=lambda c: (
            1 if any(r.startswith("tef_bucket_") for r in c.reasons) else 0,
            c.combined_score,
            c.bm25_combined,
            -c.turn_id,
        ),
        reverse=True,
    )

    return TEFResult(
        rescued=rescued_list,
        num_buckets=len(buckets),
        bucket_turn_counts=[len(b) for b in buckets],
        bucket_hit_counts=bucket_hit_counts,
        top1_dense=top1_dense,
        top1_bm25=top1_bm25,
        excluded_record_count=index.excluded_record_count,
        excluded_fact_count=index.excluded_fact_count,
    )


def merge_non_destructive(
    base_slots: Sequence[int],
    reserve: int,
    record_by_slot: dict[int, PhysicalRecord],
    rescued: Sequence[RescuedCandidate],
    *,
    config: TEFConfig | None = None,
) -> MergeResult:
    """Non-destructively merge rescued physical slots into `base_slots`.

    Rules:
    1. Skip any rescued candidate whose physical `turn_id` is ALREADY represented by a
       `user` or `multiple` block in `base_slots` (or whose exact `slot` is in `base_slots`).
    2. Phase 1 (Zero-Replacement): append into free headroom up to `max_pool_cap - reserve`.
    3. Phase 2 (Tail Duplicate-Turn Replacement Only): if still needed and enabled, scan
       from the tail down to `protect_top_k`, replacing ONLY duplicate-turn blocks whose
       `turn_id` is ALREADY represented by an earlier slot in `base_slots` (preferring
       `assistant` duplicates first). NEVER drops a unique physical turn and NEVER touches
       the top `protect_top_k` slots!
    """
    cfg = config or TEFConfig()
    new_base = list(base_slots)
    existing_slots = set(new_base)

    # Turns already represented by a user/multiple physical block in base_slots
    covered_user_turns: set[int] = set()
    for s in new_base:
        rec = record_by_slot.get(s)
        if rec is not None and rec.role in ("user", "multiple"):
            covered_user_turns.add(rec.turn_id)

    # Filter to genuinely new physical candidates (deduplicated by turn_id)
    to_inject: list[RescuedCandidate] = []
    seen_inject_turns: set[int] = set()
    for cand in rescued:
        if cand.slot in existing_slots:
            continue
        if cand.turn_id in covered_user_turns:
            continue
        if cand.turn_id in seen_inject_turns:
            continue
        if cand.slot not in record_by_slot:
            continue
        to_inject.append(cand)
        seen_inject_turns.add(cand.turn_id)
        if len(to_inject) >= cfg.max_inject:
            break

    if not to_inject:
        return MergeResult(
            new_base_slots=new_base,
            new_cap=len(new_base) + reserve,
            added_slots=[],
            added_turns=[],
            replaced_slots=[],
            changed=False,
            zero_replacement_count=0,
            tail_duplicate_replacement_count=0,
        )

    max_base_len = max(len(new_base), cfg.max_pool_cap - reserve)
    free_headroom = max(0, max_base_len - len(new_base))

    added_slots: list[int] = []
    added_turns: list[int] = []
    replaced_slots: list[int] = []
    zero_repl = 0
    tail_repl = 0

    # Phase 1: Zero-replacement append into free headroom
    idx_ptr = 0
    while idx_ptr < len(to_inject) and zero_repl < free_headroom:
        cand = to_inject[idx_ptr]
        new_base.append(cand.slot)
        existing_slots.add(cand.slot)
        added_slots.append(cand.slot)
        added_turns.append(cand.turn_id)
        zero_repl += 1
        idx_ptr += 1

    # Phase 2: Replace ONLY duplicate-turn tail blocks (strictly beyond protect_top_k)
    if idx_ptr < len(to_inject) and cfg.allow_duplicate_tail_replace:
        # Count occurrences of each turn_id in original base_slots
        turn_counts: Counter[int] = Counter()
        for s in new_base[: len(base_slots)]:
            rec = record_by_slot.get(s)
            if rec is not None:
                turn_counts[rec.turn_id] += 1

        # Build candidate victim indices from tail down to protect_top_k:
        # pass 0 = duplicate-turn assistant blocks, pass 1 = duplicate-turn non-assistant blocks
        victim_indices: list[int] = []
        start_tail = len(base_slots) - 1
        min_idx = max(0, cfg.protect_top_k)
        for want_assistant in (True, False):
            for pos in range(start_tail, min_idx - 1, -1):
                s = new_base[pos]
                rec = record_by_slot.get(s)
                if rec is None:
                    continue
                is_asst = rec.role not in ("user", "multiple")
                if is_asst != want_assistant:
                    continue
                if turn_counts[rec.turn_id] > 1:
                    victim_indices.append(pos)

        # Apply replacements while maintaining turn_counts >= 1 (never drop a unique turn!)
        to_remove_positions: set[int] = set()
        for pos in victim_indices:
            if idx_ptr >= len(to_inject):
                break
            s = new_base[pos]
            rec = record_by_slot[s]
            if turn_counts[rec.turn_id] <= 1:
                continue
            turn_counts[rec.turn_id] -= 1
            to_remove_positions.add(pos)
            replaced_slots.append(s)

            cand = to_inject[idx_ptr]
            added_slots.append(cand.slot)
            added_turns.append(cand.turn_id)
            tail_repl += 1
            idx_ptr += 1

        if to_remove_positions:
            kept = [s for i, s in enumerate(new_base) if i not in to_remove_positions]
            # Append the newly rescued slots that replaced the duplicate tail blocks
            kept.extend(added_slots[zero_repl:])
            new_base = kept

    new_cap = len(new_base) + reserve
    assert new_cap <= cfg.max_pool_cap, f"Protocol cap violated: {new_cap} > {cfg.max_pool_cap}"
    assert len(new_base) == len(set(new_base)), "Duplicate slots in merged base_slots"

    return MergeResult(
        new_base_slots=new_base,
        new_cap=new_cap,
        added_slots=added_slots,
        added_turns=added_turns,
        replaced_slots=replaced_slots,
        changed=bool(added_slots),
        zero_replacement_count=zero_repl,
        tail_duplicate_replacement_count=tail_repl,
    )
