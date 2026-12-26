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

from collections import OrderedDict
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
import math
import numbers
import time
from types import MappingProxyType
from typing import Any, Sequence
import weakref

from ._recall_temporal import (
    extract_temporal_anchors,
    has_broad_summary_cue,
    has_ordering_cue,
    has_temporal_cue,
)
from ._recall_tracks import (
    EntityPassageGraph2HopClean,
    FieldedBM25FClean,
    SessionBroadTrackClean,
    TemporalAnchorTrackClean,
    _canonical_quotas_for_pool,
)
from ._recall_utils import (
    _FIELD_MISSING,
    _HAS_NUMPY,
    _ISO_DATE_EXACT_RE,
    _SENT_SPLIT_RE,
    _SNAPSHOT_STATE_FIELDS,
    _deep_freeze,
    _parse_utc_date,
    _pjr_tokenize_lexical,
    _py_dot,
    _py_mean_vec,
    _py_norm,
    _py_unit_vec,
    _safe_float,
    _safe_str,
    _sanitize_vec_1d,
    _sanitize_vec_2d,
    _snapshot_field_sig,
    _validate_now_str_strict,
    _validate_py_scalar_float,
    _validate_q_vec_1d_standalone,
    _validate_turn_vecs_2d,
    _validate_turns_sequence,
    _validate_unique_raw_turn_ids,
    _vec_dim,
    compute_turn_content_fingerprint,
    explain_turn_ineligibility,
    filter_eligible_indices,
    is_turn_eligible,
    np,
    parse_ascii_int_id,
    parse_exact_utc_ns,
    tokenize_lexical,
)

__all__ = [
    "EntityPassageGraph2HopClean",
    "FieldedBM25FClean",
    "MultiPathCandidate",
    "MultiPathConfig",
    "MultiPathConfigClean",
    "MultiPathRecallIndex",
    "MultiPathRecallIndexClean",
    "MultiPathResult",
    "SessionBroadTrackClean",
    "TemporalAnchorTrackClean",
    "TrustedTokCache",
    "_FIELD_MISSING",
    "_HAS_NUMPY",
    "_ISO_DATE_EXACT_RE",
    "_SENT_SPLIT_RE",
    "_SNAPSHOT_STATE_FIELDS",
    "_VerifiedVisibleSnapshot",
    "_canonical_quotas_for_pool",
    "_deep_freeze",
    "_parse_utc_date",
    "_pjr_tokenize_lexical",
    "_py_dot",
    "_py_mean_vec",
    "_py_norm",
    "_py_unit_vec",
    "_safe_float",
    "_safe_str",
    "_sanitize_vec_1d",
    "_sanitize_vec_2d",
    "_snapshot_field_sig",
    "_validate_now_str_strict",
    "_validate_py_scalar_float",
    "_validate_q_vec_1d_standalone",
    "_validate_turn_vecs_2d",
    "_validate_turns_sequence",
    "_validate_unique_raw_turn_ids",
    "_vec_dim",
    "compute_turn_content_fingerprint",
    "explain_turn_ineligibility",
    "extract_temporal_anchors",
    "filter_eligible_indices",
    "has_broad_summary_cue",
    "has_ordering_cue",
    "has_temporal_cue",
    "is_turn_eligible",
    "np",
    "parse_ascii_int_id",
    "parse_exact_utc_ns",
    "tokenize_lexical",
]


@dataclass(frozen=True)
class MultiPathConfigClean:
    """Frozen configuration for Iter 4.7 audit-green multi-path recall.

    [A13] Both `MultiPathConfigClean(max_pool=160)` and `MultiPathConfigClean.for_pool(160)`
    resolve identically via `_canonical_quotas_for_pool(max_pool)`.
    """

    use_bm25f: bool = True
    use_2hop: bool = True
    use_temporal: bool = True
    use_session_broad: bool = True
    max_pool: int = 120
    quota_2hop: int | None = None
    quota_temporal: int | None = None
    quota_session_broad: int | None = None
    seed_top_k: int = 10
    # Iter 4 winning G2_sym_2step_ppr defaults
    use_sym_norm: bool = True
    ppr_steps: int = 2
    ppr_alpha: float = 0.25
    use_coherence_gate: bool = False
    coh_lambda: float = 0.5
    q_align_lambda: float = 0.5

    def __post_init__(self) -> None:
        q2, qt, qs = _canonical_quotas_for_pool(self.max_pool)
        if self.quota_2hop is None:
            object.__setattr__(self, "quota_2hop", q2)
        if self.quota_temporal is None:
            object.__setattr__(self, "quota_temporal", qt)
        if self.quota_session_broad is None:
            object.__setattr__(self, "quota_session_broad", qs)

    @classmethod
    def for_pool(cls, max_pool: int, **overrides: Any) -> "MultiPathConfigClean":
        """Canonical frozen quota presets to prevent cross-experiment quota drift (A13)."""
        q2, qt, qs = _canonical_quotas_for_pool(max_pool)
        base: dict[str, Any] = {
            "max_pool": max_pool,
            "quota_2hop": q2,
            "quota_temporal": qt,
            "quota_session_broad": qs,
        }
        base.update(overrides)
        return cls(**base)


@dataclass(frozen=True)
class MultiPathCandidate:
    """Truly immutable candidate record with separated independent `sources`, `entry_source`,
    explicit global/local indices, read-only `MappingProxyType` `turn_record`/`features`, and
    content fingerprint (N01/A17)."""

    turn_idx: int
    turn_id: int
    session: str
    sources: tuple[str, ...] = field(default_factory=tuple)
    entry_source: str = ""
    features: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))
    global_turn_idx: int = -1
    visible_local_idx: int = -1
    turn_record: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    content_fingerprint: str = ""


# ---------------------------------------------------------------------------
# Empty-Slot WeakKeyDictionary TrustedTokCache (Audit-R8 P0-N01 Sealed)
# ---------------------------------------------------------------------------

_TOK_CACHE_MINT_TOKEN = object()
_TRUSTED_TOK_CACHE_STORE: weakref.WeakKeyDictionary[
    "TrustedTokCache",
    MappingProxyType[int, tuple[str, tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[str], frozenset[str]]],
] = weakref.WeakKeyDictionary()


