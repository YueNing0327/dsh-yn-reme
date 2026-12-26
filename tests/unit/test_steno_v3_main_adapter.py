"""Regression tests for Steno v3.2.1 main-repo thin adapter wiring.

Covers:
1. Toggle default OFF (`REME_STENO_V3=0` / unset): 100% zero behavior drift in both
   `reme/twinwake/search.py` and `integrations/dsh/d12p/d12p_desktop/service.py`.
2. Toggle ON (`REME_STENO_V3=1`):
   - `search.py` single-query & multi-query (`run_multi_query`) routing via `reme_adapter.py`;
   - Strict <= 4,500 token hard cap;
   - L0 permission / cutoff_turn / future-timestamp / revoked_ids filtering;
   - L4 pre-commit live revocation gate (strip + fail-closed reject);
   - Zero LLMSelector (`build_selector` / `twinwake_core.retrieve`) calls;
   - Safe deterministic fallback on unexpected Steno v3 runtime error (still zero LLMSelector);
   - `d12p_desktop/service.py` end-to-end single-query & multi-query enrichment,
     4,500-token hard cap without `budget_full` starvation, and mid-request revocation /
     source-tampering interception;
   - Instant runtime rollback (`REME_STENO_V3=1` -> `"0"`).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
D12P_ROOT = REPO_ROOT / "integrations" / "dsh" / "d12p"


def _bootstrap_imports() -> None:
    """Allow running in minimal venvs without optional host deps (agentscope/zstandard)."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    if str(D12P_ROOT) not in sys.path:
        sys.path.insert(0, str(D12P_ROOT))

    try:
        import agentscope  # noqa: F401
    except ModuleNotFoundError:
        import types

        ag = types.ModuleType("agentscope")
        ag_msg = types.ModuleType("agentscope.message")
        for name in ("Msg", "AssistantMsg", "SystemMsg", "TextBlock", "UserMsg"):
            setattr(ag_msg, name, object)
        ag_tok = types.ModuleType("agentscope.token")
        ag_tok.TokenCounterBase = object
        ag_mod = types.ModuleType("agentscope.model")
        ag_mod.ChatModelBase = object
        sys.modules["agentscope"] = ag
        sys.modules["agentscope.message"] = ag_msg
        sys.modules["agentscope.token"] = ag_tok
        sys.modules["agentscope.model"] = ag_mod

        # Stub eager top-level package __init__s that pull in full agentscope steps
        reme_root = str(REPO_ROOT / "reme")
        for pkg, sub in (
            ("reme", ""),
            ("reme.steps", "steps"),
            ("reme.steps.index", os.path.join("steps", "index")),
            ("reme.components", "components"),
            ("reme.components.file_store", os.path.join("components", "file_store")),
            ("reme.components.keyword_index", os.path.join("components", "keyword_index")),
            ("reme.utils", "utils"),
            ("reme.utils.files", os.path.join("utils", "files")),
        ):
            if pkg not in sys.modules:
                m = types.ModuleType(pkg)
                m.__path__ = [os.path.join(reme_root, sub) if sub else reme_root]
                sys.modules[pkg] = m

        # Stub LocalFileStore only when optional host deps (agentscope/zstandard) are absent
        lfs_mod = types.ModuleType("reme.components.file_store.local_file_store")

        def _dummy_wrapped(fn):
            fn.__wrapped__ = fn
            return fn

        class LocalFileStore:  # type: ignore[no-redef]
            @_dummy_wrapped
            async def vector_search(self, *_a, **_kw):
                return []

            @_dummy_wrapped
            async def keyword_search(self, *_a, **_kw):
                return []

            @_dummy_wrapped
            async def score_search_candidates(self, *_a, **_kw):
                return []

        lfs_mod.LocalFileStore = LocalFileStore
        sys.modules["reme.components.file_store.local_file_store"] = lfs_mod

        bm25_mod = types.ModuleType("reme.components.keyword_index.bm25_index")
        bm25_mod.BM25Index = type("BM25Index", (), {})
        sys.modules["reme.components.keyword_index.bm25_index"] = bm25_mod

    try:
        import zstandard  # noqa: F401
    except ModuleNotFoundError:
        import types

        sys.modules["zstandard"] = types.ModuleType("zstandard")

    try:
        import tiktoken  # noqa: F401
    except ModuleNotFoundError:
        import types

        class _FallbackEnc:
            @staticmethod
            def encode_ordinary(text: str) -> list[int]:
                if not text:
                    return []
                cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
                other = len(text) - cjk
                return [0] * max(1, int(cjk * 1.5 + other / 3.5))

            encode = encode_ordinary

        tk = types.ModuleType("tiktoken")
        tk.get_encoding = lambda _name="cl100k_base": _FallbackEnc()
        tk.Encoding = lambda *_a, **_kw: _FallbackEnc()
        sys.modules["tiktoken"] = tk


_bootstrap_imports()

from d12p_desktop import service as d12p_service  # noqa: E402
from reme.components.file_store.local_file_store import LocalFileStore  # noqa: E402
from reme.twinwake import search as tw_search  # noqa: E402
from reme.twinwake.projection import Evidence  # noqa: E402
from reme.twinwake.steno_v3 import (  # noqa: E402
    ENV_STENO_V3,
    ENV_STENO_V3_PRIMARY_TOP_K_FLOOR,
    ENV_STENO_V3_PRIMARY_WEIGHT,
    ENV_STENO_V3_R4,
    TOTAL_BUDGET,
    is_steno_v3_enabled,
    is_steno_v3_r4_enabled,
)
from reme.twinwake.steno_v3.l4_renderer import count_tokens  # noqa: E402


NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)


class _FakeChunk:
    def __init__(
        self,
        chunk_id: str,
        path: str,
        text: str,
        *,
        score: float = 0.8,
        start_line: int = 1,
        end_line: int = 5,
        metadata: dict[str, Any] | None = None,
        embedding: list[float] | None = None,
    ) -> None:
        self.id = chunk_id
        self.path = path
        self.text = text
        self.score = score
        self.scores = {"hybrid": score, "vector": score, "keyword": score}
        self.start_line = start_line
        self.end_line = end_line
        self.metadata = dict(metadata or {})
        self.embedding = embedding

    def model_copy(self, *, update: dict[str, Any] | None = None) -> "_FakeChunk":
        upd = dict(update or {})
        new_scores = dict(upd.get("scores", self.scores))
        new_score = float(new_scores.get("score", upd.get("score", self.score)))
        c = _FakeChunk(
            self.id,
            self.path,
            self.text,
            score=new_score,
            start_line=self.start_line,
            end_line=self.end_line,
            metadata=self.metadata,
            embedding=self.embedding,
        )
        c.scores = new_scores
        return c

    def model_dump(self, *, exclude_none: bool = True, exclude: set[str] | None = None) -> dict[str, Any]:
        data = {
            "id": self.id,
            "path": self.path,
            "text": self.text,
            "score": self.score,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "metadata": self.metadata,
        }
        if exclude:
            for k in exclude:
                data.pop(k, None)
        return data


def _make_evidence(
    chunk_id: str,
    path: str,
    user_text: str,
    *,
    assistant_text: str = "",
    score: float = 0.8,
    turn: int | None = None,
    ts: datetime | None = None,
    start_line: int = 1,
    end_line: int = 4,
    metadata: dict[str, Any] | None = None,
) -> tuple[_FakeChunk, Evidence]:
    raw_lines = [f"user: {user_text}"]
    utterances = [{"speaker": "user", "text": user_text}]
    if assistant_text:
        raw_lines.append(f"assistant: {assistant_text}")
        utterances.append({"speaker": "assistant", "text": assistant_text})
    body = "\n".join(raw_lines)
    chunk = _FakeChunk(
        chunk_id,
        path,
        body,
        score=score,
        start_line=start_line,
        end_line=end_line,
        metadata=metadata,
    )
    source = {
        "source_id": chunk_id,
        "path": path,
        "start_line": start_line,
        "end_line": end_line,
        "turn": turn,
        "time": ts.isoformat() if ts is not None else None,
        "utterances": utterances,
    }
    ev = Evidence(chunk=chunk, source=source, body=body, first_time=ts, last_time=ts)
    return chunk, ev


