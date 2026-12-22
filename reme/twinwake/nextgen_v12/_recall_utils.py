#!/usr/bin/env python3
"""NextGen V12 Production Multi-Path Heterogeneous Recall Engine (Audit-R8 Hardened).

Security & Engineering Guarantees:
  - Zero third-party hard dependencies: uses NumPy BLAS/vectorized fast path when installed,
    and seamlessly falls back to 100% pure-Python standard library on bare CPython 3.12+.
  - Exact integer nanosecond UTC eligibility (`authorized is True`, `spoken_at <= now_ns`,
    `known_at <= now_ns`, rejects future 1 ns / 100 ns and NaN/Inf/float/bool/None `now_ns`).
  - Zero full-corpus pre-build in `MultiPathRecallIndex.__init__`; zero bypass switches.
  - Deeply frozen immutable `turn_record` copies inside `_VerifiedVisibleSnapshot` so caller
    in-place dict mutations cannot leak post-revocation text or bypass duplicate-ID checks.
  - Empty-slot `__slots__ = ("__weakref__",)` `WeakKeyDictionary`-backed `TrustedTokCache`
    immune to `copy`/`deepcopy`/`pickle`/`__init__` re-entry/`object.__setattr__`.
  - Full-chain duplicate `turn_id` rejection, strict rejection of invalid `None`/`NaN`/`Inf`/
    `10**400`/`bool` vector elements, `max_pool <= 0` safe empty return, read-only `visible_idfs`
    & `MultiPathResult`, and bounded LRU snapshot cache (`max_snapshots=8`).
"""

from __future__ import annotations

import array
from collections.abc import Mapping
from datetime import date
from functools import lru_cache
import hashlib
import math
import numbers
import re
from types import MappingProxyType
from typing import Any, Sequence

try:
    import numpy as np  # type: ignore[import-not-found]

    _HAS_NUMPY = True
except ImportError:
    np = None  # type: ignore[assignment]
    _HAS_NUMPY = False

_SENT_SPLIT_RE = re.compile(r"(?:[.!?。！？\n]+)\s*")


def parse_ascii_int_id(val: Any) -> int:
    """Strict ASCII decimal integer ID parser with 18-digit length cap."""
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


_parse_ascii_int_id = parse_ascii_int_id


def _deep_freeze(obj: Any) -> Any:
    """Recursively freeze dicts/lists/sets into deeply immutable read-only copies."""
    if isinstance(obj, Mapping):
        return MappingProxyType({k: _deep_freeze(v) for k, v in obj.items()})
    if isinstance(obj, list):
        return tuple(_deep_freeze(v) for v in obj)
    if isinstance(obj, tuple):
        return tuple(_deep_freeze(v) for v in obj)
    if isinstance(obj, set):
        return frozenset(_deep_freeze(v) for v in obj)
    return obj


def _py_dot(a: Sequence[float], b: Sequence[float]) -> float:
    return math.fsum(x * y for x, y in zip(a, b))


def _py_norm(v: Sequence[float]) -> float:
    return math.sqrt(math.fsum(x * x for x in v))


def _py_unit_vec(v: Sequence[float]) -> list[float]:
    n = _py_norm(v)
    if n > 1e-9 and math.isfinite(n):
        inv = 1.0 / n
        return [x * inv for x in v]
    return [0.0] * len(v)


def _py_mean_vec(vecs: Sequence[Sequence[float]], dim: int) -> list[float]:
    if not vecs:
        return [0.0] * dim
    inv = 1.0 / float(len(vecs))
    out = [0.0] * dim
    for v in vecs:
        for j in range(dim):
            out[j] += v[j]
    return [x * inv for x in out]