class TrustedTokCache(Mapping):
    """Sealed empty-slot token cache backed by module-private WeakKeyDictionary.

    Zero instance data slots (`__slots__ = ("__weakref__",)`), so even
    `object.__setattr__(cache, "_data", ...)` raises `AttributeError`.
    Also blocks re-initialization, shallow/deep copy, and pickle reduction.
    """

    __slots__ = ("__weakref__",)

    def __init__(
        self,
        data: Mapping[
            int,
            tuple[str, tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[str], frozenset[str]],
        ],
        _mint_token: object = None,
    ) -> None:
        if self in _TRUSTED_TOK_CACHE_STORE:
            raise TypeError("[N01] TrustedTokCache cannot be re-initialized")
        if _mint_token is not _TOK_CACHE_MINT_TOKEN:
            raise TypeError("[N01] TrustedTokCache can only be minted by MultiPathRecallIndex")
        _TRUSTED_TOK_CACHE_STORE[self] = MappingProxyType(dict(data))

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("TrustedTokCache is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("TrustedTokCache is immutable")

    def __copy__(self) -> Any:
        raise TypeError("[N01] TrustedTokCache cannot be shallow-copied")

    def __deepcopy__(self, memo: Any) -> Any:
        raise TypeError("[N01] TrustedTokCache cannot be deep-copied")

    def __reduce__(self) -> Any:
        raise TypeError("[N01] TrustedTokCache cannot be pickled or reduced")

    def __reduce_ex__(self, protocol: Any) -> Any:
        raise TypeError("[N01] TrustedTokCache cannot be pickled or reduced")

    __eq__ = object.__eq__
    __hash__ = object.__hash__

    def _backing(self) -> MappingProxyType:
        backing = _TRUSTED_TOK_CACHE_STORE.get(self)
        if backing is None:
            raise TypeError("[N01] Unminted TrustedTokCache instance")
        return backing

    def __getitem__(
        self,
        key: int,
    ) -> tuple[str, tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[str], frozenset[str]]:
        return self._backing()[key]

    def __iter__(self):
        return iter(self._backing())

    def __len__(self) -> int:
        return len(self._backing())

    def __repr__(self) -> str:
        backing = _TRUSTED_TOK_CACHE_STORE.get(self)
        return f"TrustedTokCache(len={len(backing) if backing is not None else 0})"


def is_trusted_tok_cache(obj: Any) -> bool:
    """Return True iff `obj` is an authentic minted TrustedTokCache registered in WeakKeyDictionary."""
    return type(obj) is TrustedTokCache and obj in _TRUSTED_TOK_CACHE_STORE


def _mint_trusted_tok_cache(
    data: Mapping[int, tuple[str, tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[str], frozenset[str]]],
) -> TrustedTokCache:
    return TrustedTokCache(data, _TOK_CACHE_MINT_TOKEN)


@dataclass(frozen=True)
class MultiPathResult:
    """Immutable retrieval output with read-only visible-snapshot IDFs & channel telemetry."""

    candidates: tuple[MultiPathCandidate, ...]
    turn_ids: tuple[int, ...]
    pool_size: int
    track_counts: Mapping[str, int]
    temporal_triggered: bool
    session_broad_triggered: bool
    session_entropy: float
    elapsed_ms: float
    visible_idfs: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))
    elig_global_indices: tuple[int, ...] = field(default_factory=tuple)
    independent_channel_hits: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    track_diagnostics: Mapping[str, Mapping[str, int]] = field(default_factory=lambda: MappingProxyType({}))
    effective_now_ns: int | None = None
    visible_tok_cache: TrustedTokCache | None = None
    from_cache_hit: bool = False


_SNAPSHOT_FACTORY_TOKEN = object()


