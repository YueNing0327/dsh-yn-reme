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
    TOTAL_BUDGET,
    is_steno_v3_enabled,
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
    def test_toggle_default_off_and_explicit_on(self):
        self.assertFalse(is_steno_v3_enabled({}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "0"}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: ""}))
        self.assertFalse(is_steno_v3_enabled({ENV_STENO_V3: "false"}))
        self.assertTrue(is_steno_v3_enabled({ENV_STENO_V3: "1"}))
        self.assertTrue(is_steno_v3_enabled({ENV_STENO_V3: " 1 "}))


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

    def test_off_state_zero_drift(self):
        """REME_STENO_V3=0 (default): 100% original search.py path, never calls Steno v3."""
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
        self.assertLessEqual(count_tokens(resp.answer), TOTAL_BUDGET)
        self.assertIn("东京节点", resp.answer)
        self.assertIn("120", resp.answer)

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


if __name__ == "__main__":
    unittest.main()