def _validate_py_scalar_float(x: Any) -> float:
    if type(x) is int or type(x) is float:
        pass
    elif (
        _HAS_NUMPY and isinstance(x, np.generic) and getattr(getattr(x, "dtype", None), "kind", None) in ("i", "u", "f")
    ):
        pass
    else:
        raise ValueError(
            f"[A07] Vector element must be a finite real number (int/float), got {type(x).__name__}",
        )
    try:
        fv = float(x)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"[A07] Invalid numeric vector element {x!r}: {exc}") from exc
    if not math.isfinite(fv):
        raise ValueError(f"[A07] Non-finite vector element rejected: {x!r}")
    return fv


def _validate_turn_vecs_2d(arr: Any, n_rows: int) -> tuple[Any, int | None]:
    """Strictly validate a 2D document vector matrix of shape `(n_rows, D>0)` and return
    `(immutable_copy, D)` (or `(None, None)` if `arr is None`, or `((), None)` if `n_rows == 0`
    for a non-ndarray empty sequence with no explicit column dimension).

    Supports `list`, `tuple`, `np.ndarray`, `list[array.array]`, `list[np.ndarray]`, and generic
    1D numeric row sequences. Rejects ragged rows, `D <= 0`, `bool`/`np.bool_`, 0D `np.ndarray`,
    `complex`, `str`/`bytes`, `None`, `NaN`, `Inf`, `10**400` (`OverflowError` -> `ValueError`),
    and any non-real ndarray dtype.

    Always returns a freshly allocated deeply immutable copy:
      - NumPy backend: read-only `np.ndarray` (`dtype=np.float64`, `flags.writeable=False`)
      - Pure-Python backend: `tuple[tuple[float, ...], ...]`
    """
    if arr is None:
        return None, None
    if _HAS_NUMPY and type(arr) is np.ndarray:
        if arr.ndim != 2 or arr.shape[0] != n_rows:
            raise ValueError(f"[A07] Expected 2D turn_vecs of shape ({n_rows}, D>0), got shape {arr.shape}")
        if arr.shape[1] <= 0:
            raise ValueError("[A07] Vector dimension must be > 0")
        dim = int(arr.shape[1])
        if arr.dtype.kind in ("i", "u", "f"):
            if n_rows > 0 and not np.all(np.isfinite(arr)):
                raise ValueError("[A07] Non-finite (NaN/Inf) element detected in turn_vecs")
            out = np.array(arr, dtype=np.float64, copy=True)
        else:
            raise ValueError(f"[A07] Unsupported non-real turn_vecs dtype: {arr.dtype}")
        if n_rows > 0 and not np.all(np.isfinite(out)):
            raise ValueError("[A07] Non-finite (NaN/Inf) element detected in turn_vecs")
        out.setflags(write=False)
        return out, dim

    if type(arr) not in (list, tuple):
        raise ValueError(
            f"[A07] turn_vecs must be a 2D list, tuple, or 2D np.ndarray, got {type(arr).__name__}",
        )
    seq_len = len(arr)
    if seq_len != n_rows:
        raise ValueError(
            f"[A07] turn_vecs row count mismatch: len(turn_vecs)={seq_len} != len(turns)={n_rows}",
        )
    if n_rows == 0:
        return (), None

    dim_ref: int | None = None
    rows_clean_py: list[tuple[float, ...]] = []
    for row in arr:
        if _HAS_NUMPY and type(row) is np.ndarray:
            if row.ndim != 1:
                raise ValueError(f"[A07] Vector row must be 1D, got shape {row.shape}")
            r_dim = int(row.shape[0])
            if r_dim == 0:
                raise ValueError("[A07] Vector dimension must be > 0")
            if row.dtype.kind in ("i", "u", "f"):
                if not np.all(np.isfinite(row)):
                    raise ValueError("[A07] Non-finite (NaN/Inf) element detected in turn_vecs")
                r_clean = tuple(float(v) for v in row.tolist())
            else:
                raise ValueError(f"[A07] Unsupported non-real vector row dtype: {row.dtype}")
        elif type(row) in (list, tuple, array.array):
            r_dim = len(row)
            if r_dim == 0:
                raise ValueError("[A07] Vector dimension must be > 0")
            r_clean = tuple(_validate_py_scalar_float(v) for v in row)
        else:
            raise ValueError(
                f"[A07] Vector row must be a 1D list, tuple, array.array, or 1D np.ndarray, got {type(row).__name__}",
            )
        if dim_ref is None:
            dim_ref = r_dim
        elif r_dim != dim_ref:
            raise ValueError(f"[A07] Ragged 2D turn_vecs: expected dim {dim_ref}, got {r_dim}")
        rows_clean_py.append(r_clean)

    if _HAS_NUMPY:
        out_np = np.array(rows_clean_py, dtype=np.float64, copy=True)
        if not np.all(np.isfinite(out_np)):
            raise ValueError("[A07] Non-finite (NaN/Inf) element detected in turn_vecs")
        out_np.setflags(write=False)
        return out_np, dim_ref
    return tuple(rows_clean_py), dim_ref