class MultiPathRecallIndexClean:
    """Strictly lazy visible-snapshot multi-path recall index (Audit-R8 Hardened, Dual-Mode).

    - Zero full-corpus pre-build in `__init__`; zero bypass switches.
    - Bounded `OrderedDict` LRU snapshot cache (`max_snapshots=8` default).
    - Live eligibility, duplicate-ID, and content-mutation detection on every call.
    """

    def __init__(
        self,
        turns: Sequence[dict[str, Any]],
        turn_vecs: Any,
        *,
        passage_norm_beta: float = 0.5,
        max_snapshots: int = 8,
    ) -> None:
        self._raw_turns = _validate_turns_sequence(turns)
        self.n_docs = len(self._raw_turns)
        clean_vecs, dense_dim = _validate_turn_vecs_2d(turn_vecs, self.n_docs)
        self._raw_turn_vecs = clean_vecs
        self._has_dense_vecs: bool = turn_vecs is not None
        self._dense_dim: int | None = dense_dim

        self.passage_norm_beta = float(passage_norm_beta)
        self._max_snapshots = max(1, int(max_snapshots))
        self._is_snapshot = False
        self._snapshot_now_ns: int | None = None
        self.local_to_global: tuple[int, ...] = tuple(range(self.n_docs))
        self._snapshot_cache: OrderedDict[
            tuple[tuple[int, ...], int | None, tuple[Any, ...]],
            MultiPathRecallIndexClean,
        ] = OrderedDict()
        self._cache_hits = 0
        self._cache_misses = 0
        self._cache_evictions = 0
        self._visible_tok_cache: TrustedTokCache | None = None
        self._tok_cache_built: bool = False
        self._last_tok_cache_hit: bool = False
        self._snap_fp_cache: dict[int, str] = {}
        self._snap_record_cache: dict[int, MappingProxyType] = {}
        self._snap_readonly_idfs: MappingProxyType | None = None
        self._snap_sent_sets_cache: dict[int, tuple[tuple[frozenset[str], ...], tuple[frozenset[str], ...]]] = {}

        # ZERO full-corpus pre-build in parent index
        self.turns: Any = self._raw_turns
        self.turn_vecs: Any = None
        self.turn_ids: list[int] = []
        self.turn_sessions: list[str] = []
        self.bm25f: Any = None
        self.graph_2hop: Any = None
        self.temporal: Any = None
        self.session_broad: Any = None

    def _get_self_tok_cache_with_hit(self) -> tuple[TrustedTokCache, bool]:
        if self._tok_cache_built and self._visible_tok_cache is not None:
            return self._visible_tok_cache, True
        self._visible_tok_cache = _mint_trusted_tok_cache(_token_rows(self.turns, self.turn_ids))
        self._tok_cache_built = True
        return self._visible_tok_cache, False

    def _get_self_tok_cache(self) -> TrustedTokCache:
        tok_cache, _ = self._get_self_tok_cache_with_hit()
        return tok_cache

    @property
    def last_tok_cache_hit(self) -> bool:
        """Return whether the most recent `get_visible_tok_cache_with_status` call hit cache."""
        return self._last_tok_cache_hit

    def get_cache_stats(self) -> dict[str, int]:
        """Return snapshot LRU cache size, capacity, hit/miss, and eviction counts."""
        return {
            "size": len(self._snapshot_cache),
            "max_snapshots": self._max_snapshots,
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "evictions": self._cache_evictions,
        }

    def clear_cache(self) -> None:
        """Clear all cached verified visible snapshots."""
        self._snapshot_cache.clear()

    @staticmethod
    def _slice_visible_vecs(
        all_turn_vecs: Any,
        elig_clean: Sequence[int],
        *,
        expected_dim: int | None = None,
    ) -> Any:
        if all_turn_vecs is None:
            return None
        if len(elig_clean) == 0:
            if _HAS_NUMPY:
                d = expected_dim
                if (
                    d is None
                    and type(all_turn_vecs) is np.ndarray
                    and all_turn_vecs.ndim == 2
                    and all_turn_vecs.shape[1] > 0
                ):
                    d = int(all_turn_vecs.shape[1])
                elif d is None and type(all_turn_vecs) in (list, tuple) and len(all_turn_vecs) > 0:
                    try:
                        cand_d = len(all_turn_vecs[0])
                        if cand_d > 0:
                            d = int(cand_d)
                    except TypeError:
                        d = None
                if d is not None and d > 0:
                    z = np.zeros((0, d), dtype=np.float64)
                    z.setflags(write=False)
                    return z
                return ()
            return ()
        if _HAS_NUMPY and type(all_turn_vecs) is np.ndarray:
            if all_turn_vecs.ndim != 2 or all_turn_vecs.shape[1] == 0:
                raise ValueError(f"[A07] Invalid 2D turn_vecs shape {all_turn_vecs.shape}")
            if max(elig_clean) >= all_turn_vecs.shape[0]:
                raise ValueError(
                    f"[A07] turn_vecs row count {all_turn_vecs.shape[0]} < max visible index {max(elig_clean)}",
                )
            sliced_np = np.array(all_turn_vecs[list(elig_clean)], dtype=np.float64, copy=True)
            sliced_np.setflags(write=False)
            return sliced_np
        if len(all_turn_vecs) <= max(elig_clean):
            raise ValueError(
                f"[A07] turn_vecs row count {len(all_turn_vecs)} <= max visible index {max(elig_clean)}",
            )
        return tuple(all_turn_vecs[i] for i in elig_clean)

    def _normalize_elig(self, elig_indices: Sequence[int] | None) -> list[int]:
        if elig_indices is None:
            return list(range(self.n_docs))
        seen: set[int] = set()
        out: list[int] = []
        for raw_i in elig_indices:
            if isinstance(raw_i, bool) or not isinstance(raw_i, numbers.Integral):
                continue
            i = int(raw_i)
            if 0 <= i < self.n_docs and i not in seen:
                seen.add(i)
                out.append(i)
        return out

    def _verify_elig_for_now(
        self,
        elig_clean: list[int],
        now_str: Any,
    ) -> tuple[list[int], int | None, tuple[Any, ...]]:
        """Live boundary eligibility + duplicate-ID + exact structured content-state signature verification."""
        if not isinstance(now_str, str):
            return [], None, ()
        now_ns = parse_exact_utc_ns(now_str)
        if now_ns is None:
            return [], None, ()
        raw_turns = self._raw_turns
        verified: list[int] = []
        seen_tids: set[int] = set()
        state_entries = []

        def add_signature(tid, turn):
            fields = tuple(_snapshot_field_sig(turn.get(k, _FIELD_MISSING)) for k in _SNAPSHOT_STATE_FIELDS)
            state_entries.append((tid, fields))

        for i in elig_clean:
            t = raw_turns[i]
            if explain_turn_ineligibility(t, now_ns) is not None:
                continue
            tid = parse_ascii_int_id(t["id"])
            if tid in seen_tids:
                raise ValueError(f"[R5-N01] Duplicate visible turn_id detected: {tid}")
            seen_tids.add(tid)
            verified.append(i)
            if not self._is_snapshot:
                add_signature(tid, t)
        # All three callers discard the sub-snapshot key on a complete frozen view.
        # Only defer hashing for immutable turns; every timestamp, permission and ID is still checked.
        if self._is_snapshot and (len(verified) != self.n_docs or verified != list(range(self.n_docs))):
            for i in verified:
                add_signature(parse_ascii_int_id(raw_turns[i]["id"]), raw_turns[i])
        return verified, now_ns, tuple(state_entries)

    @classmethod
    def from_visible_subset(
        cls,
        all_turns: Sequence[dict[str, Any]],
        all_turn_vecs: Any,
        elig_indices: Sequence[int],
        *,
        now_str: Any = None,
        passage_norm_beta: float = 0.5,
    ) -> "MultiPathRecallIndexClean":
        """Construct an isolated verified visible snapshot with zero bypass switches."""
        turns_list = _validate_turns_sequence(all_turns, label="all_turns")
        n_all = len(turns_list)
        clean_all_vecs, parent_dense_dim = _validate_turn_vecs_2d(all_turn_vecs, n_all)
        now_ns = _validate_now_str_strict(now_str)
        seen: set[int] = set()
        seen_tids: set[int] = set()
        elig_clean: list[int] = []
        for raw_i in elig_indices:
            if isinstance(raw_i, bool) or not isinstance(raw_i, numbers.Integral):
                continue
            i = int(raw_i)
            if 0 <= i < n_all and i not in seen:
                t = all_turns[i]
                if explain_turn_ineligibility(t, now_ns) is not None:
                    continue
                tid = parse_ascii_int_id(t["id"])
                if tid in seen_tids:
                    raise ValueError(f"[R5-N01] Duplicate visible turn_id detected: {tid}")
                seen_tids.add(tid)
                seen.add(i)
                elig_clean.append(i)
        vis_turns = [all_turns[i] for i in elig_clean]
        vis_vecs = cls._slice_visible_vecs(clean_all_vecs, elig_clean, expected_dim=parent_dense_dim)
        return _VerifiedVisibleSnapshot(
            vis_turns,
            vis_vecs,
            passage_norm_beta=passage_norm_beta,
            local_to_global=tuple(elig_clean),
            snapshot_now_ns=now_ns,
            inherited_dense_dim=parent_dense_dim,
            _factory_token=_SNAPSHOT_FACTORY_TOKEN,
        )

    def _get_visible_snapshot(
        self,
        elig_key: tuple[int, ...],
        now_ns: int | None,
        state_sig: tuple[Any, ...],
    ) -> tuple["MultiPathRecallIndexClean", bool]:
        cache_key = (elig_key, now_ns, state_sig)
        snap = self._snapshot_cache.get(cache_key)
        if snap is not None:
            self._snapshot_cache.move_to_end(cache_key)
            self._cache_hits += 1
            return snap, True
        self._cache_misses += 1
        vis_turns = [self._raw_turns[i] for i in elig_key]
        vis_vecs = self._slice_visible_vecs(
            self._raw_turn_vecs,
            elig_key,
            expected_dim=self._dense_dim,
        )
        snap = _VerifiedVisibleSnapshot(
            vis_turns,
            vis_vecs,
            passage_norm_beta=self.passage_norm_beta,
            local_to_global=elig_key,
            snapshot_now_ns=now_ns,
            inherited_dense_dim=self._dense_dim,
            _factory_token=_SNAPSHOT_FACTORY_TOKEN,
        )
        self._snapshot_cache[cache_key] = snap
        while len(self._snapshot_cache) > self._max_snapshots:
            self._snapshot_cache.popitem(last=False)
            self._cache_evictions += 1
        return snap, False

    def get_visible_tok_cache_with_status(
        self,
        elig_indices: Sequence[int] | None = None,
        now_str: Any = None,
    ) -> tuple[TrustedTokCache, bool]:
        """Return `(TrustedTokCache, cache_hit)` strictly scoped to verified visible turns."""
        if not self._is_snapshot:
            _validate_turns_sequence(self._raw_turns)
        _validate_now_str_strict(now_str)
        if elig_indices is None:
            if self._is_snapshot:
                elig_clean = list(range(self.n_docs))
            else:
                self._last_tok_cache_hit = False
                return _mint_trusted_tok_cache({}), False
        else:
            elig_clean = self._normalize_elig(elig_indices)
            if not elig_clean:
                self._last_tok_cache_hit = False
                return _mint_trusted_tok_cache({}), False

        elig_verified, now_ns, state_sig = self._verify_elig_for_now(elig_clean, now_str)
        if not elig_verified:
            self._last_tok_cache_hit = False
            return _mint_trusted_tok_cache({}), False

        if self._is_snapshot and len(elig_verified) == self.n_docs and elig_verified == list(range(self.n_docs)):
            tok_cache, hit = self._get_self_tok_cache_with_hit()
            self._last_tok_cache_hit = hit
            return tok_cache, hit
        snap, _ = self._get_visible_snapshot(tuple(elig_verified), now_ns, state_sig)
        tok_cache, hit = getattr(snap, "_get_self_tok_cache_with_hit")()
        self._last_tok_cache_hit = hit
        return tok_cache, hit

    def get_visible_tok_cache(
        self,
        elig_indices: Sequence[int] | None = None,
        now_str: Any = None,
    ) -> TrustedTokCache:
        """Return a `TrustedTokCache` strictly scoped to verified visible turns."""
        tok_cache, _ = self.get_visible_tok_cache_with_status(elig_indices, now_str)
        return tok_cache

    def get_visible_idfs(
        self,
        elig_indices: Sequence[int] | None = None,
        now_str: Any = None,
    ) -> Mapping[str, float]:
        """Return read-only IDF lookup strictly computed over verified visible turns."""
        if not self._is_snapshot:
            _validate_turns_sequence(self._raw_turns)
        _validate_now_str_strict(now_str)
        if elig_indices is None:
            if self._is_snapshot:
                elig_clean = list(range(self.n_docs))
            else:
                return MappingProxyType({})
        else:
            elig_clean = self._normalize_elig(elig_indices)
            if not elig_clean:
                return MappingProxyType({})
        elig_verified, now_ns, state_sig = self._verify_elig_for_now(elig_clean, now_str)
        if not elig_verified:
            return MappingProxyType({})
        if self._is_snapshot and len(elig_verified) == self.n_docs and elig_verified == list(range(self.n_docs)):
            return (
                self._snap_readonly_idfs
                if self._snap_readonly_idfs is not None
                else MappingProxyType(dict(self.bm25f.idfs))
            )
        snap, _ = self._get_visible_snapshot(tuple(elig_verified), now_ns, state_sig)
        snap_ro_idfs = getattr(snap, "_snap_readonly_idfs", None)
        return snap_ro_idfs if snap_ro_idfs is not None else MappingProxyType(dict(snap.bm25f.idfs))

    @staticmethod
    def _weighted_interleave_union(
        order_dense: list[int],
        order_lex: list[int],
        limit: int,
        *,
        valid_lex: set[int] | None = None,
        dense_step: int = 2,
        lex_step: int = 1,
    ) -> list[int]:
        if limit <= 0:
            return []
        out: list[int] = []
        seen: set[int] = set()
        ia, ib = 0, 0
        na, nb = len(order_dense), len(order_lex)
        while len(out) < limit and (ia < na or ib < nb):
            taken_a = 0
            while taken_a < dense_step and ia < na and len(out) < limit:
                x = order_dense[ia]
                ia += 1
                if x not in seen:
                    seen.add(x)
                    out.append(x)
                    taken_a += 1
            taken_b = 0
            while taken_b < lex_step and ib < nb and len(out) < limit:
                y = order_lex[ib]
                ib += 1
                if (valid_lex is None or y in valid_lex) and y not in seen:
                    seen.add(y)
                    out.append(y)
                    taken_b += 1
            if ia >= na and (valid_lex is not None and ib >= nb):
                break
        return out

    def _get_sent_sets_cached(self, local_idx: int) -> tuple[tuple[frozenset[str], ...], tuple[frozenset[str], ...]]:
        cached = self._snap_sent_sets_cache.get(local_idx)
        if cached is not None:
            return cached
        t_vis = self.turns[local_idx]
        u_txt = _safe_str(t_vis.get("user"))
        a_txt = _safe_str(t_vis.get("assistant"))[:800]
        u_sents = (
            tuple(frozenset(_pjr_tokenize_lexical(s)) for s in _SENT_SPLIT_RE.split(u_txt) if len(s) >= 2)
            if u_txt
            else ()
        )
        a_sents = (
            tuple(frozenset(_pjr_tokenize_lexical(s)) for s in _SENT_SPLIT_RE.split(a_txt) if len(s) >= 2)
            if a_txt
            else ()
        )
        val = (u_sents, a_sents)
        self._snap_sent_sets_cache[local_idx] = val
        return val

    def _get_safe_record_cached(self, local_idx: int) -> tuple[str, MappingProxyType]:
        rec = self._snap_record_cache.get(local_idx)
        if rec is not None:
            return self._snap_fp_cache[local_idx], rec
        t_vis = self.turns[local_idx]
        tid = self.turn_ids[local_idx]
        u_txt = _safe_str(t_vis.get("user"))
        a_txt = _safe_str(t_vis.get("assistant"))
        c_fp = compute_turn_content_fingerprint(tid, u_txt, a_txt)
        u_sents, a_sents = self._get_sent_sets_cached(local_idx)
        safe_record = MappingProxyType(
            {
                "id": tid,
                "session": self.turn_sessions[local_idx],
                "user": u_txt,
                "assistant": a_txt,
                "content_fingerprint": c_fp,
                "_u_sent_sets": u_sents,
                "_a_sent_sets": a_sents,
            },
        )
        self._snap_fp_cache[local_idx] = c_fp
        self._snap_record_cache[local_idx] = safe_record
        return c_fp, safe_record

    def _score_stage1_dense_and_lex(
        self,
        query: Any,
        q_clean: Any,
        cfg: MultiPathConfigClean,
    ) -> tuple[Any, Any, str, list[int], list[int], set[int], Any, Any, Any, list[int]]:
        n_docs = self.n_docs
        if _HAS_NUMPY and isinstance(self.turn_vecs, np.ndarray):
            dense_raw = self.turn_vecs @ q_clean
            dense_scores: Any = np.nan_to_num(dense_raw.astype(np.float64, copy=False), nan=0.0, posinf=0.0, neginf=0.0)
            if cfg.use_bm25f:
                lex_scores: Any = self.bm25f.score_all(query)
                lex_name = "bm25f"
            else:
                lex_scores = self.bm25f.score_single_field(query)
                lex_name = "bm25"

            dense_order_arr = np.argsort(-dense_scores, kind="mergesort")
            lex_order_arr = np.argsort(-lex_scores, kind="mergesort")
            dense_order = dense_order_arr.tolist()
            lex_order = lex_order_arr.tolist()
            lex_pos_set = set(np.flatnonzero(lex_scores > 0.0).tolist())

            dense_rank_arr: Any = np.empty(n_docs, dtype=np.int32)
            dense_rank_arr[dense_order_arr] = np.arange(1, n_docs + 1, dtype=np.int32)
            lex_rank_arr: Any = np.empty(n_docs, dtype=np.int32)
            lex_rank_arr[lex_order_arr] = np.arange(1, n_docs + 1, dtype=np.int32)

            d_lo, d_hi = float(dense_scores.min()), float(dense_scores.max())
            l_lo, l_hi = float(lex_scores.min()), float(lex_scores.max())
            d_span = (d_hi - d_lo) if (d_hi - d_lo) > 1e-9 else 1.0
            l_span = (l_hi - l_lo) if (l_hi - l_lo) > 1e-9 else 1.0
            dn = (dense_scores - d_lo) / d_span
            ln = np.where(lex_scores > 0.0, (lex_scores - l_lo) / l_span, 0.0)
            base_rel: Any = 0.65 * dn + 0.35 * ln
            stage1_order = np.argsort(-base_rel, kind="mergesort").tolist()
        else:
            turn_vecs_seq: Sequence[Any] = self.turn_vecs if self.turn_vecs is not None else ()
            dense_scores = [v if math.isfinite(v) else 0.0 for v in (_py_dot(tv, q_clean) for tv in turn_vecs_seq)]
            if cfg.use_bm25f:
                lex_scores = self.bm25f.score_all(query)
                lex_name = "bm25f"
            else:
                lex_scores = self.bm25f.score_single_field(query)
                lex_name = "bm25"

            dense_order = sorted(range(n_docs), key=lambda i: -dense_scores[i])
            lex_order = sorted(range(n_docs), key=lambda i: -lex_scores[i])
            lex_pos_set = {i for i, v in enumerate(lex_scores) if v > 0.0}

            dense_rank_arr = [0] * n_docs
            for rk, i in enumerate(dense_order, 1):
                dense_rank_arr[i] = rk
            lex_rank_arr = [0] * n_docs
            for rk, i in enumerate(lex_order, 1):
                lex_rank_arr[i] = rk

            d_lo, d_hi = min(dense_scores), max(dense_scores)
            l_lo, l_hi = min(lex_scores), max(lex_scores)
            d_span = (d_hi - d_lo) if (d_hi - d_lo) > 1e-9 else 1.0
            l_span = (l_hi - l_lo) if (l_hi - l_lo) > 1e-9 else 1.0
            base_rel = [
                0.65 * ((dense_scores[i] - d_lo) / d_span)
                + 0.35 * (((lex_scores[i] - l_lo) / l_span) if lex_scores[i] > 0.0 else 0.0)
                for i in range(n_docs)
            ]
            stage1_order = sorted(range(n_docs), key=lambda i: -base_rel[i])
        return (
            dense_scores,
            lex_scores,
            lex_name,
            dense_order,
            lex_order,
            lex_pos_set,
            dense_rank_arr,
            lex_rank_arr,
            base_rel,
            stage1_order,
        )

    @staticmethod
    def _append_track_cands(
        cands: Sequence[int],
        max_pool: int,
        selected_set: set[int],
        entry_source: dict[int, str],
        source_name: str,
        track_counts: dict[str, int],
        count_key: str,
    ) -> None:
        for i in cands:
            if len(selected_set) >= max_pool:
                break
            selected_set.add(i)
            entry_source[i] = source_name
            track_counts[count_key] += 1

    def _retrieve_on_full_snapshot(
        self,
        query: Any,
        q_vec: Any,
        now_str: Any,
        cfg: MultiPathConfigClean,
        *,
        effective_now_ns: int | None = None,
        from_cache_hit: bool = False,
    ) -> MultiPathResult:
        t0 = time.perf_counter()
        n_docs = self.n_docs
        readonly_idfs = (
            self._snap_readonly_idfs
            if self._snap_readonly_idfs is not None
            else (MappingProxyType(dict(self.bm25f.idfs)) if self.bm25f is not None else MappingProxyType({}))
        )
        if n_docs == 0 or cfg.max_pool <= 0:
            return MultiPathResult(
                (),
                (),
                0,
                MappingProxyType({}),
                False,
                False,
                0.0,
                0.0,
                visible_idfs=readonly_idfs,
                elig_global_indices=self.local_to_global,
                effective_now_ns=effective_now_ns,
                from_cache_hit=from_cache_hit,
            )

        max_pool = min(cfg.max_pool, n_docs)
        vis_tok_cache = self._get_self_tok_cache()
        dim = _vec_dim(self.turn_vecs)
        if getattr(self, "_has_dense_vecs", True):
            q_clean = _sanitize_vec_1d(q_vec, dim)
        else:
            if q_vec is not None:
                # Lexical-only mode (turn_vecs=None): still strictly validate q_vec is a finite 1D vector,
                # without imposing a synthetic dim==1 constraint from the zero-vector placeholder.
                _validate_q_vec_1d_standalone(q_vec)
            q_clean = _sanitize_vec_1d(None, dim)

        (
            dense_scores,
            lex_scores,
            lex_name,
            dense_order,
            lex_order,
            lex_pos_set,
            dense_rank_arr,
            lex_rank_arr,
            base_rel,
            stage1_order,
        ) = self._score_stage1_dense_and_lex(query, q_clean, cfg)

        elig_indices = list(range(n_docs))
        elig_set = set(elig_indices)

        reserved = (
            (cfg.quota_2hop if cfg.use_2hop else 0)
            + (cfg.quota_temporal if cfg.use_temporal else 0)
            + (cfg.quota_session_broad if cfg.use_session_broad else 0)
        )
        if reserved < max_pool:
            core_base_cap = max_pool - reserved
        else:
            core_base_cap = max(1, int(math.ceil(0.50 * max_pool)))
        core_base_cap = min(max_pool, max(0, core_base_cap))
        base_core = self._weighted_interleave_union(dense_order, lex_order, core_base_cap, valid_lex=lex_pos_set)
        selected_set = set(base_core)
        entry_source: dict[int, str] = {i: "base_core" for i in base_core}

        dense_top_set = set(dense_order[:max_pool])
        lex_top_set = {i for i in lex_order[:max_pool] if i in lex_pos_set}
        track_counts = {"base_core": len(base_core), "2hop": 0, "temporal": 0, "session_broad": 0, "base_backfill": 0}

        # Track 2: 2-Hop PPR
        act_map: dict[int, float] = {}
        bridge_cnt_map: dict[int, int] = {}
        bridge_ents_per_doc: dict[int, set[str]] = {}
        top1_seed_idx = stage1_order[0] if stage1_order else None
        excl_2hop: set[int] = set(selected_set)

        if cfg.use_2hop and cfg.quota_2hop > 0:
            seeds = stage1_order[: cfg.seed_top_k]
            seed_scs = [float(base_rel[i]) for i in seeds]
            cands_2hop, act_map, bridge_cnt_map, bridge_ents_per_doc = self.graph_2hop.expand(
                query,
                elig_set,
                seeds,
                seed_scs,
                turn_vecs=self.turn_vecs,
                q_vec=q_clean,
                max_candidates=cfg.quota_2hop,
                exclude_indices=selected_set,
                use_sym_norm=cfg.use_sym_norm,
                ppr_steps=cfg.ppr_steps,
                ppr_alpha=cfg.ppr_alpha,
                use_coherence_gate=cfg.use_coherence_gate,
                coh_lambda=cfg.coh_lambda,
                q_align_lambda=cfg.q_align_lambda,
            )
            self._append_track_cands(
                cands_2hop, max_pool, selected_set, entry_source, "graph_2hop", track_counts, "2hop"
            )

        # Track 3: Temporal Anchor
        temp_score_map: dict[int, float] = {}
        temp_triggered, temp_indep_hits, excl_temp = False, set(), set(selected_set)
        if cfg.use_temporal and cfg.quota_temporal > 0:
            cands_temp, temp_score_map, temp_triggered, temp_indep_hits = self.temporal.retrieve(
                query,
                now_str,
                elig_indices,
                base_rel,
                max_candidates=cfg.quota_temporal,
                exclude_indices=selected_set,
            )
            self._append_track_cands(
                cands_temp,
                max_pool,
                selected_set,
                entry_source,
                "temporal",
                track_counts,
                "temporal",
            )

        # Track 4: Session Broad
        sess_score_map: dict[int, float] = {}
        sess_triggered = False
        sess_entropy = 0.0
        sess_indep_hits: set[int] = set()
        excl_sess: set[int] = set(selected_set)
        if cfg.use_session_broad and cfg.quota_session_broad > 0:
            cands_sess, sess_score_map, sess_triggered, sess_entropy, sess_indep_hits = self.session_broad.retrieve(
                query,
                q_clean,
                elig_indices,
                stage1_order,
                base_rel,
                max_candidates=cfg.quota_session_broad,
                exclude_indices=selected_set,
            )
            for i in cands_sess:
                if len(selected_set) >= max_pool:
                    break
                selected_set.add(i)
                entry_source[i] = "session_broad"
                track_counts["session_broad"] += 1

        # Backfill
        if len(selected_set) < max_pool:
            full_base = self._weighted_interleave_union(dense_order, lex_order, max_pool, valid_lex=lex_pos_set)
            for i in full_base:
                if len(selected_set) >= max_pool:
                    break
                if i not in selected_set:
                    selected_set.add(i)
                    entry_source[i] = "base_backfill"
                    track_counts["base_backfill"] += 1

        pool_indices = sorted(selected_set, key=lambda i: float(base_rel[i]), reverse=True)
        n_pool = len(pool_indices)
        if n_pool == 0:
            return MultiPathResult(
                (),
                (),
                0,
                MappingProxyType(track_counts),
                temp_triggered,
                sess_triggered,
                sess_entropy,
                (time.perf_counter() - t0) * 1000.0,
                visible_idfs=readonly_idfs,
                elig_global_indices=self.local_to_global,
                effective_now_ns=effective_now_ns,
                visible_tok_cache=vis_tok_cache,
                from_cache_hit=from_cache_hit,
            )

        span_map, latest_map, contrast_map = self.graph_2hop.compute_entity_temporal_features(
            query,
            pool_indices,
            elig_indices,
            top1_seed_idx,
            bridge_ents_per_doc,
        )

        if _HAS_NUMPY and isinstance(dense_scores, np.ndarray):
            p_idx_arr = np.asarray(pool_indices, dtype=np.int32)
            p_dense = dense_scores[p_idx_arr]
            p_lex = lex_scores[p_idx_arr]
            d_mean, d_std = float(p_dense.mean()), float(p_dense.std())
            b_mean, b_std = float(p_lex.mean()), float(p_lex.std())
            d_max, b_max = float(p_dense.max()), float(p_lex.max())
        else:
            p_dense_l = [float(dense_scores[i]) for i in pool_indices]
            p_lex_l = [float(lex_scores[i]) for i in pool_indices]
            d_mean = sum(p_dense_l) / n_pool
            b_mean = sum(p_lex_l) / n_pool
            d_std = math.sqrt(sum((x - d_mean) ** 2 for x in p_dense_l) / n_pool)
            b_std = math.sqrt(sum((x - b_mean) ** 2 for x in p_lex_l) / n_pool)
            d_max, b_max = max(p_dense_l), max(p_lex_l)

        graph_indep_set = {idx for idx, v in act_map.items() if v > 0.0}
        sess_indep_eff = sess_indep_hits if sess_triggered else set()
        independent_channel_hits = MappingProxyType(
            {
                "dense": len(dense_top_set),
                lex_name: len(lex_top_set),
                "graph_2hop": len(graph_indep_set),
                "temporal": len(temp_indep_hits),
                "session_broad": len(sess_indep_eff),
            },
        )
        q2_cfg = int(cfg.quota_2hop or 0) if cfg.use_2hop else 0
        qt_cfg = int(cfg.quota_temporal or 0) if cfg.use_temporal else 0
        qs_cfg = int(cfg.quota_session_broad or 0) if cfg.use_session_broad else 0

        def _build_track_diag(
            quota_v: int,
            indep_set: set[int],
            excl_before: set[int],
            admitted_v: int,
        ) -> MappingProxyType:
            novel = len(indep_set - excl_before)
            overlap = len(indep_set & excl_before)
            capped = max(0, novel - admitted_v)
            return MappingProxyType(
                {
                    "quota": quota_v,
                    "independent_hits": len(indep_set),
                    "novel_available": novel,
                    "overlap_with_prior": overlap,
                    "admitted_new": admitted_v,
                    "quota_capped": capped,
                },
            )

        track_diagnostics = MappingProxyType(
            {
                "2hop": _build_track_diag(q2_cfg, graph_indep_set, excl_2hop, track_counts["2hop"]),
                "temporal": _build_track_diag(qt_cfg, temp_indep_hits, excl_temp, track_counts["temporal"]),
                "session_broad": _build_track_diag(qs_cfg, sess_indep_eff, excl_sess, track_counts["session_broad"]),
            },
        )

        candidates: list[MultiPathCandidate] = []
        inv_nd = 1.0 / float(max(1, n_docs))
        for local_i in pool_indices:
            g_i = self.local_to_global[local_i]
            tid = self.turn_ids[local_i]
            d_val = float(dense_scores[local_i])
            l_val = float(lex_scores[local_i])
            d_rk = int(dense_rank_arr[local_i])
            l_rk = int(lex_rank_arr[local_i])

            srcs: list[str] = []
            if local_i in dense_top_set:
                srcs.append("dense")
            if local_i in lex_top_set:
                srcs.append(lex_name)
            if local_i in graph_indep_set:
                srcs.append("graph_2hop")
            if local_i in temp_indep_hits:
                srcs.append("temporal")
            if local_i in sess_indep_eff:
                srcs.append("session_broad")
            if not srcs:
                srcs.append("dense")

            c_fp, safe_record = self._get_safe_record_cached(local_i)
            feats = MappingProxyType(
                {
                    "dense_cos": d_val,
                    "dense_z": (d_val - d_mean) / d_std if d_std > 1e-9 else 0.0,
                    "dense_top1_gap": d_max - d_val,
                    "dense_rank_pct": 1.0 - (d_rk - 1) * inv_nd,
                    "bm25f_score": l_val,
                    "bm25f_z": (l_val - b_mean) / b_std if b_std > 1e-9 else 0.0,
                    "bm25f_top1_gap": b_max - l_val,
                    "bm25f_rank_pct": (1.0 - (l_rk - 1) * inv_nd) if l_val > 0.0 else 0.0,
                    "graph_2hop_act": float(act_map.get(local_i, 0.0)),
                    "bridge_entity_count": float(bridge_cnt_map.get(local_i, 0)),
                    "temporal_kernel_score": float(temp_score_map.get(local_i, 0.0)),
                    "session_agg_score": float(sess_score_map.get(local_i, 0.0)),
                    "channel_hit_count": float(len(srcs)),
                    "entity_temporal_span": float(span_map.get(local_i, 0.0)),
                    "is_entity_latest_mention": float(latest_map.get(local_i, 0.0)),
                    "seed_to_cand_time_contrast": float(contrast_map.get(local_i, 0.0)),
                },
            )
            candidates.append(
                MultiPathCandidate(
                    turn_idx=g_i,
                    turn_id=tid,
                    session=self.turn_sessions[local_i],
                    sources=tuple(srcs),
                    entry_source=entry_source.get(local_i, "base_core"),
                    features=feats,
                    global_turn_idx=g_i,
                    visible_local_idx=local_i,
                    turn_record=safe_record,
                    content_fingerprint=c_fp,
                ),
            )

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return MultiPathResult(
            candidates=tuple(candidates),
            turn_ids=tuple(c.turn_id for c in candidates),
            pool_size=len(candidates),
            track_counts=MappingProxyType(track_counts),
            temporal_triggered=temp_triggered,
            session_broad_triggered=sess_triggered,
            session_entropy=sess_entropy,
            elapsed_ms=elapsed_ms,
            visible_idfs=readonly_idfs,
            elig_global_indices=self.local_to_global,
            independent_channel_hits=independent_channel_hits,
            track_diagnostics=track_diagnostics,
            effective_now_ns=effective_now_ns,
            visible_tok_cache=vis_tok_cache,
            from_cache_hit=from_cache_hit,
        )

    def retrieve(
        self,
        query: Any,
        q_vec: Any,
        now_str: Any,
        elig_indices: Sequence[int] | None = None,
        *,
        cfg: MultiPathConfigClean | None = None,
    ) -> MultiPathResult:
        """Run 4-track multi-path retrieval strictly over verified eligible turns."""
        # Strict upfront contract validation BEFORE any max_pool<=0 or empty-candidate early exit
        if not isinstance(now_str, str):
            raise TypeError(f"[Contract] now_str must be a UTC ISO-8601 str, got {type(now_str).__name__}")
        now_ns_checked = parse_exact_utc_ns(now_str)
        if now_ns_checked is None:
            raise ValueError(f"[Contract] Invalid UTC ISO-8601 now_str: {now_str!r}")
        if q_vec is not None:
            expected_dim = getattr(self, "_dense_dim", None)
            if (
                expected_dim is None
                and self._is_snapshot
                and getattr(self, "_has_dense_vecs", True)
                and self.n_docs > 0
            ):
                expected_dim = _vec_dim(self.turn_vecs)
            if expected_dim is not None:
                _sanitize_vec_1d(q_vec, expected_dim)
            else:
                _validate_q_vec_1d_standalone(q_vec)
        if not self._is_snapshot:
            _validate_turns_sequence(self._raw_turns)

        eff_cfg = cfg if cfg is not None else MultiPathConfigClean()
        if eff_cfg.max_pool <= 0:
            return MultiPathResult(
                (),
                (),
                0,
                MappingProxyType({}),
                False,
                False,
                0.0,
                0.0,
                visible_idfs=MappingProxyType({}),
                elig_global_indices=(),
                effective_now_ns=now_ns_checked,
            )

        if elig_indices is None:
            elig_clean = list(range(self.n_docs))
        else:
            elig_clean = self._normalize_elig(elig_indices)

        elig_verified, now_ns, state_sig = self._verify_elig_for_now(elig_clean, now_str)
        if not elig_verified:
            return MultiPathResult(
                (),
                (),
                0,
                MappingProxyType({}),
                False,
                False,
                0.0,
                0.0,
                visible_idfs=MappingProxyType({}),
                elig_global_indices=(),
                effective_now_ns=now_ns,
            )

        if self._is_snapshot and len(elig_verified) == self.n_docs and elig_verified == list(range(self.n_docs)):
            return self._retrieve_on_full_snapshot(
                query,
                q_vec,
                now_str,
                eff_cfg,
                effective_now_ns=now_ns,
                from_cache_hit=False,
            )

        snap, hit = self._get_visible_snapshot(tuple(elig_verified), now_ns, state_sig)
        return getattr(snap, "_retrieve_on_full_snapshot")(
            query,
            q_vec,
            now_str,
            eff_cfg,
            effective_now_ns=now_ns,
            from_cache_hit=hit,
        )