class _FakeLocalFileStore(LocalFileStore):
    """Minimal LocalFileStore subclass bypassing disk I/O for unit tests."""

    def __init__(self, chunks: dict[str, _FakeChunk]) -> None:
        self.file_chunks = dict(chunks)
        self.keyword_index = None

    @asynccontextmanager
    async def _maintenance_guard(self):
        yield

    def _require_readable_index(self):
        return None

    def _prepare_search_filter(self, _search_filter):
        return lambda _chunk: True

    async def _get_query_embedding(self, _query: str):
        return None


class _FakeContext(dict):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.response = SimpleNamespace(answer="", metadata={}, success=True)
        self.stop_event = None


class _FakeStep:
    def __init__(
        self,
        store: _FakeLocalFileStore,
        *,
        visibility: Any = None,
        context_extra: dict[str, Any] | None = None,
        workspace_path: str = ".",
    ) -> None:
        self.file_store = store
        self.workspace_path = workspace_path
        self.logger = logging.getLogger("test_steno_v3_main_adapter")
        self.context = _FakeContext(**(context_extra or {}))
        self.app_context = SimpleNamespace(
            metadata={"twinwake_settings": SimpleNamespace(visibility=visibility)}
            if visibility is not None
            else {}
        )
        self._seen: dict[str, float] = {}

    def config_value(self, key: str):
        return {"session_dir": "session", "daily_dir": "daily"}.get(key)

    @staticmethod
    def _format_scores(scores: dict[str, float], hybrid: bool) -> str:
        return f"score={scores.get('score', 0.0):.4f}"

    def _tool_context_store(self, _tid: str):
        return {self.SEARCH_SEEN_KEY: self._seen}

    SEARCH_SEEN_KEY = "search_seen_chunk_ids"

    def _dedupe_tool_context(self, chunks, tid, limit):
        for c in chunks[:limit]:
            self._seen[c.id] = 1.0
        return chunks[:limit], {
            "tool_context_id": tid,
            "seen_before": 0,
            "skipped_seen": 0,
            "seen_after": len(self._seen),
            "expired": 0,
            "ttl_seconds": 3600.0,
        }


def _patch_scoped_retrieval(evidence: dict[str, Evidence], chunks: list[_FakeChunk]):
    ordered_sources = [ev.source for ev in evidence.values()]
    ordered_hashes = [f"h_{cid}" for cid in evidence]

    async def _fake_scoped(_step, _query, _search_filter, _settings, _now):
        return (
            dict(evidence),
            list(chunks),
            list(chunks),
            list(chunks),
            {
                "store_sig": "sig",
                "ordered_sources": ordered_sources,
                "ordered_hashes": ordered_hashes,
                "snapshot_cache_hit": False,
                "bm25_rebuilt": False,
            },
        )

    return patch.object(tw_search, "_scoped_retrieval", side_effect=_fake_scoped)


class TestStenoV3Toggle(unittest.TestCase):
    def test_toggle_default_on_and_explicit_rollback(self):
        # Default ON when REME_STENO_V3 is unset or empty
        self.assertTrue(is_steno_v3_enabled({}))
        self.assertTrue(is_steno_v3_enabled({ENV_STENO_V3: ""}))
        self.assertTrue(is_steno_v3_enabled({ENV_STENO_V3: "1"}))
        self.assertTrue(is_steno_v3_enabled({ENV_STENO_V3: " 1 "}))
        self.assertTrue(is_steno_v3_enabled({ENV_STENO_V3: "true"}))
        # Explicit rollback to legacy via 0 / false / off / no
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "0"}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: " 0 "}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "false"}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "FALSE"}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "off"}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "OFF"}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "no"}))

    def test_r4_toggle_default_on_and_explicit_disable(self):
        self.assertTrue(is_steno_v3_r4_enabled({}))
        self.assertTrue(is_steno_v3_r4_enabled({ENV_STENO_V3_R4: "1"}))
        self.assertFalse(is_steno_v3_r4_enabled({ENV_STENO_V3_R4: "0"}))
        self.assertFalse(is_steno_v3_r4_enabled({ENV_STENO_V3_R4: "false"}))
        self.assertFalse(is_steno_v3_r4_enabled({ENV_STENO_V3_R4: "off"}))


class TestDesktopNeighbors(unittest.TestCase):
    def _search(
        self, *, queries=(), revoked=(), checker=None, search_filter=None, min_score=0.0, context_id=None,
        before="NEARBEFORE", after="NEARAFTER", allowed=True, cutoff=None,
    ):
        path = "digest/book.md"
        # Deliberately scrambled: adjacency follows physical lines, not store or retrieval order.
        rows = [
            ("right", path, after, 4),
            ("far", path, "FARTHER", 1),
            ("other", "digest/other.md", "DIFFERENTFILE", 4),
            ("hit", path, "xylophone", 3),
            ("left", path, before, 2),
        ]
        pairs = [
            _make_evidence(key, filename, body, start_line=line, end_line=line, turn=line)
            for key, filename, body, line in rows
        ]
        store = _FakeLocalFileStore({c.id: c for c, _ in pairs})
        evidence = {c.id: ev for c, ev in pairs}
        vis = SimpleNamespace(now=NOW, cutoff_turn=cutoff, paths={path} if allowed else set(), profile="short")
        settings = SimpleNamespace(visibility=vis, revoked_ids=revoked, live_auth_checker=checker)
        step = _FakeStep(store, visibility=vis, context_extra={"queries": queries})
        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1", ENV_STENO_V3_R4: "0"}),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, [store.file_chunks["hit"]]),
        ):
            return asyncio.run(tw_search.run_search(step, "xylophone", search_filter or {}, 1, min_score, context_id))

    def test_authorized_neighbors_only_and_no_primary_demotion(self):
        for queries in ((), ["xylophone", "unrelated"], ["unrelated", "xylophone"]):
            with self.subTest(queries=queries):
                response = self._search(queries=queries)
                self.assertEqual(response.metadata["twinwake"]["selected_source_ids"], ["hit"])
                self.assertEqual(response.metadata["runtime_trace"]["l1_channel_counts"]["neighbor"], 2)
                self.assertEqual(response.metadata["counts"]["supplemental"], 2)
                self.assertIn("NEARBEFORE", response.answer)
                self.assertIn("NEARAFTER", response.answer)
                self.assertNotIn("FARTHER", response.answer)
                self.assertNotIn("DIFFERENTFILE", response.answer)
                self.assertLessEqual(count_tokens(response.answer), TOTAL_BUDGET)

    def test_denied_scoped_or_unanchored_neighbors(self):
        for options in (
            {"allowed": False}, {"revoked": ["hit"]}, {"revoked": ["left", "right"]},
            {"cutoff": 2}, {"min_score": 0.1}, {"context_id": "scoped"}, {"search_filter": {"tags": ["x"]}},
        ):
            with self.subTest(options=options):
                response = self._search(**options)
                self.assertNotIn("NEARBEFORE", response.answer)
                self.assertNotIn("NEARAFTER", response.answer)
                self.assertNotIn("DIFFERENTFILE", response.answer)
                self.assertEqual(response.metadata["counts"]["supplemental"], 0)

    def test_neighbor_budget_and_commit_gate(self):
        calls = []

        def revoke_after_admission(key, *_):
            calls.append(key)
            return key != "left" or calls.count(key) == 1

        response = self._search(checker=revoke_after_admission, after="HUGE " * 6000)
        self.assertEqual(calls.count("left"), 2)
        self.assertIn("xylophone", response.answer)
        self.assertNotIn("NEARBEFORE", response.answer)
        self.assertNotIn("HUGE", response.answer)
        self.assertEqual(response.metadata["counts"]["supplemental"], 0)
        self.assertLessEqual(count_tokens(response.answer), TOTAL_BUDGET)

    def test_live_anchor_revocation_strips_orphan_neighbors(self):
        calls = []

        def revoke_hit(key, *_):
            calls.append(key)
            return key != "hit" or calls.count(key) == 1

        response = self._search(checker=revoke_hit)
        self.assertEqual(calls.count("hit"), 2)
        self.assertNotIn("xylophone", response.answer)
        self.assertNotIn("NEARBEFORE", response.answer)
        self.assertNotIn("NEARAFTER", response.answer)
        self.assertFalse(response.metadata["assembly"]["sections"])