def _vec_dim(vecs: Any) -> int:
    if _HAS_NUMPY and type(vecs) is np.ndarray:
        return int(vecs.shape[1]) if vecs.ndim == 2 else 1
    if type(vecs) in (list, tuple) and len(vecs) > 0:
        return len(vecs[0])
    return 1


def _sanitize_vec_2d(arr: Any, n_rows: int, *, expected_dim: int | None = None) -> Any:
    """Validate & return a clean finite read-only 2D vector matrix of shape (n_rows, D>0).

    `arr is None` is valid lexical-only mode (returns zero vectors).
    Any non-None matrix containing `None`, `bool`, 0D `np.ndarray`, `complex`, `str`, `NaN`, `Inf`,
    `10**400`, or shape mismatch strictly raises `ValueError`.
    """
    if arr is None:
        d = expected_dim if (expected_dim is not None and expected_dim > 0) else 1
        if _HAS_NUMPY:
            z = np.zeros((n_rows, d), dtype=np.float64)
            z.setflags(write=False)
            return z
        return tuple((0.0,) * d for _ in range(n_rows))
    clean, dim = _validate_turn_vecs_2d(arr, n_rows)
    if n_rows == 0:
        if _HAS_NUMPY:
            d = dim if dim is not None else (expected_dim if (expected_dim is not None and expected_dim > 0) else 1)
            z = np.zeros((0, d), dtype=np.float64)
            z.setflags(write=False)
            return z
        return ()
    return clean


def _sanitize_vec_1d(arr: Any, dim: int) -> Any:
    """Validate & return a clean finite 1D vector of length `dim`.

    `arr is None` returns zero vector. Any `None`/`bool`/0D `np.ndarray`/`complex`/`str`/
    `NaN`/`Inf`/`10**400` element or dimension mismatch strictly raises `ValueError`.
    """
    if arr is None:
        return np.zeros(dim, dtype=np.float64) if _HAS_NUMPY else [0.0] * dim
    if _HAS_NUMPY and type(arr) is np.ndarray:
        if arr.ndim != 1:
            raise ValueError(f"[A07] Query vector must be 1D of length {dim}, got shape {arr.shape}")
        if arr.dtype.kind in ("i", "u", "f"):
            if not np.all(np.isfinite(arr)):
                raise ValueError("[A07] Non-finite (NaN/Inf) element detected in query vector")
            a = np.asarray(arr, dtype=np.float64)
        else:
            raise ValueError(f"[A07] Unsupported non-real query vector dtype: {arr.dtype}")
        if a.shape[0] != dim:
            raise ValueError(f"[A07] Query vector length mismatch: expected {dim}, got {a.shape[0]}")
        if not np.all(np.isfinite(a)):
            raise ValueError("[A07] Non-finite (NaN/Inf) element detected in query vector")
        return a

    if type(arr) not in (list, tuple, array.array):
        raise ValueError(
            f"[A07] Query vector must be a 1D list, tuple, array.array, or 1D np.ndarray, got {type(arr).__name__}",
        )
    if len(arr) != dim:
        raise ValueError(f"[A07] Query vector length mismatch: expected {dim}, got {len(arr)}")
    clean_py = [_validate_py_scalar_float(v) for v in arr]
    if _HAS_NUMPY:
        a = np.asarray(clean_py, dtype=np.float64)
        if not np.all(np.isfinite(a)):
            raise ValueError("[A07] Non-finite (NaN/Inf) element detected in query vector")
        return a
    return clean_py