class _VerifiedVisibleSnapshot(MultiPathRecallIndexClean):
    """Internal-only verified visible snapshot with deeply frozen immutable `turn_record` copies."""

    def __init__(
        self,
        vis_turns: Sequence[dict[str, Any]],
        vis_vecs: Any,
        *,
        passage_norm_beta: float,
        local_to_global: tuple[int, ...],
        snapshot_now_ns: int | None,
        inherited_dense_dim: int | None = None,
        _factory_token: object = None,
    ) -> None:
        if _factory_token is not _SNAPSHOT_FACTORY_TOKEN:
            raise TypeError("[A01] _VerifiedVisibleSnapshot cannot be instantiated directly")
        turns_list = list(vis_turns)
        if len(turns_list) > 0:
            if type(snapshot_now_ns) is not int:
                raise ValueError("[A01] Non-empty visible snapshot requires exact int snapshot_now_ns")
            for t in turns_list:
                reason = explain_turn_ineligibility(t, snapshot_now_ns)
                if reason is not None:
                    raise ValueError(f"[A01] Ineligible turn rejected in verified snapshot: {reason}")

        frozen_turns: tuple[Mapping[str, Any], ...] = tuple(_deep_freeze(t) for t in turns_list)

        self._raw_turns = frozen_turns  # type: ignore[assignment]
        self.n_docs = len(frozen_turns)
        clean_vis_vecs, vis_dim = _validate_turn_vecs_2d(vis_vecs, self.n_docs)
        self._raw_turn_vecs = clean_vis_vecs
        self._has_dense_vecs = vis_vecs is not None
        self._dense_dim = vis_dim if vis_dim is not None else (inherited_dense_dim if self._has_dense_vecs else None)
        self.passage_norm_beta = float(passage_norm_beta)
        self._max_snapshots = 8
        self._is_snapshot = True
        self._snapshot_now_ns: int | None = snapshot_now_ns
        self.local_to_global: tuple[int, ...] = tuple(local_to_global)
        self._snapshot_cache = OrderedDict()
        self._cache_hits = 0
        self._cache_misses = 0
        self._cache_evictions = 0
        self._visible_tok_cache: TrustedTokCache | None = None
        self._tok_cache_built: bool = False
        self._last_tok_cache_hit: bool = False
        self._snap_fp_cache: dict[int, str] = {}
        self._snap_record_cache: dict[int, MappingProxyType] = {}
        self._snap_sent_sets_cache: dict[int, tuple[tuple[frozenset[str], ...], tuple[frozenset[str], ...]]] = {}

        self.turns = frozen_turns
        self.turn_vecs = _sanitize_vec_2d(clean_vis_vecs, self.n_docs, expected_dim=self._dense_dim)
        self.turn_ids = [parse_ascii_int_id(t["id"]) for t in self.turns]
        if len(set(self.turn_ids)) != len(self.turn_ids):
            seen_tids: set[int] = set()
            dup_tids = sorted({tid for tid in self.turn_ids if tid in seen_tids or seen_tids.add(tid)})
            raise ValueError(f"[R5-N01] Duplicate turn_id detected in visible turns: {dup_tids}")
        self.turn_sessions = [
            _safe_str(t.get("session") or t.get("date") or _safe_str(t.get("time"))[:10] or f"t{i}")
            for i, t in enumerate(self.turns)
        ]
        # This is deliberately *after* all the ordinary eligibility, vector and duplicate-ID checks.
        seed = _prepared_tracks.get()
        if seed is not None and seed.matches(self.turns, self.turn_sessions, self.turn_vecs, self.passage_norm_beta):
            tracks = seed.tracks
            self._visible_tok_cache = _mint_trusted_tok_cache(seed.token_rows)
            self._tok_cache_built = True
        else:
            tracks = _build_tracks(self.turns, self.turn_sessions, self.turn_vecs, self.passage_norm_beta)
        self.bm25f, self.graph_2hop, self.temporal, self.session_broad = tracks
        self._snap_readonly_idfs = MappingProxyType(dict(self.bm25f.idfs))