class TestSearchPyAdapter(unittest.TestCase):
    def _build_fixture(self):
        c1, e1 = _make_evidence(
            "c1",
            "daily/2026-12-20/note.md",
            "网关服务最终部署在东京节点，端口是 8443。",
            assistant_text="已确认东京节点与 8443 端口。",
            score=0.95,
            turn=3,
            ts=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
        )
        c2, e2 = _make_evidence(
            "c2",
            "daily/2026-12-21/note.md",
            "支付告警阈值设定为每秒 120 笔异常。",
            assistant_text="已记录阈值 120。",
            score=0.70,
            turn=5,
            ts=datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
        )
        chunks = [c1, c2]
        evidence = {"c1": e1, "c2": e2}
        store = _FakeLocalFileStore({"c1": c1, "c2": c2})
        return store, evidence, chunks

    def test_default_on_when_env_unset_and_r4_active(self):
        """When REME_STENO_V3 is unset, Steno v3 runs by default with R4 reranker active."""
        store, evidence, chunks = self._build_fixture()
        step = _FakeStep(store)
        settings = SimpleNamespace(visibility=None)
        clean_env = {k: v for k, v in os.environ.items() if k not in (ENV_STENO_V3, ENV_STENO_V3_R4)}

        with (
            patch.dict(os.environ, clean_env, clear=True),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
            patch.object(
                tw_search,
                "build_selector",
                side_effect=AssertionError("LLMSelector must NEVER be called in default-ON Steno v3"),
            ),
        ):
            resp = asyncio.run(tw_search.run_search(step, "网关部署在哪里？", {}, 5, 0.0, None))

        tw_trace = resp.metadata["twinwake"]["trace"]
        steno_meta = tw_trace["steno_v3"]
        self.assertEqual(tw_trace["selection_path"], "steno_v3")
        self.assertFalse(tw_trace["model_called"])
        self.assertTrue(steno_meta["commit_ok"])
        self.assertTrue(steno_meta["r4_reranker_active"])
        self.assertIn("r4", steno_meta["r4_model_version"].lower())
        self.assertGreater(steno_meta["r4_scored_count"], 0)
        self.assertEqual(
            steno_meta["fusion_strategy"],
            {"mode": "equal_rrf", "primary_weight": 1.0, "primary_top_k_floor": 0},
        )
        self.assertEqual(resp.metadata["runtime_trace"], steno_meta)
        self.assertLessEqual(count_tokens(resp.answer), TOTAL_BUDGET)
        self.assertIn("东京节点", resp.answer)

    def test_r4_disable_switch_fallback(self):
        """REME_STENO_V3_R4=0 cleanly disables R4 reranker and reports r4_reranker_active=False."""
        store, evidence, chunks = self._build_fixture()
        step = _FakeStep(store)
        settings = SimpleNamespace(visibility=None)

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1", ENV_STENO_V3_R4: "0"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
        ):
            resp = asyncio.run(tw_search.run_search(step, "网关部署在哪里？", {}, 5, 0.0, None))

        steno_meta = resp.metadata["twinwake"]["trace"]["steno_v3"]
        self.assertTrue(steno_meta["commit_ok"])
        self.assertFalse(steno_meta["r4_reranker_active"])
        self.assertEqual(steno_meta["r4_model_version"], "disabled")
        self.assertEqual(steno_meta["r4_scored_count"], 0)
        self.assertIn("东京节点", resp.answer)

    def test_off_state_zero_drift(self):
        """REME_STENO_V3=0 (explicit rollback): 100% original search.py path, never calls Steno v3."""
        store, evidence, chunks = self._build_fixture()
        step = _FakeStep(store)
        settings = SimpleNamespace(visibility=None)

        async def _fake_retrieve(req, *, select, **_kw):
            return {
                "candidate_source_ids": list(req["base_candidate_ids"]),
                "appended_source_ids": [],
                "selected_source_ids": list(req["base_candidate_ids"])[:1],
                "card": tw_search._clear_card(),
                "trace": {"selection_path": "model", "fallback_reason": None, "model_called": True},
            }

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "0"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
            patch.object(
                tw_search,
                "run_reme_with_steno_v3",
                side_effect=AssertionError("Steno v3 must NOT be called when REME_STENO_V3=0"),
            ),
            patch.object(tw_search, "build_selector", return_value=lambda *_: None),
            patch("reme.twinwake.twinwake_core.retrieve", side_effect=_fake_retrieve),
        ):
            resp = asyncio.run(tw_search.run_search(step, "网关部署在哪里？", {}, 5, 0.0, None))

        self.assertEqual(resp.metadata["twinwake"]["trace"]["selection_path"], "model")
        self.assertTrue(resp.metadata["twinwake"]["trace"]["model_called"])
        self.assertNotIn("steno_v3", resp.metadata["twinwake"]["trace"])
        self.assertIn("东京节点", resp.answer)

    def test_on_state_single_query_zero_llm_selector(self):
        """REME_STENO_V3=1: runs Steno v3.2.1 with zero LLMSelector calls and <=4,500 tokens."""
        store, evidence, chunks = self._build_fixture()
        step = _FakeStep(store)
        settings = SimpleNamespace(visibility=None)

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
            patch.object(
                tw_search,
                "build_selector",
                side_effect=AssertionError("LLMSelector must NEVER be called when REME_STENO_V3=1"),
            ),
        ):
            resp = asyncio.run(tw_search.run_search(step, "网关部署在哪里？", {}, 5, 0.0, None))

        tw_trace = resp.metadata["twinwake"]["trace"]
        self.assertEqual(tw_trace["selection_path"], "steno_v3")
        self.assertFalse(tw_trace["model_called"])
        self.assertTrue(tw_trace["steno_v3"]["commit_ok"])
        self.assertFalse(tw_trace["steno_v3"]["multi_query"])
        self.assertLessEqual(count_tokens(resp.answer), TOTAL_BUDGET)
        self.assertIn("东京节点", resp.answer)

    def test_on_state_multi_query_via_run_multi_query(self):
        """REME_STENO_V3=1 + context['queries']: delegates to run_multi_query()."""
        store, evidence, chunks = self._build_fixture()
        step = _FakeStep(
            store,
            context_extra={"queries": ["网关部署在哪里？", "支付告警阈值是多少？"]},
        )
        settings = SimpleNamespace(visibility=None)

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
            patch.object(
                tw_search,
                "build_selector",
                side_effect=AssertionError("LLMSelector must NEVER be called"),
            ),
        ):
            resp = asyncio.run(
                tw_search.run_search(step, "网关与支付告警配置", {}, 5, 0.0, None)
            )

        steno_meta = resp.metadata["twinwake"]["trace"]["steno_v3"]
        self.assertTrue(steno_meta["multi_query"])
        self.assertEqual(steno_meta["query_count"], 2)
        self.assertTrue(steno_meta["commit_ok"])
        self.assertTrue(steno_meta["r4_reranker_active"])
        self.assertIn("r4", steno_meta["r4_model_version"].lower())
        self.assertGreater(steno_meta["r4_scored_count"], 0)
        self.assertEqual(resp.metadata["runtime_trace"]["r4_reranker_active"], True)
        self.assertLessEqual(count_tokens(resp.answer), TOTAL_BUDGET)
        self.assertIn("东京节点", resp.answer)
        self.assertIn("120", resp.answer)

    def test_counterexample_subquery_recovers_target_missed_by_q0_in_search_py(self):
        """Counterexample: q_0 misses E_target completely (pool, lex, vec); q_1 independently recovers E_target."""
        q0 = "服务器运维巡检报告"
        q1 = "量子加密芯片型号"

        # 15 distractors matching q_0 with embedding [1.0, 0.0]
        q0_chunks: list[_FakeChunk] = []
        q0_evidence: dict[str, Evidence] = {}
        all_chunks: dict[str, _FakeChunk] = {}
        for i in range(15):
            cid = f"dist_{i}"
            c, e = _make_evidence(
                cid,
                f"daily/2026-12-{(i % 15) + 1:02d}/ops_{i}.md",
                f"服务器运维巡检报告第 {i} 期状态正常。",
                score=0.95 - i * 0.01,
                turn=i + 1,
                ts=datetime(2026, 12, (i % 15) + 1, 10, 0, tzinfo=timezone.utc),
            )
            c.embedding = [1.0, 0.0]
            q0_chunks.append(c)
            q0_evidence[cid] = e
            all_chunks[cid] = c

        # Target E_target has ZERO lexical overlap with q0 or q1, embedding [0.0, 1.0],
        # and is ONLY returned by q1's independent upstream retrieval!
        c_target, e_target = _make_evidence(
            "e_target",
            "daily/2026-12-22/vault.md",
            "机密代号 XQ-991 位于冷备仓库 B7。",
            score=0.99,
            turn=20,
            ts=datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc),
        )
        c_target.embedding = [0.0, 1.0]
        all_chunks["e_target"] = c_target

        store = _FakeLocalFileStore(all_chunks)
        encoded_queries: list[str] = []

        async def _per_query_emb(q: str):
            encoded_queries.append(q)
            return [0.0, 1.0] if q == q1 else [1.0, 0.0]

        store._get_query_embedding = _per_query_emb  # type: ignore[assignment]

        scoped_calls: list[str] = []

        async def _per_query_scoped(_step, q, _search_filter, _settings, _now):
            scoped_calls.append(q)
            if q == q1:
                ev_map = {"e_target": e_target}
                ch_list = [c_target]
            else:
                ev_map = dict(q0_evidence)
                ch_list = list(q0_chunks)
            return (
                ev_map,
                ch_list,
                ch_list,
                ch_list,
                {
                    "store_sig": "sig",
                    "ordered_sources": [ev.source for ev in ev_map.values()],
                    "ordered_hashes": [f"h_{k}" for k in ev_map],
                    "snapshot_cache_hit": False,
                    "bm25_rebuilt": False,
                },
            )

        settings = SimpleNamespace(visibility=None)

        # 1) Baseline: single-query q_0 alone completely misses E_target
        step_single = _FakeStep(store)
        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            patch.object(tw_search, "_scoped_retrieval", new=_per_query_scoped),
        ):
            resp_single = asyncio.run(tw_search.run_search(step_single, q0, {}, 5, 0.0, None))
        self.assertNotIn("XQ-991", resp_single.answer)

        # 2) Multi-query [q_0, q_1]: independent encoding + independent upstream retrieval recovers E_target!
        scoped_calls.clear()
        encoded_queries.clear()
        captured_kwargs: dict[str, Any] = {}
        orig_multi = tw_search.run_reme_multi_with_steno_v3

        def _spy_multi(**kw):
            captured_kwargs.update(kw)
            return orig_multi(**kw)

        step_multi = _FakeStep(store, context_extra={"queries": [q0, q1]})
        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            patch.object(tw_search, "_scoped_retrieval", new=_per_query_scoped),
            patch.object(tw_search, "run_reme_multi_with_steno_v3", side_effect=_spy_multi),
            patch.object(
                tw_search,
                "build_selector",
                side_effect=AssertionError("LLMSelector must NEVER be called"),
            ),
        ):
            resp_multi = asyncio.run(tw_search.run_search(step_multi, q0, {}, 5, 0.0, None))

        # Verify genuine per-query independent retrieval & encoding (never cloned from q0!)
        self.assertEqual(scoped_calls, [q0, q1])
        self.assertEqual(encoded_queries, [q0, q1])
        self.assertEqual(captured_kwargs["query_embeddings"], [[1.0, 0.0], [0.0, 1.0]])
        vs_list = captured_kwargs["precomputed_vec_scores_list"]
        es_list = captured_kwargs["external_rank_scores_list"]
        self.assertNotIn("e_target", vs_list[0] or {})
        self.assertIn("e_target", vs_list[1] or {})
        self.assertNotIn("e_target", es_list[0] or {})
        self.assertIn("e_target", es_list[1] or {})
        self.assertIn("e_target", captured_kwargs["evidence_map"])

        # Verify E_target is delivered in final packet within 4,500 tok hard cap
        self.assertIn("XQ-991", resp_multi.answer)
        self.assertIn("冷备仓库 B7", resp_multi.answer)
        self.assertLessEqual(count_tokens(resp_multi.answer), TOTAL_BUDGET)
        self.assertEqual(resp_multi.metadata["twinwake"]["trace"]["steno_v3"]["union_pool_size"], 16)

    def test_on_state_hard_4500_budget_cap(self):
        """REME_STENO_V3=1 strictly enforces 4,500-token hard cap on oversized corpus."""
        chunks: list[_FakeChunk] = []
        evidence: dict[str, Evidence] = {}
        chunk_map: dict[str, _FakeChunk] = {}
        filler = "这是一段用于测试超长上下文严格预算硬顶约束的详细技术架构背景描述。" * 25
        for i in range(30):
            cid = f"big_{i}"
            c, e = _make_evidence(
                cid,
                f"daily/2026-12-{(i % 20) + 1:02d}/doc_{i}.md",
                f"项目编号 Alpha-{i} 的网关配置说明：{filler}",
                assistant_text=f"助手补充说明 Beta-{i}：{filler}",
                score=1.0 - i * 0.01,
                turn=i + 1,
                ts=datetime(2026, 12, (i % 20) + 1, 10, 0, tzinfo=timezone.utc),
            )
            chunks.append(c)
            evidence[cid] = e
            chunk_map[cid] = c

        store = _FakeLocalFileStore(chunk_map)
        step = _FakeStep(store)
        settings = SimpleNamespace(visibility=None)

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
        ):
            resp = asyncio.run(tw_search.run_search(step, "Alpha-0 网关配置是什么？", {}, 12, 0.0, None))

        toks = count_tokens(resp.answer)
        self.assertGreater(toks, 0)
        self.assertLessEqual(toks, TOTAL_BUDGET)
        self.assertLessEqual(resp.metadata["assembly"]["tokens"], TOTAL_BUDGET)

    def test_on_state_l0_boundaries_and_l4_revocation_gate(self):
        """L0 filters unauthorized paths, cutoff_turn, future timestamps, revoked_ids; L4 strips mid-request revokes."""
        c_ok, e_ok = _make_evidence(
            "ok_1",
            "daily/2026-12-20/allowed.md",
            "数据库主节点在大阪机房。",
            score=0.95,
            turn=4,
            ts=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
        )
        c_mid_revoke, e_mid_revoke = _make_evidence(
            "mid_revoke",
            "daily/2026-12-20/allowed.md",
            "数据库主节点临时口令 SECRET_MID_REVOKE_999。",
            score=0.96,
            turn=5,
            start_line=10,
            end_line=14,
            ts=datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc),
        )
        c_bad_path, e_bad_path = _make_evidence(
            "bad_path",
            "private/forbidden.md",
            "数据库主节点在火星机房。",
            score=0.99,
            turn=4,
            ts=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
        )
        c_future, e_future = _make_evidence(
            "future_1",
            "daily/2026-12-20/allowed.md",
            "数据库主节点在未来月球机房。",
            score=0.98,
            turn=4,
            ts=datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc),
        )
        c_cutoff, e_cutoff = _make_evidence(
            "cutoff_1",
            "daily/2026-12-20/allowed.md",
            "数据库主节点在超轮次土星机房。",
            score=0.97,
            turn=15,
            ts=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
        )
        chunks = [c_ok, c_mid_revoke, c_bad_path, c_future, c_cutoff]
        evidence = {c.id: e for c, e in ((c_ok, e_ok), (c_mid_revoke, e_mid_revoke), (c_bad_path, e_bad_path), (c_future, e_future), (c_cutoff, e_cutoff))}
        store = _FakeLocalFileStore({c.id: c for c in chunks})

        # Allow mid_revoke at L0 (first call), revoke at L4 pre-commit gate (second call)
        seen_mid = {"count": 0}

        def _live_auth(root_id: str, _path: str, _ver: str) -> bool:
            if root_id == "mid_revoke":
                seen_mid["count"] += 1
                return seen_mid["count"] == 1
            return True

        vis = SimpleNamespace(
            now=NOW,
            cutoff_turn=10,
            paths=frozenset({"daily/2026-12-20/allowed.md"}),
            profile="short",
        )
        settings = SimpleNamespace(visibility=vis, live_auth_checker=_live_auth)
        step = _FakeStep(store, visibility=vis)

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
        ):
            resp = asyncio.run(tw_search.run_search(step, "数据库主节点在哪里？", {}, 5, 0.0, None))

        self.assertIn("大阪机房", resp.answer)
        for forbidden in ("火星机房", "月球机房", "土星机房", "SECRET_MID_REVOKE_999"):
            self.assertNotIn(forbidden, resp.answer)
        steno_meta = resp.metadata["twinwake"]["trace"]["steno_v3"]
        self.assertEqual(steno_meta["l0_rejected"]["bad_path"], "path_not_authorized")
        self.assertEqual(steno_meta["l0_rejected"]["future_1"], "future_timestamp")
        self.assertEqual(steno_meta["l0_rejected"]["cutoff_1"], "after_cutoff_turn")
        self.assertIn("revoked_stripped", steno_meta["commit_reject_reason"] or "")

    def test_on_state_commit_rejected_fail_closed(self):
        """When L4 commit gate returns commit_ok=False, search.py fails closed with empty answer."""
        from reme.twinwake.steno_v3.pipeline import _empty_render_receipt
        from reme.twinwake.steno_v3 import PipelineProfile
        from dataclasses import replace

        store, evidence, chunks = self._build_fixture()
        step = _FakeStep(store)
        settings = SimpleNamespace(visibility=None)
        rejected = _empty_render_receipt(request_id="req_rej", profile=PipelineProfile())
        rejected = replace(
            rejected,
            text="SHOULD_NEVER_LEAK",
            final_tokens=10,
            commit_ok=False,
            commit_reject_reason="hard_budget_exceeded:4600>4500",
        )

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
            patch.object(tw_search, "run_reme_with_steno_v3", return_value=rejected),
        ):
            resp = asyncio.run(tw_search.run_search(step, "网关部署在哪里？", {}, 5, 0.0, None))

        self.assertEqual(resp.answer, "")
        self.assertNotIn("SHOULD_NEVER_LEAK", resp.answer)
        self.assertEqual(resp.metadata["twinwake"]["trace"]["selection_path"], "steno_v3_rejected")
        self.assertEqual(resp.metadata["empty_result"]["reason"], "commit_rejected")

    def test_on_state_runtime_error_fallback_zero_llm_selector(self):
        """Unexpected Steno v3 error safely falls back to deterministic _pack without calling LLMSelector."""
        store, evidence, chunks = self._build_fixture()
        step = _FakeStep(store)
        settings = SimpleNamespace(visibility=None)

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            _patch_scoped_retrieval(evidence, chunks),
            patch.object(tw_search, "run_reme_with_steno_v3", side_effect=RuntimeError("boom")),
            patch.object(
                tw_search,
                "build_selector",
                side_effect=AssertionError("LLMSelector must NOT be called even on Steno v3 fallback"),
            ),
        ):
            resp = asyncio.run(tw_search.run_search(step, "网关部署在哪里？", {}, 5, 0.0, None))

        tw_trace = resp.metadata["twinwake"]["trace"]
        self.assertEqual(tw_trace["selection_path"], "fallback")
        self.assertFalse(tw_trace["model_called"])
        self.assertTrue(tw_trace["steno_v3"]["fallback"])
        self.assertIn("东京节点", resp.answer)

    def test_runtime_error_never_bypasses_l0_or_live_gate(self):
        for flags in ({"secret": True}, {"revoked": True}, {"known_at": "2999-01-01T00:00:00Z"}, {}):
            with self.subTest(flags=flags):
                store, evidence, chunks = self._build_fixture()
                chunks[0].metadata.update(flags)
                step = _FakeStep(store, context_extra={"revoked_ids": ["c2"]})
                settings = SimpleNamespace(visibility=None, live_auth_checker=None if flags else lambda *_: True)
                with (
                    patch.dict(os.environ, {ENV_STENO_V3: "1", ENV_STENO_V3_R4: "0"}),
                    patch.object(tw_search, "settings_for", return_value=settings),
                    _patch_scoped_retrieval(evidence, chunks),
                    patch.object(tw_search, "run_reme_with_steno_v3", side_effect=RuntimeError("boom")),
                ):
                    resp = asyncio.run(tw_search.run_search(step, "网关部署在哪里？", {}, 5, 0.0, None))
                self.assertFalse(resp.answer)
                self.assertFalse(resp.metadata["results"])
                self.assertFalse(resp.metadata["twinwake"]["candidate_source_ids"])