def _validate_q_vec_1d_standalone(q_vec: Any) -> int:
    """Strictly validate a non-None 1D finite non-bool query vector and return its dimension."""
    if _HAS_NUMPY and type(q_vec) is np.ndarray:
        if q_vec.ndim != 1:
            raise ValueError(f"[A07] Query vector must be 1D, got shape {q_vec.shape}")
        if q_vec.dtype.kind not in ("i", "u", "f"):
            raise ValueError(f"[A07] Unsupported non-real query vector dtype: {q_vec.dtype}")
        q_dim = int(q_vec.shape[0])
    elif type(q_vec) in (list, tuple, array.array):
        q_dim = len(q_vec)
    else:
        raise ValueError(
            f"[A07] Query vector must be a 1D list, tuple, array.array, or 1D np.ndarray, got {type(q_vec).__name__}",
        )
    if q_dim <= 0:
        raise ValueError("[A07] Query vector dimension must be > 0")
    _sanitize_vec_1d(q_vec, q_dim)
    return q_dim


# ---------------------------------------------------------------------------
# General Bilingual Tokenization & Stopwords (No Dataset-Specific Wordlists)
# ---------------------------------------------------------------------------

# Contiguous-run regex: keeps CJK runs unbroken by punctuation and separates EN/digit words
_RUN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")
_MULTI_CAP_ENTITY_RE = re.compile(r"\b[A-Z][a-zA-Z0-9_-]{1,}(?:\s+[A-Z][a-zA-Z0-9_-]{1,}){1,2}\b")
_CAP_ENTITY_RE = re.compile(r"\b[A-Z][a-zA-Z0-9_-]{1,}(?:\s+[A-Z][a-zA-Z0-9_-]{1,}){0,2}\b")
_CAMEL_OR_CODE_RE = re.compile(
    r"\b(?:[a-z]+[A-Z][a-zA-Z0-9]*|[A-Za-z]+_[A-Za-z0-9_]+|[A-Za-z]{1,4}\d+[A-Za-z0-9.-]*)\b",
)
_QUOTED_RE = re.compile(r'["“”\'‘’《》「」『』]([^"“”\'‘’《》「」『』]{2,40})["“”\'‘’《》「」『』]')
_NUM_UNIT_RE = re.compile(
    r"(?:[$€£¥]?\b\d{1,12}(?:[.,:/-]\d{1,12})*\s*"
    r"(?:%|k|m|b|am|pm|usd|eur|gbp|rmb|元|块|万|年|月|日|号|天|周|小时|分钟|km|kg|lb|mg|ml|gb|mb)?\b)",
    re.IGNORECASE | re.ASCII,
)

EN_STOPWORDS = frozenset(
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
        "re",
        "ve",
        "ll",
        "d",
        "m",
    },
)