def _token_rows(turns, turn_ids):
    cache: dict[
        int,
        tuple[str, tuple[str, ...], tuple[str, ...], frozenset[str], frozenset[str], frozenset[str]],
    ] = {}
    for i, t in enumerate(turns):
        tid = turn_ids[i]
        u_txt = _safe_str(t.get("user"))
        a_txt = _safe_str(t.get("assistant"))
        fp = compute_turn_content_fingerprint(tid, u_txt, a_txt)
        ut = tuple(_pjr_tokenize_lexical(u_txt))
        at = tuple(_pjr_tokenize_lexical(a_txt[:800]))
        us = frozenset(ut)
        as_ = frozenset(at)
        alls = us | as_
        cache[tid] = (fp, ut, at, us, alls, as_)
    return cache


def _build_tracks(turns, sessions, vectors, beta):
    return (
        FieldedBM25FClean(turns),
        EntityPassageGraph2HopClean(turns, sessions, turn_vecs=vectors, passage_norm_beta=beta),
        TemporalAnchorTrackClean(turns, sessions),
        SessionBroadTrackClean(turns, vectors, sessions),
    )


def _track_inputs(turns, sessions):
    # The tracks read text, turn ID, head date, UTC calendar day, session and dense vectors.
    # Never key by count, store generation or the caller's assertion of visibility alone.
    return tuple(
        (t["id"], t["user"], t["assistant"], t["date"], _parse_utc_date(t["spoken_at"]), session)
        for t, session in zip(turns, sessions)
    )


class _PreparedTracks:
    """Store-local raw index material, not a verified snapshot or a list of eligible IDs."""

    def __init__(self, turns, vectors):
        sessions = [t["date"] for t in turns]
        self.inputs = _track_inputs(turns, sessions)
        self.vectors = _sanitize_vec_2d(vectors, len(turns))
        self.tracks = _build_tracks(turns, sessions, self.vectors, 0.5)
        self.token_rows = _token_rows(turns, [t["id"] for t in turns])

    def matches(self, turns, sessions, vectors, beta):
        if beta != 0.5 or len(turns) != len(self.inputs) or self.inputs != _track_inputs(turns, sessions):
            return False
        if _HAS_NUMPY:
            return self.vectors.shape == vectors.shape and np.array_equal(
                self.vectors.view(np.uint64), vectors.view(np.uint64),
            )
        return self.vectors == vectors


# Set only around the real store's R4 call. No extra public constructor arguments / trust switches.
_prepared_tracks: ContextVar[_PreparedTracks | None] = ContextVar("steno_prepared_tracks", default=None)


MultiPathConfig = MultiPathConfigClean
MultiPathRecallIndex = MultiPathRecallIndexClean