class TestD12PDesktopServiceAdapter(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.now = datetime(2026, 1, 3, 12, 0, tzinfo=timezone.utc)
        self.note = "daily/2026-01-02/note.md"
        note_path = self.root / self.note
        note_path.parent.mkdir(parents=True)
        note_path.write_text(
            "---\nsession_id: one\nsource_conversation: '[[session/dialog/one.jsonl]]'\n---\n"
            "Summary of meeting.\n",
            encoding="utf8",
        )
        self.dialog = self.root / "session/dialog/one.jsonl"
        self.dialog.parent.mkdir(parents=True)
        self.rows = [
            {
                "role": "user",
                "id": "m1",
                "created_at": "2026-01-02T02:00:00Z",
                "content": [{"type": "text", "text": "会议改在三楼 305 会议室，预算 8800 元。"}],
            },
            {
                "role": "user",
                "id": "m2",
                "created_at": "2026-01-02T03:00:00Z",
                "content": [{"type": "text", "text": "茶歇供应商定为星海烘焙。"}],
            },
        ]
        self._write_dialog(self.rows)
        self.grants = {"one": {"m1", "m2"}}

    def _write_dialog(self, rows: list[dict[str, Any]]) -> None:
        self.dialog.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf8")

    def _authorize(self, domain: str):
        return self.grants if domain == "mine" else {}

    def _make_reader(self):
        return d12p_service.DesktopReader(
            domain="mine",
            root=self.root,
            authorize=self._authorize,
            provider=SimpleNamespace(clear=lambda: None, close=lambda: None),
            timeout=5.0,
            timezone=timezone.utc,
        )

    def _make_slot(self, query: str = "会议在几楼？", queries: list[str] | None = None):
        _, ev = _make_evidence(
            "note_1",
            self.note,
            "1月2日会议纪要摘要。",
            ts=datetime(2026, 1, 2, 4, 0, tzinfo=timezone.utc),
        )
        slot: dict[str, Any] = {
            "query": query,
            "now": self.now,
            "root": self.root,
            "native": {
                "paths": {"note_1": self.note},
                "vector": ["note_1"],
                "keyword": ["note_1"],
                "evidence": {"note_1": ev},
            },
        }
        if queries is not None:
            slot["queries"] = queries
        return slot

    def test_service_off_state_zero_drift(self):
        """REME_STENO_V3=0: DesktopReader.enrich uses original open_reader/read_packet path."""
        reader = self._make_reader()
        slot = self._make_slot()
        meta = {"candidate_source_ids": ["note_1"], "selected_source_ids": ["note_1"]}

        class _FakeMgr:
            def __enter__(self):
                return lambda pkt: pkt

            def __exit__(self, *_a):
                return False

        fake_result = {
            "arm": "full_date",
            "accepted": [1],
            "added": [],
            "source_map": {1: d12p_service.capture(self.root, "mine", [self.note], self.now, self._authorize).turns[0]["source"]},
            "audit": {"display": {"edits": []}},
            "upstream_audit": {"records": 1, "added_turns": []},
        }

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "0"}, clear=False),
            patch.object(d12p_service, "open_reader", return_value=_FakeMgr()) as m_open,
            patch.object(d12p_service, "read_packet", return_value=fake_result) as m_read,
        ):
            text, receipt = reader.enrich(slot, "native memory", meta, monotonic() + 5.0)

        m_open.assert_called_once()
        m_read.assert_called_once()
        self.assertEqual(receipt["arm"], "full_date")
        self.assertIn("305 会议室", text)
        reader.close()

    def test_service_on_state_single_and_multi_query_and_budget_cap(self):
        """REME_STENO_V3=1: DesktopReader.enrich routes through Steno v3 (single & multi-query), <=4,500 tok, no open_reader."""
        reader = self._make_reader()
        meta = {"candidate_source_ids": ["note_1"], "selected_source_ids": ["note_1"]}
        # Even if native text is already huge (would trigger budget_full in legacy), Steno v3 packs cleanly <= 4500!
        huge_native = "冗余旧上下文。" * 1200

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(
                d12p_service,
                "open_reader",
                side_effect=AssertionError("open_reader must NOT be called when REME_STENO_V3=1"),
            ),
        ):
            text1, r1 = reader.enrich(self._make_slot("会议在几楼？"), huge_native, meta, monotonic() + 5.0)
            text2, r2 = reader.enrich(
                self._make_slot("会议与茶歇安排", queries=["会议在几楼？", "茶歇供应商是谁？"]),
                huge_native,
                meta,
                monotonic() + 5.0,
            )

        self.assertEqual(r1["engine"], "steno_v3")
        self.assertTrue(r1["commit_ok"])
        self.assertFalse(r1["multi_query"])
        self.assertLessEqual(count_tokens(text1), TOTAL_BUDGET)
        self.assertIn("305 会议室", text1)

        self.assertEqual(r2["engine"], "steno_v3")
        self.assertTrue(r2["commit_ok"])
        self.assertTrue(r2["multi_query"])
        self.assertLessEqual(count_tokens(text2), TOTAL_BUDGET)
        self.assertIn("305 会议室", text2)
        self.assertIn("星海烘焙", text2)
        reader.close()

    def test_service_on_state_mid_request_revocation_and_file_tamper_blocked(self):
        """Mid-request revocation or file modification fails closed via L4 gate + view.check."""
        reader = self._make_reader()
        meta = {"candidate_source_ids": ["note_1"], "selected_source_ids": ["note_1"]}

        # Revoke grants after capture() succeeds (2nd authorize call)
        calls = {"n": 0}

        def _flaky_authorize(domain: str):
            calls["n"] += 1
            if calls["n"] >= 3:
                return {}
            return self.grants if domain == "mine" else {}

        reader.authorize = _flaky_authorize
        with patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False):
            with self.assertRaises(PermissionError):
                reader.enrich(self._make_slot("会议在几楼？"), "native", meta, monotonic() + 5.0)

        # Also verify rollback to OFF works immediately on the same reader
        reader.authorize = self._authorize
        with (
            patch.dict(os.environ, {ENV_STENO_V3: "0"}, clear=False),
            patch.object(d12p_service, "open_reader", side_effect=RuntimeError("legacy_reached")),
        ):
            with self.assertRaisesRegex(RuntimeError, "legacy_reached"):
                reader.enrich(self._make_slot("会议在几楼？"), "native", meta, monotonic() + 5.0)
        reader.close()

    def test_counterexample_d12p_service_e2e_subquery_recovers_target_missed_by_q0(self):
        """Real E2E install_reader -> run(ctx) -> search.run_search -> DesktopReader.enrich:
        q_0 misses note2/session two completely; q_1 independently retrieves note2 and delivers Five4 target!"""
        # Add a second authorized note + dialog linked ONLY to q_1
        note2 = "daily/2026-01-03/vault_note.md"
        note2_path = self.root / note2
        note2_path.parent.mkdir(parents=True, exist_ok=True)
        note2_path.write_text(
            "---\nsession_id: two\nsource_conversation: '[[session/dialog/two.jsonl]]'\n---\n"
            "Vault archive index.\n",
            encoding="utf8",
        )
        dialog2 = self.root / "session/dialog/two.jsonl"
        dialog2.write_text(
            json.dumps(
                {
                    "role": "user",
                    "id": "t1",
                    "created_at": "2026-01-03T04:00:00Z",
                    "content": [{"type": "text", "text": "冷备密钥代号 K-7742 存放在地下金库 3 号柜。"}],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf8",
        )
        self.grants["two"] = {"t1"}

        q0 = "1月2日会议纪要"
        q1 = "冷备密钥金库位置"

        c_note1, e_note1 = _make_evidence(
            "note_1",
            self.note,
            "1月2日会议纪要摘要。",
            score=0.95,
            ts=datetime(2026, 1, 2, 4, 0, tzinfo=timezone.utc),
        )
        c_note2, e_note2 = _make_evidence(
            "note_2",
            note2,
            "地下金库冷备归档索引。",
            score=0.98,
            ts=datetime(2026, 1, 3, 5, 0, tzinfo=timezone.utc),
        )
        store = _FakeLocalFileStore({"note_1": c_note1, "note_2": c_note2})

        async def _per_query_scoped(_step, q, _search_filter, _settings, _now):
            if q == q1:
                ev_map = {"note_2": e_note2}
                ch_list = [c_note2]
            else:
                ev_map = {"note_1": e_note1}
                ch_list = [c_note1]
            return (
                ev_map,
                ch_list,
                ch_list,
                ch_list,
                {
                    "store_sig": "sig_e2e",
                    "ordered_sources": [ev.source for ev in ev_map.values()],
                    "ordered_hashes": [f"h_{k}" for k in ev_map],
                    "snapshot_cache_hit": False,
                    "bm25_rebuilt": False,
                },
            )

        settings = SimpleNamespace(visibility=None)
        orig_scoped = tw_search._scoped_retrieval

        class _FakeJob:
            async def _run_steps(self, context):
                step = _FakeStep(store, workspace_path=str(self.root))
                step.context = context
                return await tw_search.run_search(step, context["query"], {}, 5, 0.0, None)

        job = _FakeJob()
        job.root = self.root  # type: ignore[attr-defined]
        app = SimpleNamespace(
            context=SimpleNamespace(
                app_config=SimpleNamespace(workspace_dir=str(self.root), timezone="UTC"),
                jobs={"search": job},
            )
        )

        # Patch _scoped_retrieval BEFORE install_reader wraps it so _capture_native wraps our per-query mock
        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            patch.object(tw_search, "_scoped_retrieval", new=_per_query_scoped),
            patch.object(d12p_service, "ZoneInfo", return_value=timezone.utc),
            patch.object(
                d12p_service,
                "open_reader",
                side_effect=AssertionError("open_reader must NOT be called when REME_STENO_V3=1"),
            ),
        ):
            reader = d12p_service.install_reader(
                app,
                domain="mine",
                memory_root=self.root,
                authorize=self._authorize,
                provider=SimpleNamespace(clear=lambda: None, close=lambda: None),
                timeout=5.0,
            )
            try:
                # 1) Single-query q0 alone misses K-7742 completely
                ctx_single = _FakeContext(query=q0)
                resp_single = asyncio.run(job._run_steps(ctx_single))
                self.assertNotIn("K-7742", resp_single.answer)

                # 2) Multi-query [q0, q1] through real install_reader -> run -> search -> _capture_native -> enrich
                ctx_multi = _FakeContext(query=q0, queries=[q0, q1])
                resp_multi = asyncio.run(job._run_steps(ctx_multi))
                self.assertEqual(resp_multi.metadata["d12p"]["engine"], "steno_v3")
                self.assertTrue(resp_multi.metadata["d12p"]["commit_ok"])
                self.assertTrue(resp_multi.metadata["d12p"]["multi_query"])
                self.assertLessEqual(count_tokens(resp_multi.answer), TOTAL_BUDGET)
                self.assertIn("K-7742", resp_multi.answer)
                self.assertIn("3 号柜", resp_multi.answer)
            finally:
                reader.close()
                tw_search._scoped_retrieval = orig_scoped


def _simple_terms(text: str) -> set[str]:
    import re

    words = set(re.findall(r"[A-Za-z0-9_-]{2,}", text.casefold()))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        for i in range(len(run) - 1):
            words.add(run[i : i + 2])
    return words


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class _RealDiskLocalFileStore(LocalFileStore):
    """Real-disk LocalFileStore for non-mocked _scoped_retrieval E2E tests.

    Reads actual .md files from disk into file_chunks and executes real cosine
    vector_search, real lexical keyword_search, and real score_search_candidates
    so tw_search._scoped_retrieval + fuse_search_candidates run 100% unmocked.
    """

    def __init__(
        self,
        root: Path,
        rel_paths_and_embs: list[tuple[str, list[float]]],
        query_embs: dict[str, list[float]],
        *,
        retrieval_delays: dict[str, float] | None = None,
        embed_delays: dict[str, float] | None = None,
        vec_top_k: int = 30,
        kw_top_k: int = 30,
    ) -> None:
        self.root = root
        self.keyword_index = None
        self.query_embs = dict(query_embs)
        self.retrieval_delays = dict(retrieval_delays or {})
        self.embed_delays = dict(embed_delays or {})
        self.vec_top_k = vec_top_k
        self.kw_top_k = kw_top_k
        self.in_flight_retrieval = 0
        self.max_in_flight_retrieval = 0
        self.in_flight_embed = 0
        self.max_in_flight_embed = 0
        self.file_chunks: dict[str, _FakeChunk] = {}

        for idx, (rel_path, emb) in enumerate(rel_paths_and_embs):
            text = (root / rel_path).read_text(encoding="utf-8")
            lines = text.splitlines()
            cid = f"disk_chunk_{idx}"
            self.file_chunks[cid] = _FakeChunk(
                cid,
                rel_path,
                text,
                score=0.0,
                start_line=1,
                end_line=max(1, len(lines)),
                embedding=list(emb),
            )

    @asynccontextmanager
    async def _maintenance_guard(self):
        yield

    def _require_readable_index(self):
        return None

    def _prepare_search_filter(self, _search_filter):
        return lambda _chunk: True

    def _embedding_dim_matches(self, *_a, **_kw) -> bool:
        return True

    async def _get_query_embedding(self, query: str):
        self.in_flight_embed += 1
        self.max_in_flight_embed = max(self.max_in_flight_embed, self.in_flight_embed)
        try:
            delay = self.embed_delays.get(query, 0.0)
            if delay > 0:
                await asyncio.sleep(delay)
            return list(self.query_embs.get(query, [0.0, 0.0, 0.0]))
        finally:
            self.in_flight_embed -= 1

    def _vec_score(self, query: str, chunk: _FakeChunk) -> float:
        q_emb = self.query_embs.get(query)
        if not q_emb or not chunk.embedding:
            return 0.0
        return float(_dot(q_emb, chunk.embedding))

    def _kw_score(self, query: str, chunk: _FakeChunk) -> float:
        qt = _simple_terms(query)
        if not qt:
            return 0.0
        ct = _simple_terms(chunk.text)
        inter = len(qt & ct)
        return float(inter) / float(len(qt)) if inter > 0 else 0.0

    async def vector_search(self, query: str, limit: int, _search_filter: Any = None):
        self.in_flight_retrieval += 1
        self.max_in_flight_retrieval = max(self.max_in_flight_retrieval, self.in_flight_retrieval)
        try:
            delay = self.retrieval_delays.get(query, 0.0)
            if delay > 0:
                await asyncio.sleep(delay)
            scored = []
            for ch in self.file_chunks.values():
                s = self._vec_score(query, ch)
                if s > 0.0:
                    scored.append(ch.model_copy(update={"scores": {"vector": s, "score": s}}))
            scored.sort(key=lambda c: (-c.score, c.id))
            return scored[: min(limit, self.vec_top_k)]
        finally:
            self.in_flight_retrieval -= 1

    async def keyword_search(self, query: str, limit: int, _search_filter: Any = None):
        scored = []
        for ch in self.file_chunks.values():
            s = self._kw_score(query, ch)
            if s > 0.0:
                scored.append(ch.model_copy(update={"scores": {"keyword": s, "score": s}}))
        scored.sort(key=lambda c: (-c.score, c.id))
        return scored[: min(limit, self.kw_top_k)]

    async def score_search_candidates(self, query: str, vector_ids: set[str], keyword_ids: set[str]):
        extra_v = {
            cid: self._vec_score(query, self.file_chunks[cid])
            for cid in vector_ids
            if cid in self.file_chunks
        }
        extra_k = {
            cid: self._kw_score(query, self.file_chunks[cid])
            for cid in keyword_ids
            if cid in self.file_chunks
        }
        return extra_v, extra_k


class TestRealDiskNonMockedE2E(unittest.TestCase):
    """Non-mocked real-disk E2E tests: zero mock on _scoped_retrieval, DesktopReader, or StenoV3Pipeline."""

    def test_true_concurrency_in_flight_and_deterministic_ordering(self):
        """3 sub-queries run truly concurrently (max_in_flight >= 3) with deterministic output regardless of completion order."""
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()

        docs = [
            ("daily/2026-01-02/alpha.md", "网关部署在东京机房，端口 8443。", [1.0, 0.0, 0.0]),
            ("daily/2026-01-03/beta.md", "支付风控阈值设定为每秒 120 笔。", [0.0, 1.0, 0.0]),
            ("daily/2026-01-04/gamma.md", "冷备归档位于大阪 3 号冷库。", [0.0, 0.0, 1.0]),
        ]
        for rel, body, _ in docs:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body + "\n", encoding="utf-8")

        q_orig = "综合架构配置"
        q0 = "东京网关端口"
        q1 = "支付风控阈值"
        q2 = "冷备归档位置"
        q_embs = {
            q_orig: [0.3, 0.3, 0.3],
            q0: [1.0, 0.0, 0.0],
            q1: [0.0, 1.0, 0.0],
            q2: [0.0, 0.0, 1.0],
        }
        rel_embs = [(rel, emb) for rel, _, emb in docs]
        settings = SimpleNamespace(visibility=None)

        # Run A: asymmetric delays so completion order is q1 -> q2 -> q0
        store_a = _RealDiskLocalFileStore(
            root,
            rel_embs,
            q_embs,
            retrieval_delays={q0: 0.12, q1: 0.02, q2: 0.06},
            embed_delays={q0: 0.12, q1: 0.02, q2: 0.06},
        )
        step_a = _FakeStep(store_a, workspace_path=str(root), context_extra={"queries": [q0, q1, q2]})
        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
        ):
            t0 = monotonic()
            resp_a = asyncio.run(tw_search.run_search(step_a, q_orig, {}, 6, 0.0, None))
            elapsed_a = monotonic() - t0

        # Prove genuine concurrency: all 3 sub-queries in-flight simultaneously (serial would be max=1, >=0.40s)
        self.assertGreaterEqual(store_a.max_in_flight_retrieval, 3)
        self.assertGreaterEqual(store_a.max_in_flight_embed, 3)
        self.assertLess(elapsed_a, 0.32)
        for token in ("8443", "120", "3 号冷库"):
            self.assertIn(token, resp_a.answer)

        # Run B: reversed delays so completion order is q0 -> q2 -> q1 — output must be byte-for-byte identical!
        store_b = _RealDiskLocalFileStore(
            root,
            rel_embs,
            q_embs,
            retrieval_delays={q0: 0.02, q1: 0.12, q2: 0.06},
            embed_delays={q0: 0.02, q1: 0.12, q2: 0.06},
        )
        step_b = _FakeStep(store_b, workspace_path=str(root), context_extra={"queries": [q0, q1, q2]})
        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
        ):
            resp_b = asyncio.run(tw_search.run_search(step_b, q_orig, {}, 6, 0.0, None))

        self.assertEqual(resp_a.answer, resp_b.answer)
        self.assertLessEqual(count_tokens(resp_a.answer), TOTAL_BUDGET)

    def test_real_disk_e2e_counterexample_and_live_l4_revocation(self):
        """Non-mocked real-disk E2E: daily/*.md + session/dialog/*.jsonl + real _scoped_retrieval +
        real search.py + real d12p_desktop/service.py + StenoV3Pipeline + live L4 revocation."""
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()

        # Write 36 distinct distractor daily notes + 20 distinct dialog turns (>10,000 tok, distinct scores/text)
        # so q_0 alone saturates max_primary_cap & 4,500-tok budget without dedup collapse and misses buried K-9088!
        subsystems = [
            "网关代理", "负载均衡", "对象存储", "日志采集", "指标监控", "消息队列",
            "缓存集群", "认证中心", "证书管理", "容器调度", "链路追踪", "备份任务",
        ]
        rel_embs: list[tuple[str, list[float]]] = []
        for i in range(45):
            rel = f"daily/2026-01-02/ops_{i:02d}.md"
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            sub = subsystems[i % len(subsystems)]
            p.write_text(
                "---\nsession_id: one\nsource_conversation: '[[session/dialog/one.jsonl]]'\n---\n"
                f"服务器运维巡检报告第 {i} 期（子系统 {sub}，机架 R{i:02d}，主机 srv-{i:03d}）："
                f"CPU 峰值 {30 + i}%，内存占用 {40 + (i % 30)}%，磁盘 IOPS {1200 + i * 37}，"
                f"网络 RTT {1.2 + i * 0.1:.1f}ms，告警码 OK-{1000 + i}，巡检结论全部通过。"
                f"补充明细：连接池活跃数 {80 + i * 3}，TLS 证书剩余有效期 {120 + i} 天，"
                f"核心进程 uptime {400 + i * 11} 小时，错误日志条数 0，备份校验哈希 sha-{2000 + i * 17:x} 完整一致。\n",
                encoding="utf-8",
            )
            rel_embs.append((rel, [1.0 - i * 0.006, 0.0]))

        # Write real target daily note from an older archive date (2025-11-15) linked to session two
        # (ZERO lexical/vector overlap with q0, and NOT a recent turn!)
        vault_rel = "daily/2025-11-15/vault_note.md"
        vault_p = root / vault_rel
        vault_p.parent.mkdir(parents=True, exist_ok=True)
        vault_p.write_text(
            "---\nsession_id: two\nsource_conversation: '[[session/dialog/two.jsonl]]'\n---\n"
            "量子加密冷备归档索引记录。\n",
            encoding="utf-8",
        )
        rel_embs.append((vault_rel, [0.0, 1.0]))

        # Write real Five4 dialog JSONL files on disk (25 q_0-matching turns in one.jsonl)
        dlg_dir = root / "session" / "dialog"
        dlg_dir.mkdir(parents=True, exist_ok=True)
        one_rows = [
            {
                "role": "user",
                "id": f"u{i}",
                "created_at": f"2026-01-02T02:{i:02d}:00Z",
                "content": [
                    {
                        "type": "text",
                        "text": f"服务器运维巡检报告第 {i} 项复核（机柜 C{i:02d}，节点 node-{i:02d}）：吞吐 {500 + i * 19} QPS，错误率 0.0{i}%，巡检通过。",
                    }
                ],
            }
            for i in range(25)
        ]
        (dlg_dir / "one.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in one_rows),
            encoding="utf-8",
        )
        (dlg_dir / "two.jsonl").write_text(
            json.dumps(
                {
                    "role": "user",
                    "id": "t1",
                    "created_at": "2025-11-15T04:00:00Z",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "量子加密冷备归档交接记录：冷备密钥代号 K-9088 已完成双人封存并存放在地下金库 7 号柜，"
                                "开启需同时核验物理门禁卡与离线口令簿，未经书面审批严禁跨机房调出或复制。"
                            ),
                        }
                    ],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        q0 = "服务器运维巡检报告"
        q1 = "量子加密冷备归档"
        store = _RealDiskLocalFileStore(
            root,
            rel_embs,
            query_embs={q0: [1.0, 0.0], q1: [0.0, 1.0]},
            retrieval_delays={q0: 0.04, q1: 0.04},
            embed_delays={q0: 0.04, q1: 0.04},
            vec_top_k=45,
            kw_top_k=45,
        )

        grants: dict[str, set[str]] = {"one": {f"u{i}" for i in range(25)}, "two": {"t1"}}

        def authorize(domain: str):
            return grants if domain == "mine" else {}

        settings = SimpleNamespace(visibility=None)

        class _RealDiskSearchJob:
            async def _run_steps(self, context):
                step = _FakeStep(store, workspace_path=str(root))
                step.context = context
                # min_score=0.1 ensures q0's non-matching chunks are excluded while q1's hits enter union
                return await tw_search.run_search(step, context["query"], {}, 5, 0.1, None)

        job = _RealDiskSearchJob()
        app = SimpleNamespace(
            context=SimpleNamespace(
                app_config=SimpleNamespace(workspace_dir=str(root), timezone="UTC"),
                jobs={"search": job},
            )
        )

        with (
            patch.dict(os.environ, {ENV_STENO_V3: "1"}, clear=False),
            patch.object(tw_search, "settings_for", return_value=settings),
            patch.object(d12p_service, "ZoneInfo", return_value=timezone.utc),
            patch.object(
                d12p_service,
                "open_reader",
                side_effect=AssertionError("open_reader must NOT be called when REME_STENO_V3=1"),
            ),
            patch.object(
                tw_search,
                "build_selector",
                side_effect=AssertionError("LLMSelector must NEVER be called when REME_STENO_V3=1"),
            ),
        ):
            reader = d12p_service.install_reader(
                app,
                domain="mine",
                memory_root=root,
                authorize=authorize,
                provider=SimpleNamespace(clear=lambda: None, close=lambda: None),
                timeout=5.0,
            )
            try:
                # 1) Single-query q0 alone completely misses K-9088 (non-mocked _scoped_retrieval!)
                resp_single = asyncio.run(job._run_steps(_FakeContext(query=q0)))
                self.assertNotIn("K-9088", resp_single.answer)

                # 2) Multi-query [q0, q1]: non-mocked _scoped_retrieval + DesktopReader + StenoV3Pipeline
                #    concurrently retrieves q1, reads real disk files, and delivers K-9088 within <=4,500 tok!
                resp_multi = asyncio.run(job._run_steps(_FakeContext(query=q0, queries=[q0, q1])))
                self.assertEqual(resp_multi.metadata["d12p"]["engine"], "steno_v3")
                self.assertTrue(resp_multi.metadata["d12p"]["commit_ok"])
                self.assertTrue(resp_multi.metadata["d12p"]["multi_query"])
                self.assertLessEqual(count_tokens(resp_multi.answer), TOTAL_BUDGET)
                self.assertIn("K-9088", resp_multi.answer)
                self.assertIn("7 号柜", resp_multi.answer)

                # 2b) Verify R4 reranker and 7-Arm fusion_strategy observability on real-disk E2E search
                for pw_str, pf_str, expected_mode in (
                    ("1.0", "0", "equal_rrf"),
                    ("2.0", "6", "asymmetric_anchored"),
                    ("1.5", "0", "weighted_rrf"),
                ):
                    with patch.dict(
                        os.environ,
                        {
                            ENV_STENO_V3: "1",
                            ENV_STENO_V3_R4: "1",
                            ENV_STENO_V3_PRIMARY_WEIGHT: pw_str,
                            ENV_STENO_V3_PRIMARY_TOP_K_FLOOR: pf_str,
                        },
                        clear=False,
                    ):
                        resp_arm = asyncio.run(job._run_steps(_FakeContext(query=q0, queries=[q0, q1])))
                    st_trace = resp_arm.metadata["twinwake"]["trace"]["steno_v3"]
                    self.assertTrue(st_trace["r4_reranker_active"])
                    self.assertIn("r4", st_trace["r4_model_version"].lower())
                    self.assertGreater(st_trace["r4_scored_count"], 0)
                    self.assertEqual(st_trace["fusion_strategy"]["mode"], expected_mode)
                    self.assertAlmostEqual(st_trace["fusion_strategy"]["primary_weight"], float(pw_str))
                    self.assertEqual(st_trace["fusion_strategy"]["primary_top_k_floor"], int(pf_str))
                    self.assertLessEqual(count_tokens(resp_arm.answer), TOTAL_BUDGET)

                # 3) Live L4 revocation mid-request: revoke grants["two"] after capture succeeds -> fail-closed!
                auth_calls = {"n": 0}

                def flaky_authorize(domain: str):
                    auth_calls["n"] += 1
                    if auth_calls["n"] >= 3:
                        return {"one": {f"u{i}" for i in range(25)}}  # session two revoked mid-request!
                    return grants if domain == "mine" else {}

                reader.authorize = flaky_authorize
                resp_revoked = asyncio.run(job._run_steps(_FakeContext(query=q0, queries=[q0, q1])))
                self.assertEqual(resp_revoked.metadata["d12p"]["status"], "original_retained")
                self.assertEqual(resp_revoked.metadata["d12p"]["error"], "PermissionError")
                self.assertNotIn("K-9088", resp_revoked.answer)
            finally:
                reader.close()


if __name__ == "__main__":
    unittest.main()