# General conversational fillers excluded from 2-hop bridge entities
CHAT_GENERIC_STOP = EN_STOPWORDS | frozenset(
    {
        "yes",
        "no",
        "yeah",
        "okay",
        "ok",
        "sure",
        "thanks",
        "thank",
        "please",
        "hello",
        "hi",
        "hey",
        "good",
        "great",
        "nice",
        "well",
        "really",
        "actually",
        "basically",
        "probably",
        "maybe",
        "think",
        "know",
        "want",
        "need",
        "like",
        "love",
        "make",
        "take",
        "give",
        "tell",
        "ask",
        "help",
        "look",
        "feel",
        "seem",
        "find",
        "keep",
        "work",
        "time",
        "thing",
        "things",
        "way",
        "something",
        "anything",
        "everything",
        "nothing",
        "someone",
        "anyone",
        "everyone",
        "question",
        "answer",
        "response",
        "detail",
        "details",
        "example",
        "examples",
        "option",
        "options",
        "idea",
        "ideas",
        "step",
        "steps",
        "part",
        "point",
        "case",
        "fact",
        "note",
        "user",
        "assistant",
        "conversation",
        "session",
        "chat",
        "message",
        "mention",
        "mentioned",
        "discussed",
        "talk",
        "talked",
        "said",
        "told",
        "asked",
        "based",
        "according",
        "provide",
        "explain",
        "describe",
        "list",
        "summary",
        "summarize",
        "using",
        "used",
        "use",
        "first",
        "second",
        "third",
        "last",
        "next",
        "new",
        "old",
        "different",
        "important",
        "specific",
        "possible",
        "available",
        "current",
        "currently",
        "recently",
        "already",
        "still",
        "always",
        "never",
        "often",
        "sometimes",
        "usually",
        "much",
        "many",
        "lot",
        "little",
        "bit",
        "kind",
        "sort",
        "type",
        "best",
        "better",
        "right",
        "left",
        "long",
        "short",
        "high",
        "low",
        "big",
        "small",
        "large",
        "full",
        "free",
        "open",
        "start",
        "started",
        "starting",
        "end",
        "back",
        "around",
        "away",
        "down",
        "even",
        "though",
        "however",
        "therefore",
        "since",
        "because",
        "whether",
        "within",
        "without",
        "another",
        "every",
        "several",
        "either",
        "absolutely",
        "definitely",
        "certainly",
        "wonderful",
        "fantastic",
        "awesome",
        "interesting",
        "helpful",
        "sounds",
        "happy",
        "glad",
        "sorry",
        "understand",
        "remember",
        "check",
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
        "会",
        "可以",
        "如果",
        "但是",
        "因为",
        "所以",
        "什么",
        "怎么",
        "这个",
        "那个",
        "一下",
        "一些",
        "一个",
        "没有",
        "不是",
        "好的",
        "谢谢",
        "请问",
        "可以吗",
    },
)


def _safe_str(val: Any) -> str:
    if val is None:
        return ""
    return str(val)


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _pjr_tokenize_lexical(text: Any) -> list[str]:
    """Bilingual contiguous-run tokenizer matching `pure_joint_reranker_clean.tokenize_lexical`
    (preserves all EN tokens + within-run CJK unigrams & bigrams)."""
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


def compute_turn_content_fingerprint(turn_id: int, user_text: str, asst_text: str) -> str:
    """Deterministic length-prefixed SHA-256 content fingerprint binding turn_id + visible text (N01/R4-N03)."""
    tid = parse_ascii_int_id(turn_id)
    u_b = user_text.encode("utf-8")
    a_b = asst_text.encode("utf-8")
    h = hashlib.sha256()
    h.update(f"tid={tid};u={len(u_b)};a={len(a_b)};".encode("ascii"))
    h.update(u_b)
    h.update(b"\x00")
    h.update(a_b)
    return h.hexdigest()


def tokenize_lexical(text: Any) -> list[str]:
    """Bilingual lexical tokenizer: EN lowercased words + within-run CJK unigrams & bigrams.

    Punctuation and whitespace break CJK runs so "北京，上海" emits
    ["北", "京", "北京", "上", "海", "上海"] without cross-punctuation pseudo-bigrams ("京上").
    """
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
            if (len(run) >= 2 and run not in EN_STOPWORDS) or run.isdigit():
                tokens.append(run)
    return tokens


# ---------------------------------------------------------------------------
# Strict Nanosecond UTC Timestamp Parsing & Bounded Temporal Extraction (A01/A09)
# ---------------------------------------------------------------------------

_ISO_DATE_EXACT_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$", re.ASCII)
_ISO_TS_STRICT_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|z|([+-])(\d{2}):(\d{2}))$",
    re.ASCII,
)
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
_MAX_ORDINAL = date.max.toordinal()


