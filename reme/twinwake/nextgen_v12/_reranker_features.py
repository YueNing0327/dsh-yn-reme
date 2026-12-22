#!/usr/bin/env python3
"""Internal 46-dim OOD feature extraction and candidate helpers for NextGen V12 Joint Reranker."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import math
import numbers
import re
import sys
from types import MappingProxyType
from typing import Any, Sequence

try:
    import numpy as np  # type: ignore[import-not-found]

    _HAS_NUMPY = True
except ImportError:
    np = None  # type: ignore[assignment]
    _HAS_NUMPY = False

_ZERO_THRESH_LGBM = 1.0000000180025095e-35
_TRUSTED_TOK_SENTINEL = object()
_SMOOTH_VAR_EPS = 1e-6
_FUSION_SMOOTH_EPS = 1e-4

Z_CLIP_LO = -6.0
Z_CLIP_HI = 6.0


def parse_ascii_int_id(val: Any) -> int:
    """Strict zero-dependency ASCII decimal integer ID parser with 18-digit length cap.

    Accepts non-bool integers (including NumPy integer scalars via `numbers.Integral`) within
    18 decimal digits or ASCII digit strings (`s.isascii() and s.isdigit() and len(s) <= 18`).
    Rejects booleans, floats, negative numbers, superscripts, full-width digits, and >18-digit strings.
    """
    if isinstance(val, bool):
        raise ValueError(f"[ID] Boolean is not a valid integer ID: {val!r}")
    if isinstance(val, numbers.Integral):
        iv = int(val)
        if iv < 0 or len(str(iv)) > 18:
            raise ValueError(f"[ID] Integer ID out of allowed 18-digit non-negative range: {val!r}")
        return iv
    if isinstance(val, str):
        s = val.strip()
        if s and s.isascii() and s.isdigit() and len(s) <= 18:
            return int(s)
        raise ValueError(f"[ID] Invalid ASCII integer ID string: {val!r}")
    raise ValueError(f"[ID] Unsupported ID type {type(val).__name__}: {val!r}")


def _is_trusted_tok_cache(obj: Any) -> bool:
    """Return True iff `obj` is an authentic empty-slot WeakKeyDictionary TrustedTokCache."""
    if obj is None:
        return False
    candidates = (
        f"{__package__}.multipath_recall" if __package__ else "multipath_recall",
        "reme.twinwake.nextgen_v12.multipath_recall",
        "multipath_recall",
    )
    for mod_name in candidates:
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        fn = getattr(mod, "is_trusted_tok_cache", None)
        if callable(fn) and fn(obj):
            return True
    return False


# ---------------------------------------------------------------------------
# General-purpose bilingual lexical & structural regexes (no dataset wordlists)
# ---------------------------------------------------------------------------
_RUN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_SENT_SPLIT_RE = re.compile(r"(?:[.!?。！？\n]+)\s*")
_NUM_RE = re.compile(r"\b\d{1,12}(?:[.,:/-]\d{1,12})*\b")
_CAP_ENTITY_RE = re.compile(r"\b[A-Z][a-zA-Z0-9_-]{1,}\b")

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "if",
        "then",
        "else",
        "when",
        "where",
        "why",
        "how",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "is",
        "am",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "will",
        "would",
        "shall",
        "should",
        "can",
        "could",
        "may",
        "might",
        "must",
        "to",
        "of",
        "in",
        "on",
        "at",
        "by",
        "for",
        "with",
        "about",
        "against",
        "between",
        "into",
        "through",
        "during",
        "before",
        "after",
        "above",
        "below",
        "from",
        "up",
        "down",
        "out",
        "off",
        "over",
        "under",
        "again",
        "further",
        "once",
        "here",
        "there",
        "all",
        "any",
        "both",
        "each",
        "few",
        "more",
        "most",
        "other",
        "some",
        "such",
        "no",
        "nor",
        "not",
        "only",
        "own",
        "same",
        "so",
        "than",
        "too",
        "very",
        "s",
        "t",
        "just",
        "don",
        "now",
        "i",
        "me",
        "my",
        "myself",
        "we",
        "our",
        "ours",
        "you",
        "your",
        "yours",
        "he",
        "him",
        "his",
        "she",
        "her",
        "hers",
        "it",
        "its",
        "they",
        "them",
        "their",
        "this",
        "that",
        "these",
        "those",
        "as",
        "until",
        "while",
        "also",
        "tell",
        "please",
    },
)

_CJK_STOPWORDS = frozenset(
    {
        "的",
        "了",
        "是",
        "在",
        "我",
        "你",
        "他",
        "她",
        "它",
        "们",
        "这",
        "那",
        "和",
        "与",
        "或",
        "也",
        "都",
        "就",
        "很",
        "吗",
        "呢",
        "吧",
        "啊",
        "哦",
        "嗯",
    },
)

# ---------------------------------------------------------------------------
# Feature Schemas (46-dim OOD LambdaRank: no corpus vocab, no raw absolute scores)
# ---------------------------------------------------------------------------
FEATURE_NAMES_V1: tuple[str, ...] = (
    "dense_z",
    "dense_minmax",
    "dense_top1_gap_z",
    "dense_rr",
    "dense_in_top10",
    "dense_in_top30",
    "bm25f_z",
    "bm25f_minmax",
    "bm25f_top1_gap_z",
    "bm25f_rr",
    "bm25f_in_top10",
    "bm25f_missing",
    "both_hit",
    "dense_only_z",
    "bm25f_only_z",
    "channel_disagree",
    "rrf60_norm",
    "fixed_fusion_z",
    "dense_peak_med",
    "dense_peak_top5",
    "bm25f_peak_med",
    "bm25f_peak_top5",
    "q_content_cov",
    "q_idf_cov",
    "max_sent_cov",
    "min_span_prox",
    "num_year_hit_rate",
    "cap_entity_hit_rate",
    "user_vs_asst_hit_ratio",
    "len_ratio_pool",
    "user_len_share",
    "rel_pos_in_chat",
    "same_sess_high_cnt",
    "same_sess_rank_in_sess",
)

FEATURE_NAMES_V2_CORE_ADD: tuple[str, ...] = (
    "graph_2hop_act",
    "bridge_entity_count",
    "temporal_kernel_score",
    "session_agg_score",
    "channel_hit_count",
)

FEATURE_NAMES_V2_CORE: tuple[str, ...] = FEATURE_NAMES_V1 + FEATURE_NAMES_V2_CORE_ADD

FEATURE_NAMES_V3_ETEMP: tuple[str, ...] = (
    "entity_temporal_span",
    "is_entity_latest_mention",
    "seed_to_cand_time_contrast",
)

FEATURE_NAMES_V3_DBSF: tuple[str, ...] = (
    "dense_dbsf",
    "bm25f_dbsf",
    "dbsf_fusion_z",
    "sa_rrf_norm",
)

FEATURE_NAMES_V3_FULL: tuple[str, ...] = FEATURE_NAMES_V2_CORE + FEATURE_NAMES_V3_ETEMP + FEATURE_NAMES_V3_DBSF

_FULL_FEAT_INDEX: dict[str, int] = {name: i for i, name in enumerate(FEATURE_NAMES_V3_FULL)}


def _safe_str(val: Any) -> str:
    if val is None:
        return ""
    return str(val)


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError, OverflowError):
        return default


def compute_turn_content_fingerprint(turn_id: int, user_text: str, asst_text: str) -> str:
    """Deterministic length-prefixed SHA-256 content fingerprint binding turn_id + visible text."""
    tid = parse_ascii_int_id(turn_id)
    u_b = user_text.encode("utf-8")
    a_b = asst_text.encode("utf-8")
    h = hashlib.sha256()
    h.update(f"tid={tid};u={len(u_b)};a={len(a_b)};".encode("ascii"))
    h.update(u_b)
    h.update(b"\x00")
    h.update(a_b)
    return h.hexdigest()


def _clip(v: float, lo: float, hi: float) -> float:
    if not math.isfinite(v):
        return lo
    if v <= lo:
        return lo
    if v >= hi:
        return hi
    return v


def tokenize_lexical(text: Any) -> list[str]:
    """Bilingual contiguous-run tokenizer (EN alphanumeric + within-run CJK unigrams & bigrams)."""
    s = _safe_str(text)
    if not s:
        return []
    tokens: list[str] = []
    for run in _RUN_RE.findall(s.lower()):
        if "\u4e00" <= run[0] <= "\u9fff":
            for ch in run:
                tokens.append(ch)
            for k in range(len(run) - 1):
                tokens.append(run[k : k + 2])
        else:
            tokens.append(run)
    return tokens


def _extract_query_content_tokens(query: Any) -> set[str]:
    """Extract content tokens preserving both English words and CJK bigrams/unigrams."""
    s = _safe_str(query)
    if not s:
        return set()
    ctoks: set[str] = set()
    fallback: set[str] = set()
    for run in _RUN_RE.findall(s.lower()):
        if "\u4e00" <= run[0] <= "\u9fff":
            if len(run) >= 2:
                for k in range(len(run) - 1):
                    bg = run[k : k + 2]
                    ctoks.add(bg)
                    fallback.add(bg)
            else:
                if run not in _CJK_STOPWORDS:
                    ctoks.add(run)
                fallback.add(run)
        else:
            fallback.add(run)
            if (len(run) >= 2 and run not in _STOPWORDS) or run.isdigit():
                ctoks.add(run)
    return ctoks if ctoks else fallback


def _sigmoid(z: float) -> float:
    if not math.isfinite(z):
        return 0.5
    if z >= 0.0:
        ez = math.exp(-min(z, 60.0))
        return 1.0 / (1.0 + ez)
    ez = math.exp(max(z, -60.0))
    return ez / (1.0 + ez)


def get_zero_split_features(model: Any) -> frozenset[str]:
    """Identify all features with 0 splits across all trees in `model`."""
    feats = list(model.features)
    counts = [0] * len(feats)
    for tree in model.trees:
        for node in tree:
            if len(node) > 1:
                counts[int(node[0])] += 1
    return frozenset(feats[i] for i, c in enumerate(counts) if c == 0)


def argpartition_topk_order(scores: Any, tids: Sequence[int], top_k: int) -> list[int]:
    """Select Top-K indices with exact deterministic `(-score, +tid)` tie-breaking."""
    n = len(scores)
    if n == 0 or top_k <= 0:
        return []
    k = min(top_k, n)
    if _HAS_NUMPY and isinstance(scores, np.ndarray) and n > 256 and k < n:
        cutoff = float(np.partition(scores, -k)[-k])
        if math.isfinite(cutoff):
            cand_idx = np.flatnonzero(scores >= cutoff).tolist()
            if len(cand_idx) >= k:
                cand_idx.sort(key=lambda i: (-float(scores[i]), int(tids[i])))
                return cand_idx[:k]
    order = list(range(n))
    order.sort(key=lambda i: (-float(scores[i]), int(tids[i])))
    return order[:k]


# ---------------------------------------------------------------------------
# Feature Helpers (frexp/ldexp exact power-of-two scaling + smooth damping)
# ---------------------------------------------------------------------------


def _median_sorted(vals: Sequence[float]) -> float:
    n = len(vals)
    if n == 0:
        return 0.0
    m = n >> 1
    if n & 1:
        return vals[m]
    return 0.5 * (vals[m - 1] + vals[m])


def _extract_cap_entities(query: Any) -> set[str]:
    out: set[str] = set()
    q = _safe_str(query)
    for m in _CAP_ENTITY_RE.finditer(q):
        tok = m.group(0)
        if m.start() == 0 and not tok.isupper():
            continue
        low = tok.lower()
        if low not in _STOPWORDS:
            out.add(low)
    return out


def _min_span_proximity(doc_toks: Sequence[str], target_set: set[str]) -> float:
    positions: list[tuple[int, str]] = []
    seen: set[str] = set()
    for pos, tok in enumerate(doc_toks):
        if tok in target_set:
            positions.append((pos, tok))
            seen.add(tok)
    k = len(seen)
    if k == 0:
        return 0.0
    if k == 1:
        return 0.25
    counts: dict[str, int] = {}
    formed = 0
    left = 0
    best_span = 10**9
    for r_pos, r_tok in positions:
        c = counts.get(r_tok, 0)
        if c == 0:
            formed += 1
        counts[r_tok] = c + 1
        while formed == k:
            l_pos, l_tok = positions[left]
            span = r_pos - l_pos + 1
            best_span = min(best_span, span)
            c_l = counts[l_tok] - 1
            if c_l == 0:
                del counts[l_tok]
                formed -= 1
            else:
                counts[l_tok] = c_l
            left += 1
    if best_span <= 0 or best_span >= 10**8:
        return 0.0
    return k / float(best_span)


def _max_sentence_idf_cov(
    user_text: str,
    asst_text: str,
    q_idf_map: dict[str, float],
    q_idf_sum: float,
    user_has_hit: bool,
    asst_has_hit: bool,
) -> float:
    if q_idf_sum <= 0.0:
        return 0.0
    best = 0.0
    parts: list[str] = []
    if user_has_hit and user_text:
        parts.append(user_text)
    if asst_has_hit and asst_text:
        parts.append(asst_text[:800])
    for part in parts:
        for sent in _SENT_SPLIT_RE.split(part):
            if len(sent) < 2:
                continue
            hit_sum = 0.0
            seen: set[str] = set()
            for t in tokenize_lexical(sent):
                if t in q_idf_map and t not in seen:
                    seen.add(t)
                    hit_sum += q_idf_map[t]
            if hit_sum > best:
                best = hit_sum
                if best >= q_idf_sum - 1e-9:
                    return 1.0
    return best / q_idf_sum


def _normalize_pool_values(vals: Sequence[float]) -> list[float]:
    """Scale-normalize `vals` via exact binary exponent pre-scaling (`frexp`/`ldexp`) + unit-max."""
    n = len(vals)
    if n == 0:
        return []
    scale = max(abs(v) for v in vals)
    if scale <= 0.0 or not math.isfinite(scale):
        return [0.0] * n
    _, exp = math.frexp(scale)
    shifted = [math.ldexp(v, -exp) for v in vals]
    s_max = max(abs(x) for x in shifted)
    if s_max <= 0.0 or not math.isfinite(s_max):
        return [0.0] * n
    return [x / s_max for x in shifted]


def _scaled_pool_stats(
    vals: Sequence[float],
) -> tuple[list[float], float, float, bool, float, float, float, float, float]:
    """Exact `frexp`/`ldexp` scaling + continuous smooth variance damping (`eps = 1e-6`)."""
    n = len(vals)
    if n == 0:
        return [], 0.0, 1.0, False, 0.0, 0.0, 1.0, 0.0, 0.0
    v_max = max(vals)
    v_min = min(vals)
    scale = max(abs(v) for v in vals)
    if scale <= 0.0 or not math.isfinite(scale):
        return [0.0] * n, 0.0, 1.0, False, 0.0, 0.0, 1.0, 0.0, 0.0
    norm = _normalize_pool_values(vals)
    n_sorted = sorted(norm, reverse=True)
    n_max = n_sorted[0]
    n_min = n_sorted[-1]
    n_med = _median_sorted(n_sorted)
    n_top5 = n_sorted[min(4, n - 1)]
    n_mean = sum(norm) / n
    if n < 2 or v_max == v_min:
        return norm, n_mean, 1.0, False, n_max, n_min, 1.0, n_med, n_top5
    n_var = sum((x - n_mean) ** 2 for x in norm) / n
    n_std = math.sqrt(max(0.0, n_var) + _SMOOTH_VAR_EPS * _SMOOTH_VAR_EPS)
    has_var = math.isfinite(n_std) and n_std > 0.0
    n_rng = (n_max - n_min) + _SMOOTH_VAR_EPS
    return norm, n_mean, n_std if has_var else 1.0, has_var, n_max, n_min, n_rng, n_med, n_top5


def _damped_dimensionless_z(vals: Sequence[float], eps: float = _FUSION_SMOOTH_EPS) -> list[float]:
    """Continuous smooth-damped z-score for already-dimensionless fusion scores."""
    n = len(vals)
    if n < 2:
        return [0.0] * n
    v_max = max(vals)
    v_min = min(vals)
    if v_max == v_min or not (math.isfinite(v_max) and math.isfinite(v_min)):
        return [0.0] * n
    mean = sum(vals) / n
    var = sum((x - mean) ** 2 for x in vals) / n
    std = math.sqrt(max(0.0, var) + eps * eps)
    return [_clip((x - mean) / std, Z_CLIP_LO, Z_CLIP_HI) for x in vals]


# ---------------------------------------------------------------------------
# Candidate Construction & Accelerated Feature Extraction
# ---------------------------------------------------------------------------


def build_reranker_candidates(
    mp_result: Any,
    turns: Sequence[dict[str, Any]] | None = None,
    elig_indices: Sequence[int] | None = None,
    tok_cache: Mapping[Any, Any] | None = None,
    *,
    auto_reuse_result_tok_cache: bool = True,
) -> list[dict[str, Any]]:
    """Build hardened reranker candidate dicts from `MultiPathResult`.

    Enforces:
      - Reads visible text exclusively from candidate-carried immutable `turn_record`.
      - Rejects duplicate `turn_id` values across candidates.
      - Verifies coordinate & `content_fingerprint` integrity.
      - Auto-reuses `mp_result.visible_tok_cache` only when verified as an authentic
        empty-slot `WeakKeyDictionary`-backed `TrustedTokCache`.
    """
    if mp_result is None or not getattr(mp_result, "candidates", None):
        return []

    if tok_cache is not None and not isinstance(tok_cache, Mapping):
        raise ValueError(
            "[N01] Positional/sequence tok_cache is prohibited; "
            "tok_cache must be a Mapping bound to (turn_id, content_fingerprint)",
        )

    eff_tok_cache = tok_cache
    if eff_tok_cache is None and auto_reuse_result_tok_cache:
        res_vt = getattr(mp_result, "visible_tok_cache", None)
        if _is_trusted_tok_cache(res_vt):
            eff_tok_cache = res_vt

    res_elig_raw = getattr(mp_result, "elig_global_indices", None)
    if res_elig_raw is not None:
        if len(res_elig_raw) == 0:
            raise ValueError(
                "[N01] Non-empty candidates with empty mp_result.elig_global_indices is prohibited",
            )
        res_elig_list = (
            res_elig_raw if isinstance(res_elig_raw, tuple) else tuple(parse_ascii_int_id(x) for x in res_elig_raw)
        )
    else:
        res_elig_list = ()

    same_elig = (elig_indices is None) or (elig_indices is res_elig_raw)
    if same_elig:
        if not res_elig_list:
            raise ValueError(
                "[N01] Non-empty candidates require non-empty elig_global_indices or elig_indices",
            )
        elig_list = res_elig_list
        elig_set: set[int] | None = None
        res_elig_set: set[int] | None = None
    else:
        elig_list = tuple(parse_ascii_int_id(x) for x in elig_indices)  # type: ignore[union-attr]
        if len(elig_list) == 0:
            raise ValueError("[N01] Non-empty candidates with empty elig_indices is prohibited")
        elig_set = set(elig_list)
        res_elig_set = set(res_elig_list) if res_elig_list else None

    tok_cache_is_trusted = _is_trusted_tok_cache(eff_tok_cache)
    n_elig = len(elig_list) if elig_list else len(mp_result.candidates)
    denom_pos = float(max(n_elig - 1, 1))
    pos_in_elig: dict[int, int] | None = None if same_elig else {idx: pos for pos, idx in enumerate(elig_list)}
    seen_cids: set[int] = set()
    cands: list[dict[str, Any]] = []

    for c in mp_result.candidates:
        g_idx = parse_ascii_int_id(getattr(c, "global_turn_idx", c.turn_idx))
        t_idx = parse_ascii_int_id(c.turn_idx)
        cid = parse_ascii_int_id(c.turn_id)

        if cid in seen_cids:
            raise ValueError(f"[R5-N01] Duplicate candidate turn_id detected: {cid}")
        seen_cids.add(cid)

        if t_idx != g_idx:
            raise ValueError(
                f"[N01] Candidate coordinate mismatch: turn_idx={t_idx} != global_turn_idx={g_idx}",
            )
        v_loc_raw = getattr(c, "visible_local_idx", -1)
        v_loc = int(v_loc_raw) if isinstance(v_loc_raw, numbers.Integral) and not isinstance(v_loc_raw, bool) else -1
        if res_elig_list and v_loc >= 0:
            if not (0 <= v_loc < len(res_elig_list)) or res_elig_list[v_loc] != g_idx:
                raise ValueError(
                    f"[N01] visible_local_idx={v_loc} does not map to global_turn_idx={g_idx}",
                )
        elif res_elig_list:
            if res_elig_set is None:
                res_elig_set = set(res_elig_list)
            if g_idx not in res_elig_set:
                raise ValueError(
                    f"[N01] Candidate global turn_idx={g_idx} (turn_id={cid}) is not in result elig_global_indices",
                )
        if elig_set is not None and g_idx not in elig_set:
            raise ValueError(
                f"[N01] Candidate global turn_idx={g_idx} (turn_id={cid}) is not in eligible set",
            )
        if res_elig_set is not None and g_idx not in res_elig_set:
            raise ValueError(
                f"[N01] Candidate global turn_idx={g_idx} (turn_id={cid}) is not in result elig_global_indices",
            )

        if turns is not None:
            if g_idx < 0 or g_idx >= len(turns):
                raise ValueError(
                    f"[N01] Candidate global turn_idx={g_idx} out of bounds for turns (len={len(turns)})",
                )
            ext_tid = turns[g_idx].get("id")
            if ext_tid is None or parse_ascii_int_id(ext_tid) != cid:
                raise ValueError(
                    f"[N01] Coordinate mismatch at turn_idx={g_idx}: "
                    f"candidate turn_id={cid} != turns[idx]['id']={ext_tid}",
                )

        t_rec = getattr(c, "turn_record", None)
        if not isinstance(t_rec, Mapping) or "id" not in t_rec:
            raise ValueError(
                f"[N01] Candidate turn_id={cid} missing trusted turn_record; external turns fallback is prohibited",
            )
        rec_tid = t_rec.get("id")
        if rec_tid is None or parse_ascii_int_id(rec_tid) != cid:
            raise ValueError(f"[N01] turn_record['id']={rec_tid} != candidate turn_id={cid}")

        user_txt = _safe_str(t_rec.get("user"))
        asst_txt = _safe_str(t_rec.get("assistant"))
        cand_fp = getattr(c, "content_fingerprint", "") or _safe_str(t_rec.get("content_fingerprint"))
        rec_fp = _safe_str(t_rec.get("content_fingerprint"))

        trusted_proxy = tok_cache_is_trusted and isinstance(t_rec, MappingProxyType)
        cache_hit = eff_tok_cache is not None and cid in eff_tok_cache and eff_tok_cache[cid][0] == cand_fp
        if trusted_proxy and cand_fp and rec_fp == cand_fp and cache_hit:
            expected_fp = cand_fp
        else:
            expected_fp = compute_turn_content_fingerprint(cid, user_txt, asst_txt)
            if cand_fp and cand_fp != expected_fp:
                raise ValueError(f"[N01] Candidate content_fingerprint mismatch for turn_id={cid}")

        f = c.features
        srcs = tuple(c.sources)
        srcs_set = set(srcs)

        d_rank = max(1, int(round((1.0 - _safe_float(f.get("dense_rank_pct", 0.0))) * max(1, n_elig))) + 1)
        b_rank = max(1, int(round((1.0 - _safe_float(f.get("bm25f_rank_pct", 0.0))) * max(1, n_elig))) + 1)
        in_dense = "dense" in srcs_set
        in_bm25f = ("bm25f" in srcs_set) or ("bm25" in srcs_set)

        rec: dict[str, Any] = {
            "tid": cid,
            "turn_idx": g_idx,
            "session": _safe_str(c.session),
            "sources": srcs,
            "entry_source": _safe_str(getattr(c, "entry_source", "")),
            "dense_score": _safe_float(f.get("dense_cos", 0.0)),
            "dense_rank": d_rank,
            "bm25f_score": max(0.0, _safe_float(f.get("bm25f_score", 0.0))),
            "bm25f_rank": b_rank,
            "in_dense": in_dense,
            "in_bm25f": in_bm25f,
            "graph_2hop_act": _safe_float(f.get("graph_2hop_act", 0.0)),
            "bridge_entity_count": _safe_float(f.get("bridge_entity_count", 0.0)),
            "temporal_kernel_score": _safe_float(f.get("temporal_kernel_score", 0.0)),
            "session_agg_score": _safe_float(f.get("session_agg_score", 0.0)),
            "channel_hit_count": _safe_float(f.get("channel_hit_count", len(srcs))),
            "entity_temporal_span": _clip(_safe_float(f.get("entity_temporal_span", 0.0)), 0.0, 1.0),
            "is_entity_latest_mention": _clip(_safe_float(f.get("is_entity_latest_mention", 0.0)), 0.0, 1.0),
            "seed_to_cand_time_contrast": _clip(_safe_float(f.get("seed_to_cand_time_contrast", 0.0)), 0.0, 1.0),
            "user": user_txt,
            "assistant": asst_txt,
            "rel_pos": (
                v_loc
                if (pos_in_elig is None and v_loc >= 0)
                else (pos_in_elig.get(g_idx, 0) if pos_in_elig is not None else 0)
            )
            / denom_pos,
        }
        if isinstance(t_rec, MappingProxyType) and "_u_sent_sets" in t_rec and "_a_sent_sets" in t_rec:
            rec["_u_sent_sets"] = t_rec["_u_sent_sets"]
            rec["_a_sent_sets"] = t_rec["_a_sent_sets"]

        if eff_tok_cache is not None and cid in eff_tok_cache:
            entry = eff_tok_cache[cid]
            if tok_cache_is_trusted:
                if (
                    not isinstance(entry, tuple)
                    or len(entry) < 6
                    or not isinstance(entry[0], str)
                    or entry[0] != expected_fp
                ):
                    raise ValueError(
                        f"[N01] Trusted tok_cache content_fingerprint mismatch for turn_id={cid}",
                    )
                rec["_u_toks"] = entry[1]
                rec["_a_toks"] = entry[2]
                rec["_u_set"] = entry[3]
                rec["_all_set"] = entry[4]
                rec["_a_set"] = entry[5]
                rec["_tok_trusted"] = _TRUSTED_TOK_SENTINEL
            else:
                if not isinstance(entry, tuple) or len(entry) < 5 or not isinstance(entry[0], str):
                    raise ValueError(
                        f"[N01] tok_cache entry for turn_id={cid} must bind content_fingerprint as entry[0]",
                    )
                if entry[0] != expected_fp:
                    raise ValueError(f"[N01] tok_cache content_fingerprint mismatch for turn_id={cid}")
        cands.append(rec)
    return cands


def _compute_channel_pool_stats(
    candidates: Sequence[dict[str, Any]],
    safe_n_elig: int,
    coarse_top_k: int,
) -> dict[str, Any]:
    n = len(candidates)
    d_vals = [_safe_float(c.get("dense_score", 0.0), 0.0) for c in candidates]
    d_norm, d_mean, d_std, d_has_var, d_max, d_min, d_rng, d_med, d_top5 = _scaled_pool_stats(d_vals)
    d_span_ok = d_max > d_min
    dense_peak_med = _clip((d_max - d_med) / d_std, 0.0, Z_CLIP_HI) if d_has_var else 0.0
    dense_peak_top5 = _clip((d_max - d_top5) / d_std, 0.0, Z_CLIP_HI) if d_has_var else 0.0

    b_vals = [max(0.0, _safe_float(c.get("bm25f_score", 0.0), 0.0)) for c in candidates]
    b_norm_all = _normalize_pool_values(b_vals)
    b_pos_norm = [v for v in b_norm_all if v > 0.0]

    if len(b_pos_norm) >= 2:
        _, b_mean, b_std, b_has_var, b_max, b_min_pos, _, b_med, b_top5 = _scaled_pool_stats(b_pos_norm)
        if b_has_var:
            b_min_z = (b_min_pos - b_mean) / b_std
            b_miss_z = _clip(b_min_z - 0.5, Z_CLIP_LO, Z_CLIP_HI)
            b_miss_raw = b_min_pos - 0.5 * b_std
            bm25f_peak_med = _clip((b_max - b_med) / b_std, 0.0, Z_CLIP_HI)
            bm25f_peak_top5 = _clip((b_max - b_top5) / b_std, 0.0, Z_CLIP_HI)
        else:
            b_miss_z, b_miss_raw, bm25f_peak_med, bm25f_peak_top5 = 0.0, b_mean, 0.0, 0.0
    elif len(b_pos_norm) == 1:
        b_mean, b_has_var, b_std, b_max = b_pos_norm[0], False, 1.0, b_pos_norm[0]
        b_miss_z, b_miss_raw, bm25f_peak_med, bm25f_peak_top5 = 0.0, b_pos_norm[0], 0.0, 0.0
    else:
        b_mean, b_has_var, b_std, b_max = 0.0, False, 1.0, 1.0
        b_miss_z, b_miss_raw, bm25f_peak_med, bm25f_peak_top5 = 0.0, 0.0, 0.0, 0.0

    sharp_diff = _clip(dense_peak_med - bm25f_peak_med, -2.5, 2.5)
    w_dense = _clip(0.65 + 0.05 * sharp_diff, 0.48, 0.78)
    w_bm25f = 1.0 - w_dense

    dense_zs = [_clip((v - d_mean) / d_std, Z_CLIP_LO, Z_CLIP_HI) if d_has_var else 0.0 for v in d_norm]
    bm25f_zs = (
        [_clip((v - b_mean) / b_std, Z_CLIP_LO, Z_CLIP_HI) if v > 0.0 else b_miss_z for v in b_norm_all]
        if b_has_var
        else [0.0] * n
    )
    if d_has_var:
        d_lo_3s, d_6s = d_mean - 3.0 * d_std, 6.0 * d_std
        dense_dbsf = [_clip((v - d_lo_3s) / d_6s, 0.0, 1.0) for v in d_norm]
    else:
        dense_dbsf = [0.5] * n

    if len(b_pos_norm) >= 2 and b_has_var:
        b_lo_3s, b_6s = b_mean - 3.0 * b_std, 6.0 * b_std
        bm25f_dbsf = [_clip(((v if v > 0.0 else b_miss_raw) - b_lo_3s) / b_6s, 0.0, 1.0) for v in b_norm_all]
    elif len(b_pos_norm) >= 1:
        bm25f_dbsf = [0.75 if v > 0.0 else 0.25 for v in b_norm_all]
    else:
        bm25f_dbsf = [0.0] * n

    sh_d = max(0.25, dense_peak_med)
    sh_b = max(0.25, bm25f_peak_med) if b_pos_norm else 0.0
    sh_tot = sh_d + sh_b
    sa_wd = _clip(sh_d / sh_tot, 0.25, 0.75) if sh_tot > 1e-9 else 0.65
    sa_wb = 1.0 - sa_wd

    fixed_scores: list[float] = [0.0] * n
    dbsf_raw: list[float] = [0.0] * n
    rrf60_raw: list[float] = [0.0] * n
    sa_rrf_raw: list[float] = [0.0] * n
    for i, c in enumerate(candidates):
        dz, bz = dense_zs[i], bm25f_zs[i]
        eff_bz = max(bz, -0.6) if (b_norm_all[i] <= 0.0 and dz > 1.2) else bz
        fixed_scores[i] = w_dense * dz + w_bm25f * eff_bz
        dd, bd = dense_dbsf[i], bm25f_dbsf[i]
        eff_bd = max(bd, 0.35) if (b_norm_all[i] <= 0.0 and dd > 0.70) else bd
        dbsf_raw[i] = w_dense * dd + w_bm25f * eff_bd
        dr = max(1, int(_safe_float(c.get("dense_rank", i + 1), i + 1)))
        br = (
            max(1, int(_safe_float(c.get("bm25f_rank", safe_n_elig + 1), safe_n_elig + 1)))
            if b_norm_all[i] > 0.0
            else (safe_n_elig + 1)
        )
        rrf60_raw[i] = (1.0 / (60.0 + dr)) + (1.0 / (60.0 + br))
        sa_rrf_raw[i] = sa_wd * (dd / (60.0 + dr)) + sa_wb * (bd / (60.0 + br))

    ff_zs = _damped_dimensionless_z(fixed_scores)
    dbsf_fusion_zs = _damped_dimensionless_z(dbsf_raw)
    rrf_max, rrf_min = max(rrf60_raw), min(rrf60_raw)
    rrf_rng = (rrf_max - rrf_min) if (rrf_max - rrf_min) > 1e-12 else 1.0
    sa_max, sa_min = max(sa_rrf_raw), min(sa_rrf_raw)
    sa_rng = (sa_max - sa_min) if (sa_max - sa_min) > 1e-12 else 1.0

    if 0 < coarse_top_k < n:
        coarse_scores = [ff_zs[idx] + dbsf_fusion_zs[idx] for idx in range(n)]
        coarse_tids = [
            int(c["tid"]) if ("tid" in c and c["tid"] is not None) else idx for idx, c in enumerate(candidates)
        ]
        heavy_mask: set[int] | None = set(argpartition_topk_order(coarse_scores, coarse_tids, coarse_top_k))
    else:
        heavy_mask = None

    return {
        "d_norm": d_norm,
        "d_std": d_std,
        "d_has_var": d_has_var,
        "d_max": d_max,
        "d_min": d_min,
        "d_rng": d_rng,
        "d_span_ok": d_span_ok,
        "dense_peak_med": dense_peak_med,
        "dense_peak_top5": dense_peak_top5,
        "b_norm_all": b_norm_all,
        "b_std": b_std,
        "b_has_var": b_has_var,
        "b_max": b_max,
        "b_miss_raw": b_miss_raw,
        "bm25f_peak_med": bm25f_peak_med,
        "bm25f_peak_top5": bm25f_peak_top5,
        "dense_zs": dense_zs,
        "bm25f_zs": bm25f_zs,
        "dense_dbsf": dense_dbsf,
        "bm25f_dbsf": bm25f_dbsf,
        "fixed_scores": fixed_scores,
        "rrf60_raw": rrf60_raw,
        "sa_rrf_raw": sa_rrf_raw,
        "ff_zs": ff_zs,
        "dbsf_fusion_zs": dbsf_fusion_zs,
        "rrf_max": rrf_max,
        "rrf_min": rrf_min,
        "rrf_rng": rrf_rng,
        "sa_max": sa_max,
        "sa_min": sa_min,
        "sa_rng": sa_rng,
        "heavy_mask": heavy_mask,
    }


def _compute_lexical_overlap_features(
    c: Mapping[str, Any],
    q_ctoks: set[str],
    inv_n_q: float,
    q_idf_map: Mapping[str, float],
    q_idf_sum: float,
    cand_tok: tuple[tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[str], frozenset[str]],
    do_heavy: bool,
) -> tuple[float, float, float, float, float]:
    if not q_ctoks:
        return 0.0, 0.0, 0.0, 0.0, 0.0
    u_toks, a_toks, u_set, all_set, a_set = cand_tok
    hits = q_ctoks & all_set
    n_hits = len(hits)
    q_cov = n_hits * inv_n_q
    if n_hits == 0:
        return q_cov, 0.0, 0.0, 0.0, 0.0
    q_idf_cov = sum(q_idf_map[t] for t in hits) / q_idf_sum if q_idf_sum > 0.0 else 0.0
    u_hits = len(q_ctoks & u_set)
    user_vs_asst = u_hits / float(n_hits)
    if not do_heavy:
        return q_cov, q_idf_cov, 0.0, 0.0, user_vs_asst

    a_has_hit = bool(q_ctoks & a_set)
    u_ss = c.get("_u_sent_sets")
    a_ss = c.get("_a_sent_sets")
    if u_ss is not None and a_ss is not None and q_idf_sum > 0.0:
        best_s = 0.0
        for cond, ssets in ((u_hits > 0, u_ss), (a_has_hit, a_ss)):
            if cond and best_s < q_idf_sum - 1e-9:
                for sset in ssets:
                    sh = q_ctoks & sset
                    if sh:
                        best_s = max(best_s, sum(q_idf_map[t] for t in sh))
                        if best_s >= q_idf_sum - 1e-9:
                            break
        max_sent_cov = 1.0 if best_s >= q_idf_sum - 1e-9 else (best_s / q_idf_sum)
    else:
        max_sent_cov = _max_sentence_idf_cov(
            _safe_str(c.get("user")),
            _safe_str(c.get("assistant")),
            q_idf_map,
            q_idf_sum,
            u_hits > 0,
            a_has_hit,
        )
    min_span_prox = _min_span_proximity(u_toks + a_toks, hits) if n_hits >= 2 else 0.25
    return q_cov, q_idf_cov, max_sent_cov, min_span_prox, user_vs_asst


def extract_joint_pool_features(
    query: Any,
    candidates: Sequence[dict[str, Any]],
    idf_lookup: Mapping[str, float] | None,
    n_elig_turns: int,
    feature_names: Sequence[str] | None = None,
    *,
    dead_features: frozenset[str] = frozenset(),
    coarse_top_k: int = 48,
    prefer_numpy: bool = True,
) -> tuple[Any, list[float]]:
    """Extract 46-dim OOD pool-normalized features with dead-feature pruning & Top-48 cascade.

    Returns `(feature_matrix, fixed_scores)`:
      - `feature_matrix` is a 2D float64 `np.ndarray` when NumPy is available and `prefer_numpy=True`,
        else `list[list[float]]` (100% pure Python).
    """
    n = len(candidates)
    out_dim = len(feature_names) if feature_names is not None else len(FEATURE_NAMES_V3_FULL)
    use_np = bool(_HAS_NUMPY and prefer_numpy)
    if n == 0:
        return (np.zeros((0, out_dim), dtype=np.float64) if use_np else []), []

    safe_n_elig = max(1, int(_safe_float(n_elig_turns, 1.0)))
    safe_idf = idf_lookup if isinstance(idf_lookup, Mapping) else {}
    ps = _compute_channel_pool_stats(candidates, safe_n_elig, coarse_top_k)
    fixed_scores: list[float] = ps["fixed_scores"]

    # 3. Session cluster support & within-session rank
    if use_np:
        order_ff = np.argsort(-np.asarray(fixed_scores, dtype=np.float64), kind="mergesort").tolist()
    else:
        order_ff = sorted(range(n), key=lambda idx: -fixed_scores[idx])
    top_k_cluster = min(25, n)
    top_set_cluster = set(order_ff[:top_k_cluster])
    sess_top_cnt: dict[str, int] = {}
    for idx in top_set_cluster:
        s = _safe_str(candidates[idx].get("session"))
        sess_top_cnt[s] = sess_top_cnt.get(s, 0) + 1

    sess_rank_counter: dict[str, int] = {}
    within_sess_rank = [1] * n
    for idx in order_ff:
        s = _safe_str(candidates[idx].get("session"))
        r = sess_rank_counter.get(s, 0) + 1
        sess_rank_counter[s] = r
        within_sess_rank[idx] = r

    # 4. Query lexical targets & dead-feature flags
    q_str = _safe_str(query)
    q_ctoks = _extract_query_content_tokens(q_str)
    q_idf_raw = {t: max(0.0, _safe_float(safe_idf.get(t, 2.0), 2.0)) for t in q_ctoks}
    idf_scale = max(q_idf_raw.values(), default=0.0)
    if idf_scale > 0.0 and math.isfinite(idf_scale):
        q_idf_map = {t: v / idf_scale for t, v in q_idf_raw.items()}
        q_idf_sum = sum(q_idf_map.values())
    else:
        q_idf_map, q_idf_sum = {t: 0.0 for t in q_idf_raw}, 0.0

    skip_num = "num_year_hit_rate" in dead_features
    skip_cap = "cap_entity_hit_rate" in dead_features
    skip_temp = "temporal_kernel_score" in dead_features
    q_nums = set() if skip_num else set(_NUM_RE.findall(q_str))
    q_caps = set() if skip_cap else _extract_cap_entities(q_str)

    cand_toks: list[tuple[tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[str], frozenset[str]]] = []
    lens: list[int] = [0] * n
    for i, c in enumerate(candidates):
        if (
            c.get("_tok_trusted") is _TRUSTED_TOK_SENTINEL
            and isinstance(c.get("_u_toks"), tuple)
            and isinstance(c.get("_a_toks"), tuple)
            and isinstance(c.get("_u_set"), frozenset)
            and isinstance(c.get("_all_set"), frozenset)
        ):
            ut, at, us, alls = c["_u_toks"], c["_a_toks"], c["_u_set"], c["_all_set"]
            as_ = c["_a_set"] if isinstance(c.get("_a_set"), frozenset) else frozenset(at)
        else:
            ut = tuple(tokenize_lexical(c.get("user")))
            at = tuple(tokenize_lexical(_safe_str(c.get("assistant"))[:800]))
            us, as_ = frozenset(ut), frozenset(at)
            alls = us | as_
        cand_toks.append((ut, at, us, alls, as_))
        lens[i] = len(ut) + len(at)

    log_med_len = math.log(_median_sorted(sorted(lens)) + 1.0)
    proj_idx = (
        [_FULL_FEAT_INDEX[fname] for fname in feature_names]
        if (feature_names is not None and tuple(feature_names) != FEATURE_NAMES_V3_FULL)
        else None
    )

    # 5. Assemble 46-dim feature matrix
    mat_np = np.empty((n, 46), dtype=np.float64) if use_np else None
    mat_py: list[list[float]] = []

    denom_cluster = float(max(top_k_cluster, 1))
    d_rng_inv = (1.0 / ps["d_rng"]) if ps["d_span_ok"] else 0.0
    d_std_inv = (1.0 / ps["d_std"]) if ps["d_has_var"] else 0.0
    b_max_inv = (1.0 / ps["b_max"]) if ps["b_max"] > 0.0 else 0.0
    b_std_inv = (1.0 / ps["b_std"]) if ps["b_has_var"] else 0.0
    rrf_ok = (ps["rrf_max"] - ps["rrf_min"]) > 1e-12
    sa_ok = (ps["sa_max"] - ps["sa_min"]) > 1e-12
    inv_n_q = (1.0 / float(len(q_ctoks))) if q_ctoks else 0.0
    inv_q_nums = (1.0 / float(len(q_nums))) if q_nums else 0.0
    inv_q_caps = (1.0 / float(len(q_caps))) if q_caps else 0.0
    heavy_mask = ps["heavy_mask"]

    for i, c in enumerate(candidates):
        dz, bz = ps["dense_zs"][i], ps["bm25f_zs"][i]
        d_mm = _clip((ps["d_norm"][i] - ps["d_min"]) * d_rng_inv, 0.0, 1.0) if ps["d_span_ok"] else 0.5
        d_gap = _clip((ps["d_max"] - ps["d_norm"][i]) * d_std_inv, 0.0, Z_CLIP_HI) if ps["d_has_var"] else 0.0
        dr = max(1, int(_safe_float(c.get("dense_rank", i + 1), i + 1)))
        d_rr = 1.0 / (10.0 + dr)

        bv_n = ps["b_norm_all"][i]
        b_mm = _clip(bv_n * b_max_inv, 0.0, 1.0) if (bv_n > 0.0 and ps["b_max"] > 0.0) else 0.0
        b_gap = (
            _clip((ps["b_max"] - (bv_n if bv_n > 0.0 else ps["b_miss_raw"])) * b_std_inv, 0.0, Z_CLIP_HI)
            if ps["b_has_var"]
            else 0.0
        )
        br = max(1, int(_safe_float(c.get("bm25f_rank", safe_n_elig + 1), safe_n_elig + 1)))
        b_rr = (1.0 / (10.0 + br)) if bv_n > 0.0 else 0.0

        in_d, in_b = bool(c.get("in_dense", False)), bool(c.get("in_bm25f", False))
        rrf_norm = ((ps["rrf60_raw"][i] - ps["rrf_min"]) / ps["rrf_rng"]) if rrf_ok else 0.5
        sa_rrf = ((ps["sa_rrf_raw"][i] - ps["sa_min"]) / ps["sa_rng"]) if sa_ok else 0.5

        q_cov, q_idf_cov, max_sent_cov, min_span_prox, user_vs_asst = _compute_lexical_overlap_features(
            c,
            q_ctoks,
            inv_n_q,
            q_idf_map,
            q_idf_sum,
            cand_toks[i],
            (heavy_mask is None) or (i in heavy_mask),
        )
        if q_nums and not skip_num:
            raw_comb = f"{_safe_str(c.get('user'))} {_safe_str(c.get('assistant'))[:800]}"
            num_hit = len(q_nums & set(_NUM_RE.findall(raw_comb))) * inv_q_nums
        else:
            num_hit = 0.0
        cap_hit = (len(q_caps & cand_toks[i][3]) * inv_q_caps) if (q_caps and not skip_cap) else 0.0

        tot_len = lens[i]
        sess = _safe_str(c.get("session"))
        other_high = sess_top_cnt.get(sess, 0) - (1 if i in top_set_cluster else 0)
        row_vals = (
            dz,
            d_mm,
            d_gap,
            d_rr,
            0.0 if "dense_in_top10" in dead_features else (1.0 if dr <= 10 else 0.0),
            0.0 if "dense_in_top30" in dead_features else (1.0 if dr <= 30 else 0.0),
            bz,
            b_mm,
            b_gap,
            b_rr,
            0.0 if "bm25f_in_top10" in dead_features else (1.0 if (bv_n > 0.0 and br <= 10) else 0.0),
            0.0 if "bm25f_missing" in dead_features else (1.0 if bv_n <= 0.0 else 0.0),
            0.0 if "both_hit" in dead_features else (1.0 if (in_d and in_b) else 0.0),
            dz if (in_d and not in_b) else 0.0,
            bz if (in_b and not in_d) else 0.0,
            _clip(abs(dz - bz), 0.0, Z_CLIP_HI),
            rrf_norm,
            ps["ff_zs"][i],
            ps["dense_peak_med"],
            ps["dense_peak_top5"],
            ps["bm25f_peak_med"],
            ps["bm25f_peak_top5"],
            q_cov,
            q_idf_cov,
            max_sent_cov,
            min_span_prox,
            num_hit,
            cap_hit,
            user_vs_asst,
            _clip(math.log(tot_len + 1.0) - log_med_len, Z_CLIP_LO, Z_CLIP_HI),
            len(cand_toks[i][0]) / float(tot_len + 1.0),
            _clip(_safe_float(c.get("rel_pos", 0.0), 0.0), 0.0, 1.0),
            max(0, other_high) / denom_cluster,
            1.0 / float(within_sess_rank[i]),
            _clip(_safe_float(c.get("graph_2hop_act", 0.0)), 0.0, 1.0),
            _clip(_safe_float(c.get("bridge_entity_count", 0.0)), 0.0, 50.0),
            0.0 if skip_temp else _clip(_safe_float(c.get("temporal_kernel_score", 0.0)), 0.0, 1.0),
            _clip(_safe_float(c.get("session_agg_score", 0.0)), 0.0, 1.0),
            _clip(_safe_float(c.get("channel_hit_count", 1.0)), 0.0, 5.0),
            _clip(_safe_float(c.get("entity_temporal_span", 0.0)), 0.0, 1.0),
            _clip(_safe_float(c.get("is_entity_latest_mention", 0.0)), 0.0, 1.0),
            _clip(_safe_float(c.get("seed_to_cand_time_contrast", 0.0)), 0.0, 1.0),
            ps["dense_dbsf"][i],
            ps["bm25f_dbsf"][i],
            ps["dbsf_fusion_zs"][i],
            sa_rrf,
        )
        if use_np:
            mat_np[i, :] = row_vals  # type: ignore[index]
        else:
            row_out = [row_vals[j] for j in proj_idx] if proj_idx is not None else list(row_vals)
            if not all(math.isfinite(x) for x in row_out):
                raise ValueError("[A07] Non-finite feature emitted in feature matrix")
            mat_py.append(row_out)

    if use_np:
        out_mat = mat_np if proj_idx is None else mat_np[:, proj_idx]  # type: ignore[index]
        if not np.all(np.isfinite(out_mat)):
            raise ValueError("[A07] Non-finite feature emitted in feature matrix")
        return out_mat, fixed_scores
    return mat_py, fixed_scores
