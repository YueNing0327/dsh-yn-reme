"""Unit and integration tests for reme.twinwake.nextgen_v12 retrieval and ReMe search.py wiring."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from reme.components.file_store.local_file_store import LocalFileStore
from reme.twinwake import search as tw_search
from reme.twinwake.nextgen_v12 import (
    DEFAULT_WEIGHTS_PATH,
    ENV_TOGGLE_NAME,
    MODEL_VERSION,
    MultiPathRecallIndex,
    ReMeTwinWakeV12Adapter,
    clear_v12_snapshot_cache,
    get_v12_snapshot_cache_stats,
    is_v12_retrieval_enabled,
    project_evidence_to_v12_turns,
    reset_v12_adapter,
    run_v12_retrieval_bridge,
)
from reme.twinwake.nextgen_v12 import reme_adapter
from reme.twinwake.projection import Evidence


class _FakeChunk:
    """Minimal FileChunk-compatible object for unit tests."""

    def __init__(
        self,
        chunk_id: str,
        path: str,
        text: str,
        *,
        score: float = 0.5,
        start_line: int = 1,
        end_line: int = 10,
        embedding: list[float] | None = None,
    ) -> None:
        self.id = chunk_id
        self.path = path
        self.text = text
        self.score = score
        self.scores = {"hybrid": score}
        self.start_line = start_line
        self.end_line = end_line
        self.embedding = embedding
        self.metadata: dict[str, Any] = {}

    def model_dump(self, *, exclude_none: bool = True, exclude: set[str] | None = None) -> dict[str, Any]:
        """Serialize chunk metadata matching ReMe FileChunk.model_dump."""
        data: dict[str, Any] = {
            "id": self.id,
            "path": self.path,
            "text": self.text,
            "score": self.score,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }
        if exclude:
            for key in exclude:
                data.pop(key, None)
        if exclude_none:
            data = {k: v for k, v in data.items() if v is not None}
        return data


class _StubLocalStore(LocalFileStore):
    """Lightweight LocalFileStore subclass bypassing disk initialization for search.py wiring tests."""

    def __init__(self, q_vec: list[float] | None = None) -> None:
        self._q_vec = q_vec
        self.file_chunks = {}
        self.keyword_index = None

    async def _get_query_embedding(self, query: str) -> list[float] | None:
        _ = query
        return self._q_vec


class _StubLogger:
    def warning(self, *_args: Any, **_kwargs: Any) -> None:
        """No-op logger."""


class _StubStep:
    SEARCH_SEEN_KEY = "search_seen"

    def __init__(self, store: LocalFileStore) -> None:
        self.file_store = store
        self.app_context = None
        self.logger = _StubLogger()
        self.context = SimpleNamespace(response=SimpleNamespace(answer="", metadata={}))

    def config_value(self, key: str) -> Any:
        """Return minimal config values for daily_dir and session_dir."""
        if key == "daily_dir":
            return "daily"
        if key == "session_dir":
            return "sessions"
        return None

    def _format_scores(self, scores: Any, hybrid: bool) -> str:
        _ = (scores, hybrid)
        return "0.50"


def _make_evidence(
    chunk_id: str,
    path: str,
    text: str,
    *,
    score: float = 0.5,
    first_time: datetime | None = None,
    last_time: datetime | None = None,
    speaker: str | None = "user",
    embedding: list[float] | None = None,
) -> Evidence:
    chunk = _FakeChunk(chunk_id, path, text, score=score, embedding=embedding)
    source = {
        "source_id": chunk_id,
        "path": path,
        "start_line": 1,
        "end_line": 10,
        "turn": None,
        "time": first_time.isoformat() if first_time is not None else None,
        "utterances": [{"text": text, "speaker": speaker}],
    }
    return Evidence(chunk=chunk, source=source, body=text, first_time=first_time, last_time=last_time)


def test_weights_asset_and_env_toggle_defaults() -> None:
    """Bundled 50-tree weights exist and env toggle defaults conservatively to OFF."""
    assert DEFAULT_WEIGHTS_PATH.is_file()
    assert DEFAULT_WEIGHTS_PATH.name == "reranker_tree_v12.json"
    assert is_v12_retrieval_enabled({}) is False
    assert is_v12_retrieval_enabled({ENV_TOGGLE_NAME: "0"}) is False
    assert is_v12_retrieval_enabled({ENV_TOGGLE_NAME: "true"}) is False
    assert is_v12_retrieval_enabled({ENV_TOGGLE_NAME: "1"}) is True


def test_undated_markdown_notes_and_string_ids_bridge_cleanly() -> None:
    """Undated .md notes with arbitrary string IDs must never be dropped or raise Contract errors."""
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    tz_plus8 = timezone(timedelta(hours=8))
    evidence = {
        "note::architecture/cache#L1-L20": _make_evidence(
            "note::architecture/cache#L1-L20",
            "notes/architecture.md",
            "Redis cluster uses Sentinel failover with 5 second election timeout.",
            first_time=None,
            last_time=None,
            speaker=None,
        ),
        "daily::2026-11-05#L1-L15": _make_evidence(
            "daily::2026-11-05#L1-L15",
            "memory/2026-11-05.md",
            "On 2026-11-05 we migrated the PostgreSQL replica to NVMe storage.",
            first_time=None,
            last_time=None,
            speaker=None,
        ),
        "sess::s001#L3-L9": _make_evidence(
            "sess::s001#L3-L9",
            "sessions/s001.jsonl",
            "Reminder: check Sentinel failover threshold before Friday release.",
            first_time=datetime(2026, 12, 20, 18, 30, 0, tzinfo=tz_plus8),
            last_time=datetime(2026, 12, 20, 18, 31, 0, tzinfo=tz_plus8),
            speaker="user",
        ),
    }

    turns, turn_vecs, clean_q_vec, tid_to_cid, cid_to_tid, now_str = project_evidence_to_v12_turns(
        evidence,
        now=now,
        q_vec=None,
    )
    assert len(turns) == 3
    assert turn_vecs is None
    assert clean_q_vec is None
    assert now_str.endswith("Z")
    assert set(tid_to_cid.values()) == set(evidence.keys())
    assert len(cid_to_tid) == 3
    assert all(t["authorized"] is True for t in turns)
    assert all(t["spoken_at"].endswith("Z") and t["known_at"].endswith("Z") for t in turns)
    # Path date extraction populates daily note date deterministically
    daily_turn = next(t for t in turns if tid_to_cid[t["id"]] == "daily::2026-11-05#L1-L15")
    assert daily_turn["date"] == "2026-11-05"

    selected, v12_trace = run_v12_retrieval_bridge(
        query="What is the Sentinel failover election timeout?",
        evidence=evidence,
        native_selected=["daily::2026-11-05#L1-L15"],
        now=now,
        top_k=2,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert v12_trace["v12_enabled"] is True
    assert v12_trace["v12_fallback"] is False
    assert v12_trace["fallback_reason"] is None
    assert v12_trace["pool_size"] == 3
    assert v12_trace["model_version"] == MODEL_VERSION
    assert selected[0] == "note::architecture/cache#L1-L20"
    assert v12_trace["order_changed"] is True


def test_real_search_entry_ab_toggle_changes_returned_order_and_preserves_runtime_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C4: Fixed input through real search.run_search() switching ENV='0' vs '1' must change results."""
    reset_v12_adapter()
    # Evidence B is in full visible `evidence`, NOT in native `fused` (simulating upstream HYBRID_CANDIDATES drop).
    ev_a = _make_evidence(
        "doc::distractor_a",
        "notes/misc_a.md",
        "Weekly lunch menu includes tomato soup and grilled chicken.",
        score=0.90,
        first_time=datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc),
        last_time=datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc),
        embedding=[0.0, 1.0, 0.0, 0.0],
    )
    ev_c = _make_evidence(
        "doc::distractor_c",
        "notes/misc_c.md",
        "Office printer paper tray needs refilling on the third floor.",
        score=0.80,
        first_time=datetime(2026, 12, 2, 9, 0, 0, tzinfo=timezone.utc),
        last_time=datetime(2026, 12, 2, 9, 0, 0, tzinfo=timezone.utc),
        embedding=[0.0, 0.0, 1.0, 0.0],
    )
    ev_b = _make_evidence(
        "doc::target_b",
        "notes/quantum_vault.md",
        "Project Zephyr quantum vault passphrase rotation schedule is every 14 days on Mondays.",
        score=0.10,
        first_time=datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc),
        last_time=datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc),
        embedding=[1.0, 0.0, 0.0, 0.0],
    )
    ev_d = _make_evidence(
        "doc::distractor_d",
        "notes/misc_d.md",
        "Building lobby heating maintenance completed yesterday afternoon.",
        score=0.70,
        first_time=datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc),
        last_time=datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc),
        embedding=[0.0, 0.0, 0.0, 1.0],
    )
    full_evidence = {
        "doc::distractor_a": ev_a,
        "doc::distractor_c": ev_c,
        "doc::target_b": ev_b,
        "doc::distractor_d": ev_d,
    }
    # Native fused only returned A and C (dropped B!)
    native_fused = [ev_a.chunk, ev_c.chunk]
    snapshot_meta = {
        "store_sig": "stub-sig",
        "ordered_sources": [ev_b.source, ev_a.source, ev_c.source, ev_d.source],
        "ordered_hashes": ["h1", "h2", "h3", "h4"],
        "snapshot_cache_hit": False,
        "bm25_rebuilt": False,
    }

    async def _fake_scoped_retrieval(*_args: Any, **_kwargs: Any) -> tuple[Any, ...]:
        return full_evidence, [], [], list(native_fused), snapshot_meta

    async def _fake_core_retrieve(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        # Simulate twinwake_core fallback returning native order when V12 is OFF
        raise RuntimeError("core_disabled_in_unit_test")

    monkeypatch.setattr(tw_search, "_scoped_retrieval", _fake_scoped_retrieval)
    monkeypatch.setattr("reme.twinwake.twinwake_core.retrieve", _fake_core_retrieve)

    query = "What is Project Zephyr quantum vault passphrase rotation schedule?"

    # Run with V12 OFF ('0')
    monkeypatch.setenv(ENV_TOGGLE_NAME, "0")
    step_off = _StubStep(_StubLocalStore(q_vec=[1.0, 0.0, 0.0, 0.0]))
    resp_off = asyncio.run(tw_search.run_search(step_off, query, {}, limit=2, min_score=0.0, tool_context_id=None))
    ids_off = [item["id"] for item in resp_off.metadata["results"]]
    assert ids_off == ["doc::distractor_a", "doc::distractor_c"]
    assert "doc::target_b" not in resp_off.metadata["twinwake"]["selected_source_ids"]
    assert "v12_retrieval" not in resp_off.metadata["twinwake"]["trace"]

    # Run with V12 ON ('1')
    monkeypatch.setenv(ENV_TOGGLE_NAME, "1")
    step_on = _StubStep(_StubLocalStore(q_vec=[1.0, 0.0, 0.0, 0.0]))
    resp_on = asyncio.run(tw_search.run_search(step_on, query, {}, limit=2, min_score=0.0, tool_context_id=None))
    ids_on = [item["id"] for item in resp_on.metadata["results"]]
    v12_trace = resp_on.metadata["twinwake"]["trace"]["v12_retrieval"]

    assert v12_trace["v12_enabled"] is True
    assert v12_trace["v12_fallback"] is False
    assert v12_trace["order_changed"] is True
    assert ids_on != ids_off
    assert ids_on[0] == "doc::target_b"
    assert resp_on.metadata["twinwake"]["selected_source_ids"] == ids_on
    assert resp_on.metadata["twinwake"]["trace"]["selection_path"] == "v12_retrieval"
    assert resp_on.answer != resp_off.answer
    assert "Project Zephyr" in resp_on.answer
    primary_off = resp_off.answer.split("【相邻记忆】", maxsplit=1)[0].split("【最近对话】", maxsplit=1)[0]
    primary_on = resp_on.answer.split("【相邻记忆】", maxsplit=1)[0].split("【最近对话】", maxsplit=1)[0]
    assert "notes/quantum_vault.md" not in primary_off
    assert "notes/quantum_vault.md" in primary_on
    # Ensure l4_pack's top-level runtime_trace was NOT overwritten by V12
    assert resp_on.metadata["runtime_trace"] == resp_on.metadata["assembly"].get("runtime_trace")


def test_isolated_mock_forced_permutation_writeback_through_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """C4: Isolated mock forcing an exact permutation must be written verbatim to response.answer & results."""
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    ev1 = _make_evidence("cid_1", "notes/n1.md", "Alpha marker one.", score=0.9, first_time=now, last_time=now)
    ev2 = _make_evidence("cid_2", "notes/n2.md", "Beta marker two.", score=0.8, first_time=now, last_time=now)
    ev3 = _make_evidence("cid_3", "notes/n3.md", "Gamma marker three.", score=0.7, first_time=now, last_time=now)
    full_evidence = {"cid_1": ev1, "cid_2": ev2, "cid_3": ev3}
    snapshot_meta = {
        "store_sig": "stub-sig",
        "ordered_sources": [ev1.source, ev2.source, ev3.source],
        "ordered_hashes": ["h1", "h2", "h3"],
        "snapshot_cache_hit": False,
        "bm25_rebuilt": False,
    }

    async def _fake_scoped_retrieval(*_args: Any, **_kwargs: Any) -> tuple[Any, ...]:
        return full_evidence, [], [], [ev1.chunk, ev2.chunk, ev3.chunk], snapshot_meta

    class _ForcedPermutationAdapter:
        def retrieve(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            """Return forced permutation [3, 1, 2]."""
            # Force reverse order [3, 1, 2] -> ["cid_3", "cid_1", "cid_2"]
            return {
                "top_k_tids": [3, 1, 2],
                "runtime_trace": {
                    "v12_enabled": True,
                    "v12_fallback": False,
                    "fallback_reason": None,
                    "order_changed": True,
                    "pool_size": 3,
                    "latency_ms": 0.42,
                    "backend": "mock_forced",
                    "model_version": MODEL_VERSION,
                },
            }

    monkeypatch.setattr(tw_search, "_scoped_retrieval", _fake_scoped_retrieval)
    monkeypatch.setattr("reme.twinwake.nextgen_v12.v12_bridge.get_v12_adapter", _ForcedPermutationAdapter)
    monkeypatch.setenv(ENV_TOGGLE_NAME, "1")

    step = _StubStep(_StubLocalStore())
    resp = asyncio.run(tw_search.run_search(step, "marker test", {}, limit=3, min_score=0.0, tool_context_id=None))
    returned_ids = [item["id"] for item in resp.metadata["results"]]
    assert returned_ids == ["cid_3", "cid_1", "cid_2"]
    assert resp.metadata["twinwake"]["selected_source_ids"] == ["cid_3", "cid_1", "cid_2"]
    assert resp.metadata["twinwake"]["trace"]["v12_retrieval"]["order_changed"] is True
    assert resp.metadata["twinwake"]["trace"]["v12_retrieval"]["backend"] == "mock_forced"
    assert "Gamma marker three." in resp.answer
    assert "Alpha marker one." in resp.answer


def test_missing_weights_and_runtime_exception_zero_crash_fallback_and_self_heal(tmp_path: Path) -> None:
    """C5: Missing weights or runtime exceptions must never crash, must fall back honestly, and self-heal."""
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    evidence = {
        "c1": _make_evidence("c1", "notes/c1.md", "First note about solar panels.", first_time=now, last_time=now),
        "c2": _make_evidence("c2", "notes/c2.md", "Second note about wind turbines.", first_time=now, last_time=now),
    }
    native = ["c2", "c1"]

    # 1. Missing weights -> honest fallback preserving native order
    missing_path = tmp_path / "missing_weights.json"
    bad_adapter = ReMeTwinWakeV12Adapter(weights_path=missing_path)
    out_missing, trace_missing = run_v12_retrieval_bridge(
        query="solar panels",
        evidence=evidence,
        native_selected=native,
        now=now,
        top_k=2,
        adapter=bad_adapter,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert out_missing == native
    assert trace_missing["v12_enabled"] is True
    assert trace_missing["v12_fallback"] is True
    assert trace_missing["order_changed"] is False
    assert "model_load_error" in str(trace_missing["fallback_reason"])

    # 2. Self-heal once weights appear at the path (no permanent latch)
    missing_path.write_text(DEFAULT_WEIGHTS_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    out_healed, trace_healed = run_v12_retrieval_bridge(
        query="solar panels",
        evidence=evidence,
        native_selected=native,
        now=now,
        top_k=2,
        adapter=bad_adapter,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert trace_healed["v12_fallback"] is False
    assert trace_healed["fallback_reason"] is None
    assert out_healed[0] == "c1"

    # 3. Runtime exception inside adapter -> zero crash, honest fallback
    class _ExplodingAdapter:
        def retrieve(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            """Simulate runtime exception inside retrieval engine."""
            raise RuntimeError("simulated_engine_crash")

    out_err, trace_err = run_v12_retrieval_bridge(
        query="solar panels",
        evidence=evidence,
        native_selected=native,
        now=now,
        top_k=2,
        adapter=_ExplodingAdapter(),  # type: ignore[arg-type]
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert out_err == native
    assert trace_err["v12_enabled"] is True
    assert trace_err["v12_fallback"] is True
    assert trace_err["order_changed"] is False
    assert "bridge_error:RuntimeError" in str(trace_err["fallback_reason"])


def test_env_off_zero_intrusion_bridge() -> None:
    """When REME_TWINWAKE_V12_RETRIEVAL != '1', bridge returns native_selected verbatim without touching engine."""
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    evidence = {
        "k1": _make_evidence("k1", "notes/k1.md", "Sample text one.", first_time=now, last_time=now),
        "k2": _make_evidence("k2", "notes/k2.md", "Sample text two.", first_time=now, last_time=now),
    }

    class _MustNotBeCalledAdapter:
        def retrieve(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            """Fail test if invoked when env toggle is OFF."""
            raise AssertionError("Adapter must not be called when env toggle is OFF")

    selected, v12_trace = run_v12_retrieval_bridge(
        query="Sample text",
        evidence=evidence,
        native_selected=["k2", "k1"],
        now=now,
        top_k=2,
        adapter=_MustNotBeCalledAdapter(),  # type: ignore[arg-type]
        env={ENV_TOGGLE_NAME: "0"},
    )
    assert selected == ["k2", "k1"]
    assert v12_trace["v12_enabled"] is False
    assert v12_trace["v12_fallback"] is True
    assert v12_trace["fallback_reason"] == "disabled_by_env"
    assert v12_trace["order_changed"] is False


def test_v12_enforces_positive_min_score_and_preserves_equal_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    """Positive min_score must restrict V12 candidates to score-eligible hits; equal threshold is kept."""
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    ev_low = _make_evidence("low", "notes/low.md", "alpha project update", score=0.2, first_time=now, last_time=now)
    ev_eq = _make_evidence("eq", "notes/eq.md", "alpha project milestone", score=0.5, first_time=now, last_time=now)
    full_evidence = {"low": ev_low, "eq": ev_eq}
    snapshot_meta = {
        "store_sig": "stub-sig",
        "ordered_sources": [ev_low.source, ev_eq.source],
        "ordered_hashes": ["h1", "h2"],
        "snapshot_cache_hit": False,
        "bm25_rebuilt": False,
    }

    async def _fake_scoped_retrieval(*_args: Any, **_kwargs: Any) -> tuple[Any, ...]:
        return full_evidence, [], [], [ev_low.chunk, ev_eq.chunk], snapshot_meta

    monkeypatch.setattr(tw_search, "_scoped_retrieval", _fake_scoped_retrieval)
    monkeypatch.setenv(ENV_TOGGLE_NAME, "1")

    # Above all scores -> empty result even with V12 enabled
    step_high = _StubStep(_StubLocalStore())
    resp_high = asyncio.run(tw_search.run_search(step_high, "alpha", {}, limit=5, min_score=1.0, tool_context_id=None))
    assert resp_high.metadata["twinwake"]["selected_source_ids"] == []
    assert resp_high.answer == ""

    # Equal to ev_eq.score -> only ev_eq survives
    step_eq = _StubStep(_StubLocalStore())
    resp_eq = asyncio.run(tw_search.run_search(step_eq, "alpha", {}, limit=5, min_score=0.5, tool_context_id=None))
    assert resp_eq.metadata["twinwake"]["selected_source_ids"] == ["eq"]


def test_v12_bridge_demotes_daily_index_before_limit_one_truncation() -> None:
    """When limit=1 and both a daily index and a note match, V12 bridge must return the note."""
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    ev_idx = _make_evidence(
        "idx",
        "daily/2026-12-10.md",
        "- [[daily/2026-12-10/alpha-note.md]] name: alpha description: alpha project alpha",
        first_time=now,
        last_time=now,
    )
    ev_note = _make_evidence(
        "note",
        "daily/2026-12-10/alpha-note.md",
        "alpha body content",
        first_time=now,
        last_time=now,
    )
    selected, trace = run_v12_retrieval_bridge(
        query="alpha",
        evidence={"idx": ev_idx, "note": ev_note},
        native_selected=["note"],
        now=now,
        top_k=1,
        env={ENV_TOGGLE_NAME: "1"},
        daily_dir="daily",
    )
    assert trace["v12_fallback"] is False
    assert selected == ["note"]


def test_v12_snapshot_cache_hit_parity_and_no_redundant_rrf(monkeypatch: pytest.MonkeyPatch) -> None:
    """Warm queries must reuse cached snapshot, skip redundant native_rrf_fallback, and match cold results."""
    reset_v12_adapter()
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    evidence = {
        "c1": _make_evidence(
            "c1",
            "notes/c1.md",
            "Project Orion telemetry pipeline uses Kafka partitions.",
            first_time=now - timedelta(hours=2),
            last_time=now - timedelta(hours=2),
            embedding=np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float16),  # type: ignore[arg-type]
        ),
        "c2": _make_evidence(
            "c2",
            "notes/c2.md",
            "Cafeteria menu serves pasta on Tuesdays.",
            first_time=now - timedelta(hours=1),
            last_time=now - timedelta(hours=1),
            embedding=np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float16),  # type: ignore[arg-type]
        ),
        "c3": _make_evidence(
            "c3",
            "notes/c3.md",
            "Project Orion Kafka consumer lag alert threshold is 500 messages.",
            first_time=now - timedelta(minutes=30),
            last_time=now - timedelta(minutes=30),
            embedding=np.array([0.8, 0.2, 0.0, 0.0], dtype=np.float16),  # type: ignore[arg-type]
        ),
    }
    q_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    build_calls = 0
    orig_from_subset = MultiPathRecallIndex.from_visible_subset

    def _counting_from_subset(cls: type[MultiPathRecallIndex], *args: Any, **kwargs: Any) -> MultiPathRecallIndex:
        nonlocal build_calls
        build_calls += 1
        return orig_from_subset(*args, **kwargs)

    rrf_calls = 0
    orig_rrf = reme_adapter.native_rrf_fallback

    def _counting_rrf(*args: Any, **kwargs: Any) -> tuple[list[int], int]:
        nonlocal rrf_calls
        rrf_calls += 1
        return orig_rrf(*args, **kwargs)

    monkeypatch.setattr(MultiPathRecallIndex, "from_visible_subset", classmethod(_counting_from_subset))
    monkeypatch.setattr(reme_adapter, "native_rrf_fallback", _counting_rrf)

    sel_cold, trace_cold = run_v12_retrieval_bridge(
        query="Project Orion Kafka",
        evidence=evidence,
        native_selected=["c2", "c1"],
        now=now,
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )
    sel_warm, trace_warm = run_v12_retrieval_bridge(
        query="Project Orion Kafka",
        evidence=evidence,
        native_selected=["c2", "c1"],
        now=now + timedelta(seconds=5),
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )

    assert trace_cold["v12_fallback"] is False
    assert trace_warm["v12_fallback"] is False
    assert trace_cold["snapshot_cache_hit"] is False
    assert trace_warm["snapshot_cache_hit"] is True
    assert sel_cold == sel_warm
    assert build_calls == 1
    assert rrf_calls == 0

    stats = get_v12_snapshot_cache_stats()
    assert stats["size"] == 1
    assert stats["misses"] == 1
    assert stats["hits"] == 1


def test_v12_snapshot_cache_invalidation_and_lru_bound() -> None:
    """Any add/delete/text/vector/scope/seen/time change must invalidate cache; LRU cap must bound size."""
    clear_v12_snapshot_cache()
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    emb_a = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    emb_b = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
    q_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    base_ev = {
        "a": _make_evidence("a", "notes/a.md", "Alpha solar array spec", first_time=now, last_time=now, embedding=emb_a),  # type: ignore[arg-type]
        "b": _make_evidence("b", "notes/b.md", "Beta wind turbine spec", first_time=now, last_time=now, embedding=emb_b),  # type: ignore[arg-type]
    }
    sel1, tr1 = run_v12_retrieval_bridge(
        query="solar array",
        evidence=base_ev,
        native_selected=["b", "a"],
        now=now,
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert tr1["snapshot_cache_hit"] is False
    assert sel1[0] == "a"

    # 1. Add document -> miss
    added_ev = dict(base_ev)
    added_ev["c"] = _make_evidence(
        "c", "notes/c.md", "Gamma hydro turbine spec", first_time=now, last_time=now, embedding=emb_b  # type: ignore[arg-type]
    )
    _, tr_add = run_v12_retrieval_bridge(
        query="solar array",
        evidence=added_ev,
        native_selected=["b", "a"],
        now=now,
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert tr_add["snapshot_cache_hit"] is False

    # 2. Delete / seen filter subset -> miss and deleted cid never returned
    seen_ev = {"b": base_ev["b"]}
    sel_seen, tr_seen = run_v12_retrieval_bridge(
        query="solar array",
        evidence=seen_ev,
        native_selected=["b"],
        now=now,
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert tr_seen["snapshot_cache_hit"] is False
    assert sel_seen == ["b"]

    # 3. Text update on existing chunk ID -> miss
    edited_ev = {
        "a": _make_evidence("a", "notes/a.md", "Unrelated kitchen note", first_time=now, last_time=now, embedding=emb_b),  # type: ignore[arg-type]
        "b": _make_evidence("b", "notes/b.md", "Alpha solar array spec updated", first_time=now, last_time=now, embedding=emb_a),  # type: ignore[arg-type]
    }
    sel_edit, tr_edit = run_v12_retrieval_bridge(
        query="solar array",
        evidence=edited_ev,
        native_selected=["a", "b"],
        now=now,
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert tr_edit["snapshot_cache_hit"] is False
    assert sel_edit[0] == "b"

    # 4. In-place embedding mutation -> miss
    emb_a[0] = 0.25
    _, tr_vec_mut = run_v12_retrieval_bridge(
        query="solar array",
        evidence=base_ev,
        native_selected=["b", "a"],
        now=now,
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert tr_vec_mut["snapshot_cache_hit"] is False

    # 5. Next UTC day rollover -> miss
    _, tr_next_day = run_v12_retrieval_bridge(
        query="solar array",
        evidence=base_ev,
        native_selected=["b", "a"],
        now=now + timedelta(days=1),
        top_k=2,
        q_vec=q_vec,
        env={ENV_TOGGLE_NAME: "1"},
    )
    assert tr_next_day["snapshot_cache_hit"] is False

    # 6. LRU capacity cap (maxsize=8) prevents unbounded growth
    clear_v12_snapshot_cache()
    for i in range(10):
        ev_i = {
            f"doc_{i}": _make_evidence(
                f"doc_{i}",
                f"notes/doc_{i}.md",
                f"Unique corpus item {i}",
                first_time=now,
                last_time=now,
            )
        }
        run_v12_retrieval_bridge(
            query=f"item {i}",
            evidence=ev_i,
            native_selected=[f"doc_{i}"],
            now=now,
            top_k=1,
            env={ENV_TOGGLE_NAME: "1"},
        )
    stats = get_v12_snapshot_cache_stats()
    assert stats["size"] == stats["maxsize"] == 8
    assert stats["evictions"] == 2


def test_search_offloads_v12_bridge_without_blocking_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """search.run_search must run V12 bridge off the asyncio event loop so concurrent tasks keep ticking."""
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    ev1 = _make_evidence("c1", "notes/c1.md", "Async non-blocking test note.", first_time=now, last_time=now)
    full_evidence = {"c1": ev1}
    snapshot_meta = {
        "store_sig": "stub-sig",
        "ordered_sources": [ev1.source],
        "ordered_hashes": ["h1"],
        "snapshot_cache_hit": True,
        "bm25_rebuilt": False,
    }

    async def _fake_scoped_retrieval(*_args: Any, **_kwargs: Any) -> tuple[Any, ...]:
        return full_evidence, [], [], [ev1.chunk], snapshot_meta

    bridge_thread_ids: list[int] = []

    def _slow_bridge(**_kwargs: Any) -> tuple[list[str], dict[str, Any]]:
        bridge_thread_ids.append(threading.get_ident())
        time.sleep(0.15)
        return ["c1"], {
            "v12_enabled": True,
            "v12_fallback": False,
            "fallback_reason": None,
            "order_changed": False,
            "pool_size": 1,
            "latency_ms": 150.0,
            "backend": "mock_slow",
            "model_version": MODEL_VERSION,
            "snapshot_cache_hit": True,
        }

    monkeypatch.setattr(tw_search, "_scoped_retrieval", _fake_scoped_retrieval)
    monkeypatch.setattr(tw_search, "run_v12_retrieval_bridge", _slow_bridge)
    monkeypatch.setenv(ENV_TOGGLE_NAME, "1")

    async def _scenario() -> tuple[int, int]:
        main_tid = threading.get_ident()
        ticks = 0
        done = False

        async def _heartbeat() -> None:
            nonlocal ticks
            while not done:
                await asyncio.sleep(0.01)
                ticks += 1

        hb_task = asyncio.create_task(_heartbeat())
        step = _StubStep(_StubLocalStore())
        resp = await tw_search.run_search(step, "non-blocking", {}, limit=1, min_score=0.0, tool_context_id=None)
        done = True
        await hb_task
        assert resp.metadata["twinwake"]["selected_source_ids"] == ["c1"]
        assert resp.metadata["twinwake"]["trace"]["selection_path"] == "v12_retrieval"
        return main_tid, ticks

    main_tid, ticks = asyncio.run(_scenario())
    assert len(bridge_thread_ids) == 1
    assert bridge_thread_ids[0] != main_tid
    assert ticks >= 3