@lru_cache(maxsize=32768)
def _parse_exact_utc_ns_str(s: str) -> int | None:
    s = s.strip()
    m = _ISO_TS_STRICT_RE.match(s) if s else None
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hh, mm, ss = int(m.group(4)), int(m.group(5)), int(m.group(6))
    frac = m.group(7)
    if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59) or (frac is not None and len(frac) > 9):
        return None
    try:
        day_ord = date(y, mo, d).toordinal()
    except ValueError:
        return None
    ns_part = 0 if frac is None else int(frac.ljust(9, "0"))
    tz_tok = m.group(8)
    if tz_tok in ("Z", "z"):
        offset_sec = 0
    else:
        sign = 1 if m.group(9) == "+" else -1
        oh, om = int(m.group(10)), int(m.group(11))
        if not (0 <= oh <= 23 and 0 <= om <= 59):
            return None
        offset_sec = sign * (oh * 3600 + om * 60)
    utc_sec = (day_ord - _EPOCH_ORDINAL) * 86400 + hh * 3600 + mm * 60 + ss - offset_sec
    return utc_sec * 1_000_000_000 + ns_part


def parse_exact_utc_ns(ts_str: Any) -> int | None:
    """Strictly parse a timezone-aware ISO-8601 timestamp into exact integer UTC nanoseconds."""
    if ts_str is None or not isinstance(ts_str, str):
        return None
    return _parse_exact_utc_ns_str(ts_str)


def _check_ts_ns_consistency(turn: Mapping[str, Any], key: str, expected_ns: int, now_ns: int) -> str | None:
    if key in turn and turn[key] is not None:
        raw_alt = turn[key]
        if isinstance(raw_alt, bool):
            return f"invalid_{key}"
        try:
            alt_ns = int(raw_alt)
        except (TypeError, ValueError, OverflowError):
            return f"invalid_{key}"
        if alt_ns > now_ns or alt_ns != expected_ns:
            return f"conflicting_or_future_{key}"
    return None


def explain_turn_ineligibility(
    turn: Any,
    now_ns: int,
) -> str | None:
    """Return None if eligible under strict nanosecond UTC & explicit auth/known_at rules,
    else a specific reason string (P0-A01/A12). Zero bypass switches.

    Strictly requires `type(now_ns) is int` (conservatively rejects float/NaN/Inf/bool/None).
    """
    reason: str | None = None
    if type(now_ns) is not int:
        reason = "invalid_now_ns"
    elif not isinstance(turn, Mapping):
        reason = "not_a_mapping"
    elif "authorized" not in turn:
        reason = "missing_authorized"
    elif turn.get("authorized") is not True:
        reason = "unauthorized"
    if reason is not None:
        return reason

    sp_raw = turn["spoken_at"] if ("spoken_at" in turn and turn["spoken_at"] is not None) else turn.get("time")
    sp_ns = parse_exact_utc_ns(sp_raw)
    if sp_ns is None:
        return "invalid_spoken_at"
    if sp_ns > now_ns:
        return "future_spoken_at"
    sp_alt_err = _check_ts_ns_consistency(turn, "spoken_at_ns", sp_ns, now_ns)
    if sp_alt_err is not None:
        return sp_alt_err

    if "known_at" not in turn:
        return "missing_known_at"
    kn_ns = parse_exact_utc_ns(turn["known_at"])
    if kn_ns is None:
        reason = "invalid_known_at"
    elif kn_ns > now_ns:
        reason = "future_known_at"
    else:
        reason = _check_ts_ns_consistency(turn, "known_at_ns", kn_ns, now_ns)
    return reason


def is_turn_eligible(
    turn: dict[str, Any],
    now_ns: int,
) -> bool:
    """Strict conservative eligibility predicate with zero bypass switches (P0-A01)."""
    return explain_turn_ineligibility(turn, now_ns) is None


def filter_eligible_indices(
    turns: Sequence[dict[str, Any]],
    now_str: Any,
) -> list[int]:
    """Return exact eligible turn indices under strict nanosecond UTC & auth/known_at rules (P0-A01)."""
    turns_list = _validate_turns_sequence(turns)
    now_ns = _validate_now_str_strict(now_str)
    return [i for i, t in enumerate(turns_list) if is_turn_eligible(t, now_ns)]


def _parse_utc_date(ts_str: Any) -> date | None:
    """Strictly parse an ISO-8601 date or timezone-aware timestamp into a UTC calendar date.

    - Exact `YYYY-MM-DD`: validated as calendar date.
    - Full timezone-aware ISO-8601 timestamp (e.g. `2024-01-01T00:05:00+08:00`):
      converted to UTC before taking calendar date -> `2023-12-31`.
    - Rejects `2024-01-01Z`, `2024-01-01XYZ`, `2024-02-30`, `+25:00`, `+08:60`, and safely
      returns None on year-0001 underflow (never raising OverflowError).
    """
    s = ts_str.strip() if isinstance(ts_str, str) else ""
    if not s:
        return None
    m = _ISO_DATE_EXACT_RE.match(s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    ns = parse_exact_utc_ns(s)
    if ns is None:
        return None
    ord_v = _EPOCH_ORDINAL + (ns // 1_000_000_000) // 86400
    return date.fromordinal(ord_v) if 1 <= ord_v <= _MAX_ORDINAL else None


def _extract_head_tokens(turn: dict[str, Any]) -> list[str]:
    u = _safe_str(turn.get("user"))
    a = _safe_str(turn.get("assistant"))[:800]
    d = _safe_str(turn.get("date") or _safe_str(turn.get("time"))[:10])
    head_parts: list[str] = []
    if d:
        head_parts.append(d)
    for text in (u, a):
        if not text:
            continue
        for m in _MULTI_CAP_ENTITY_RE.findall(text):
            head_parts.append(m)
        for m in _CAMEL_OR_CODE_RE.findall(text):
            head_parts.append(m)
        for m in _QUOTED_RE.findall(text):
            head_parts.append(m)
        for m in _NUM_UNIT_RE.findall(text):
            head_parts.append(m)
    return tokenize_lexical(" ".join(head_parts))


def _extract_turn_entities(turn: dict[str, Any]) -> dict[str, float]:
    ents: dict[str, float] = {}
    u = _safe_str(turn.get("user"))
    a = _safe_str(turn.get("assistant"))[:800]

    def _add(key: str, w: float) -> None:
        k = key.strip().lower()
        if not k or len(k) < 2 or k in CHAT_GENERIC_STOP:
            return
        if k.isdigit() and len(k) < 3:
            return
        if w > ents.get(k, 0.0):
            ents[k] = w

    for text, role_mult in ((u, 1.6), (a, 0.55)):
        if not text:
            continue
        for m in _CAP_ENTITY_RE.finditer(text):
            phrase = m.group(0).strip()
            low = phrase.lower()
            if " " in low:
                _add(low, 2.4 * role_mult)
                for part in low.split():
                    if len(part) >= 3 and part not in CHAT_GENERIC_STOP:
                        _add(part, 1.5 * role_mult)
            else:
                start = m.start()
                is_sent_start = (start == 0) or (start >= 2 and text[start - 2] in ".!?\n")
                if not is_sent_start and len(low) >= 3:
                    _add(low, 1.9 * role_mult)
                elif len(low) >= 4:
                    _add(low, 1.1 * role_mult)

        for m in _CAMEL_OR_CODE_RE.findall(text):
            _add(m, 2.2 * role_mult)
        for m in _QUOTED_RE.findall(text):
            q_low = " ".join(m.lower().split())
            if 2 <= len(q_low) <= 36:
                _add(q_low, 2.2 * role_mult)

        for tok in tokenize_lexical(text):
            if tok in CHAT_GENERIC_STOP:
                continue
            is_cjk = "\u4e00" <= tok[0] <= "\u9fff"
            if (is_cjk and len(tok) >= 2) or (not is_cjk and len(tok) >= 4):
                _add(tok, 1.0 * role_mult)

    return ents


def _extract_query_entities(query: Any) -> set[str]:
    q = _safe_str(query)
    if not q:
        return set()
    return set(_extract_turn_entities({"user": q, "assistant": ""}).keys())


def _validate_turns_sequence(turns: Any, *, label: str = "turns") -> list[Mapping[str, Any]]:
    """Strictly validate `turns` is an exact `list`/`tuple` of `Mapping` records with valid unique `turn_id`s."""
    if type(turns) not in (list, tuple):
        raise TypeError(
            f"[Contract] {label} must be a list or tuple of turn mappings, got {type(turns).__name__}",
        )
    turns_list = list(turns)
    seen_raw_tids: set[int] = set()
    for idx_i, t in enumerate(turns_list):
        if not isinstance(t, Mapping):
            raise TypeError(f"[Contract] {label}[{idx_i}] must be a Mapping, got {type(t).__name__}")
        if "id" not in t or t["id"] is None:
            raise ValueError(f"[Contract] {label}[{idx_i}] missing required valid turn_id")
        tid = parse_ascii_int_id(t["id"])
        if tid in seen_raw_tids:
            raise ValueError(f"[R5-N01] Duplicate turn_id detected in {label}: {tid}")
        seen_raw_tids.add(tid)
    return turns_list


def _validate_unique_raw_turn_ids(turns_seq: Sequence[Any]) -> None:
    """Validate that `turns_seq` is a valid list/tuple of Mapping records with valid unique `turn_id`s."""
    _validate_turns_sequence(turns_seq)


_FIELD_MISSING = object()
_SNAPSHOT_STATE_FIELDS: tuple[str, ...] = (
    "session",
    "user",
    "assistant",
    "date",
    "time",
    "spoken_at",
    "known_at",
    "authorized",
    "role",
    "text",
    "content",
)


def _validate_now_str_strict(now_str: Any) -> int:
    """Strictly validate exact UTC ISO-8601 `now_str` and return nanosecond timestamp."""
    if not isinstance(now_str, str):
        raise TypeError(f"[Contract] now_str must be a UTC ISO-8601 str, got {type(now_str).__name__}")
    now_ns = parse_exact_utc_ns(now_str)
    if now_ns is None:
        raise ValueError(f"[Contract] Invalid UTC ISO-8601 now_str: {now_str!r}")
    return now_ns


def _snapshot_field_sig(val: Any) -> tuple[Any, ...]:
    """Build an exact, type-tagged, immutable value signature for a turn field (zero `hash()` collapse)."""
    if val is _FIELD_MISSING:
        return (0,)
    t = type(val)
    if t is float or t in (str, int, bool, bytes) or val is None:
        return (1, "float", "nan" if math.isnan(val) else val.hex()) if t is float else (1, t.__name__, val)
    if t in (tuple, list):
        return (2, t.__name__, tuple(_snapshot_field_sig(x) for x in val))
    if isinstance(val, Mapping):
        return (
            2,
            f"{t.__module__}.{t.__qualname__}",
            tuple((_snapshot_field_sig(k), _snapshot_field_sig(v)) for k, v in val.items()),
        )
    if t in (set, frozenset):
        return (2, t.__name__, tuple(sorted((repr(x), _snapshot_field_sig(x)) for x in val)))
    try:
        r_sig: tuple[int, Any] = (0, repr(val))
    except Exception:
        r_sig = (1, id(val))
    try:
        s_sig: tuple[int, Any] = (0, str(val))
    except Exception:
        s_sig = (1, id(val))
    try:
        b_sig: tuple[int, Any] = (0, bool(val))
    except Exception:
        b_sig = (1, id(val))
    return (3, f"{t.__module__}.{t.__qualname__}", r_sig, s_sig, b_sig)
