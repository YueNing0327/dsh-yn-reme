"""Same-Input Layer-by-Layer Parity Test: Exam Entry vs Real Product Entry.

Verifies layer-by-layer parity between:
  - Path A (Exam Entry):
      `StenoV3Pipeline(PipelineProfile(max_primary=18, ...)).run_multi_query(...)`
      with `get_default_r4_scorer()`
  - Path B (Real Product Entry):
      `SearchStep.execute()` (`reme/steps/index/search.py`, with `REME_TWINWAKE` UNSET
      and `REME_STENO_V3` UNSET and `limit` UNSET)
      -> `reme/twinwake/search.py:run_search()`
      -> `_run_steno_v3_branch()`
      -> `score_evidence_with_r4()`
      -> `run_reme_multi_with_steno_v3()`

Also verifies:
  1. Three-state search entry switch:
     - Default (both unset) -> Steno v3.2.1 + R4 (`max_primary=18`)
     - `REME_STENO_V3=0` (and `REME_TWINWAKE` unset) -> upstream ReMe native search
     - `REME_STENO_V3=0` + `REME_TWINWAKE=1` -> legacy TwinWake (`_MAX_SELECTED=12`)
  2. `Arm 20` weighted RRF (`1.5 / 0`) exact parity between Exam and Product.
  3. `max_primary = 18` capacity (delivers >12 primary items within <=4,500 tokens).
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from reme.components.file_store.local_file_store import LocalFileStore  # noqa: E402
from reme.components.keyword_index.bm25_index import BM25Index  # noqa: E402
from reme.components.tokenizer.regex_tokenizer import RegexTokenizer  # noqa: E402
from reme.schema import FileChunk, Response  # noqa: E402
from reme.steps.index.search import SearchStep  # noqa: E402
from reme.twinwake import Visibility, configure as configure_twinwake, search as tw_search  # noqa: E402
from reme.twinwake.steno_v3 import (  # noqa: E402
    ENV_STENO_V3,
    ENV_STENO_V3_PRIMARY_TOP_K_FLOOR,
    ENV_STENO_V3_PRIMARY_WEIGHT,
    ENV_STENO_V3_R4,
    PipelineProfile,
    StenoV3Pipeline,
    TOTAL_BUDGET,
)
from reme.twinwake.steno_v3.debiased_reranker import get_default_r4_scorer  # noqa: E402
from reme.twinwake.steno_v3.l4_renderer import count_tokens  # noqa: E402
from reme.twinwake.steno_v3.reme_adapter import evidence_map_to_records  # noqa: E402

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
EMBED_DIM = 1024


def _unit_vec(weights: dict[int, float], dim: int = EMBED_DIM) -> list[float]:
    arr = np.zeros(dim, dtype=np.float32)
    for idx, val in weights.items():
        arr[idx % dim] = float(val)
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr /= norm
    return arr.tolist()


class _ParityFileStore(LocalFileStore):
    """Minimal in-memory LocalFileStore with real BM25Index & deterministic 1024-d vectors."""

    def __init__(self, chunks: list[FileChunk], query_embeddings: dict[str, list[float]]) -> None:
        # Bypass BaseComponent binding; populate the exact LocalFileStore attributes used by SearchStep & TwinWake.
        self.file_chunks: dict[str, FileChunk] = {c.id: c for c in chunks}
        self._query_embeddings = dict(query_embeddings)
        self.keyword_index = BM25Index()
        self.keyword_index.tokenizer = RegexTokenizer()
        self.tag_index = None
        asyncio.run(self.keyword_index.add_docs({c.id: c.text for c in chunks}))

    @asynccontextmanager
    async def _maintenance_guard(self):
        yield

    def _require_readable_index(self) -> None:
        return None

    def _prepare_search_filter(self, _search_filter):
        return lambda _chunk: True

    async def _get_query_embedding(self, query: str) -> list[float] | None:
        return self._query_embeddings.get(query)

    @staticmethod
    def _embedding_dim_matches(vec: Any, dim: int) -> bool:
        return vec is not None and len(vec) == dim

    async def vector_search(self, query: str, limit: int, search_filter: dict | None = None) -> list[FileChunk]:
        q_vec = await self._get_query_embedding(query)
        if not q_vec:
            return []
        q_arr = np.asarray(q_vec, dtype=np.float32)
        q_norm = float(np.linalg.norm(q_arr))
        if q_norm <= 0:
            return []
        scored: list[tuple[float, FileChunk]] = []
        for chunk in self.file_chunks.values():
            if chunk.embedding is None:
                continue
            c_arr = np.asarray(chunk.embedding, dtype=np.float32)
            c_norm = float(np.linalg.norm(c_arr))
            if c_norm <= 0:
                continue
            sim = float(np.dot(q_arr, c_arr) / (q_norm * c_norm))
            scored.append((sim, chunk.model_copy(update={"scores": {"score": sim, "vector": sim}})))
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return [c for _, c in scored[:limit]]

    async def keyword_search(self, query: str, limit: int, search_filter: dict | None = None) -> list[FileChunk]:
        hits = await self.keyword_index.retrieve(query, limit)
        out: list[FileChunk] = []
        for cid, score in sorted(hits.items(), key=lambda kv: (-kv[1], kv[0])):
            chunk = self.file_chunks.get(cid)
            if chunk is not None:
                out.append(chunk.model_copy(update={"scores": {"score": float(score), "keyword": float(score)}}))
        return out

    async def score_search_candidates(self, query: str, vector_ids: set[str], keyword_ids: set[str]):
        q_vec = await self._get_query_embedding(query)
        vec_scores: dict[str, float] = {}
        if q_vec:
            q_arr = np.asarray(q_vec, dtype=np.float32)
            q_norm = float(np.linalg.norm(q_arr))
            for cid in vector_ids:
                chunk = self.file_chunks.get(cid)
                if chunk is not None and chunk.embedding is not None and q_norm > 0:
                    c_arr = np.asarray(chunk.embedding, dtype=np.float32)
                    c_norm = float(np.linalg.norm(c_arr))
                    if c_norm > 0:
                        vec_scores[cid] = float(np.dot(q_arr, c_arr) / (q_norm * c_norm))
        kw_scores: dict[str, float] = {}
        if keyword_ids:
            for cid, sc in (await self.keyword_index.score_documents(query, keyword_ids)).items():
                kw_scores[cid] = float(sc)
        return vec_scores, kw_scores


class _FakeContext(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.response = Response(success=True, answer="", metadata={})


def _build_realistic_corpus() -> tuple[list[FileChunk], str, list[str], dict[str, list[float]]]:
    """Construct a realistic multi-session history with:
    - Temporal anchor (2026-11-10 summit flight & check-in date)
    - Five4 correction v1 -> v2 (hotel Alpha -> hotel Beta on Oak Ave)
    - Supplementary-query-only hit (EpiPen anaphylaxis medical constraint)
    - 15 additional multi-session turns (18 total) to verify max_primary=18 capacity
    """
    primary_query = "Where am I staying for the November Kyoto summit and when do I arrive?"
    supp_query = "travel medical allergy EpiPen emergency constraint"
    queries = [primary_query, supp_query]

    q_embs = {
        primary_query: _unit_vec({0: 1.0, 1: 0.6, 2: 0.3}),
        supp_query: _unit_vec({10: 1.0, 11: 0.7}),
    }

    def _turn_jsonl(ts_iso: str, user_msg: str, asst_msg: str) -> str:
        import json

        return "\n".join(
            [
                json.dumps({"role": "user", "content": user_msg, "created_at": ts_iso}, ensure_ascii=False),
                json.dumps({"role": "assistant", "content": asst_msg, "created_at": ts_iso}, ensure_ascii=False),
            ]
        )

    entries: list[tuple[str, str, str, str, dict[int, float], dict[str, Any]]] = [
        # 1. Temporal anchor
        (
            "c_temporal",
            "sessions/dialog/s1_travel.jsonl",
            _turn_jsonl(
                "2026-11-10T09:15:00+00:00",
                "I booked flight JL732 arriving in Kyoto on 2026-11-10 for the November Kyoto summit.",
                "Noted, arriving 2026-11-10 on JL732 for the Kyoto summit.",
            ),
            "s1",
            {0: 0.95, 1: 0.65, 2: 0.25},
            {"session": "s1"},
        ),
        # 2. Five4 v1 (later superseded)
        (
            "c_hotel_v1",
            "sessions/dialog/s1_travel.jsonl",
            _turn_jsonl(
                "2026-11-02T10:00:00+00:00",
                "For the November Kyoto summit I initially reserved Hotel Alpha on Maple Street.",
                "Recorded Hotel Alpha on Maple Street.",
            ),
            "s1",
            {0: 0.85, 1: 0.50, 2: 0.20},
            {"session": "s1", "five4_op": "add", "five4_item": "kyoto_summit_hotel"},
        ),
        # 3. Five4 v2 correction superseding v1
        (
            "c_hotel_v2",
            "sessions/dialog/s2_update.jsonl",
            _turn_jsonl(
                "2026-11-08T14:30:00+00:00",
                "Update: I cancelled Hotel Alpha and switched my November Kyoto summit stay to Hotel Beta on Oak Avenue.",
                "Updated your Kyoto summit hotel to Hotel Beta on Oak Avenue.",
            ),
            "s2",
            {0: 0.98, 1: 0.70, 2: 0.35},
            {
                "session": "s2",
                "supersedes_ids": ["c_hotel_v1"],
                "five4_op": "update",
                "five4_item": "kyoto_summit_hotel",
            },
        ),
        # 4. Supplementary-query-only hit (orthogonal vector & lexical space to primary_query!)
        (
            "c_supp_epipen",
            "sessions/dialog/s3_medical.jsonl",
            _turn_jsonl(
                "2026-10-15T18:00:00+00:00",
                "Important medical constraint: severe peanut allergy requires carrying two EpiPen auto-injectors during any trip.",
                "Logged your EpiPen anaphylaxis travel requirement.",
            ),
            "s3",
            {10: 0.99, 11: 0.72},
            {"session": "s3", "five4_op": "add", "five4_item": "medical_constraint"},
        ),
    ]

    # 14 more summit/travel/schedule turns (total = 18 chunks) so we can verify >12 primary selection!
    extra_topics = [
        ("c_extra_01", "sessions/dialog/s4_agenda.jsonl", "2026-11-11", "Kyoto summit keynote is scheduled at Hall B at 10:00 AM."),
        ("c_extra_02", "sessions/dialog/s4_agenda.jsonl", "2026-11-11", "Kyoto summit poster session runs from 14:00 to 16:30."),
        ("c_extra_03", "sessions/dialog/s4_agenda.jsonl", "2026-11-12", "Kyoto summit panel with Dr. Sato covers memory systems."),
        ("c_extra_04", "sessions/dialog/s5_logistics.jsonl", "2026-11-05", "Kyoto summit registration badge pickup opens at 08:00."),
        ("c_extra_05", "sessions/dialog/s5_logistics.jsonl", "2026-11-05", "JR Haruka Express ticket connects Kansai Airport to Kyoto Station."),
        ("c_extra_06", "sessions/dialog/s5_logistics.jsonl", "2026-11-06", "Oak Avenue shuttle bus departs Hotel Beta every 20 minutes for the summit."),
        ("c_extra_07", "sessions/dialog/s6_budget.jsonl", "2026-11-03", "Kyoto summit travel reimbursement ceiling is 1800 USD."),
        ("c_extra_08", "sessions/dialog/s6_budget.jsonl", "2026-11-04", "Hotel Beta invoice must include company tax ID for Kyoto summit accounting."),
        ("c_extra_09", "sessions/dialog/s7_dining.jsonl", "2026-11-07", "Requested peanut-free banquet menu for the Kyoto summit gala dinner."),
        ("c_extra_10", "sessions/dialog/s7_dining.jsonl", "2026-11-07", "Tea ceremony networking event follows the Kyoto summit closing remarks."),
        ("c_extra_11", "sessions/dialog/s8_pack.jsonl", "2026-11-09", "Pack Japan Type-A power adapter and summit presentation USB backup."),
        ("c_extra_12", "sessions/dialog/s8_pack.jsonl", "2026-11-09", "Download offline Kyoto transit map before boarding flight JL732."),
        ("c_extra_13", "sessions/dialog/s9_contacts.jsonl", "2026-11-01", "Summit local host Kenji can be reached at the Kyoto venue desk."),
        ("c_extra_14", "sessions/dialog/s9_contacts.jsonl", "2026-11-01", "Travel insurance policy number POL-2026-KYOTO covers medical emergencies."),
    ]
    for idx, (cid, path, day, sentence) in enumerate(extra_topics, start=1):
        entries.append(
            (
                cid,
                path,
                _turn_jsonl(
                    f"{day}T11:{idx:02d}:00+00:00",
                    sentence,
                    "Noted for your Kyoto summit trip.",
                ),
                f"s{3 + idx}",
                {0: max(0.35, 0.80 - idx * 0.02), 1: 0.40, 20 + idx: 0.55},
                {"session": f"s{3 + idx}"},
            )
        )

    chunks: list[FileChunk] = []
    for line_idx, (cid, path, text, _sess, vec_w, meta) in enumerate(entries, start=1):
        chunks.append(
            FileChunk(
                id=cid,
                path=path,
                text=text,
                start_line=line_idx * 10,
                end_line=line_idx * 10 + 2,
                metadata=meta,
                embedding=_unit_vec(vec_w),
            )
        )
    return chunks, primary_query, queries, q_embs


def _make_search_step(
    store: _ParityFileStore,
    context_payload: dict[str, Any],
    *,
    pin_now: datetime | None = NOW,
) -> SearchStep:
    step = SearchStep.__new__(SearchStep)
    step.name = "search_step"
    step.logger = logging.getLogger("test_exam_product_parity")
    step.seen_ttl_hours = 24
    step.kwargs = {}
    step.file_store = store
    step.app_context = SimpleNamespace(
        app_config=SimpleNamespace(workspace_dir=str(REPO_ROOT), language="en"),
        metadata={},
    )
    if pin_now is not None:
        configure_twinwake(SimpleNamespace(context=step.app_context), visibility=Visibility(now=pin_now, cutoff_turn=None, paths=None))
    step.context = _FakeContext(context_payload)
    step.config_value = lambda key, default=None: {
        "session_dir": "sessions",
        "daily_dir": "daily",
        "digest_dir": "digest",
    }.get(key, default)
    return step


class ExamProductParityTests(unittest.TestCase):
    """Layer-by-layer parity tests between Exam Entry and Real Product Entry."""

    def _run_both_paths(
        self,
        *,
        primary_weight: float = 1.0,
        primary_top_k_floor: int = 0,
        extra_env: dict[str, str] | None = None,
    ) -> tuple[Any, Response]:
        chunks, primary_query, queries, q_embs = _build_realistic_corpus()
        store = _ParityFileStore(chunks, q_embs)

        # Path B (Real Product Entry): SearchStep.execute() with REME_STENO_V3 UNSET,
        # REME_TWINWAKE UNSET, and limit UNSET!
        env_patch = {k: v for k, v in (extra_env or {}).items()}
        step = _make_search_step(
            store,
            {
                "query": primary_query,
                "queries": list(queries),
            },
            pin_now=NOW,
        )
        cleaned_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {
                "REME_TWINWAKE",
                ENV_STENO_V3,
                ENV_STENO_V3_R4,
                ENV_STENO_V3_PRIMARY_WEIGHT,
                ENV_STENO_V3_PRIMARY_TOP_K_FLOOR,
                "REME_SEARCH_LIMIT",
            }
        }
        cleaned_env.update(env_patch)

        with patch.dict(os.environ, cleaned_env, clear=True):
            with patch("reme.twinwake.search.build_selector", side_effect=AssertionError("LLMSelector must NOT be called")):
                product_resp = asyncio.run(step.execute())

        # Path A (Exam Entry): exact same projected evidence, embeddings, R4 scorer, and StenoV3Pipeline
        evidence, _hashes = tw_search._project_chunks_cached(
            list(store.file_chunks.values()),
            session_dir="sessions",
            visibility=Visibility(now=NOW, cutoff_turn=None, paths=None),
            now=NOW,
        )
        scorer = get_default_r4_scorer()
        r4_scores_list = [
            scorer.score_evidence_map(
                evidence_map=evidence,
                query=q_i,
                q_vec=q_embs[q_i],
                now=NOW,
                top_k=18,
                correction_protect=True,
            )
            for q_i in queries
        ]
        vec_scores_list = []
        for q_i in queries:
            vec_hits = asyncio.run(store.vector_search(q_i, 30))
            vec_scores_list.append({c.id: float(c.score) for c in vec_hits if c.id in evidence})

        raw_records = evidence_map_to_records(evidence)
        profile = PipelineProfile(
            total_budget=TOTAL_BUDGET,
            max_primary=18,
            multi_query_primary_weight=primary_weight,
            multi_query_primary_top_k_floor=primary_top_k_floor,
        )
        exam_receipt = StenoV3Pipeline(profile=profile).run_multi_query(
            queries=queries,
            raw_records=raw_records,
            original_query=primary_query,
            now=NOW,
            query_embeddings=[q_embs[q_i] for q_i in queries],
            precomputed_vec_scores_list=vec_scores_list,
            external_rank_scores_list=r4_scores_list,
        )
        return exam_receipt, product_resp

    def test_same_input_layer_by_layer_parity_default_env(self) -> None:
        """Default fresh-install env (REME_STENO_V3 & REME_TWINWAKE & limit UNSET) == Exam Entry."""
        exam_receipt, product_resp = self._run_both_paths(primary_weight=1.0, primary_top_k_floor=0)

        # Layer 1: Entry routing & R4 activation
        self.assertTrue(product_resp.success)
        tw_meta = product_resp.metadata["twinwake"]
        steno_trace = product_resp.metadata["runtime_trace"]
        self.assertEqual(tw_meta["trace"]["selection_path"], "steno_v3")
        self.assertFalse(tw_meta["trace"]["model_called"])
        self.assertTrue(steno_trace["r4_reranker_active"])
        self.assertIn("r4", steno_trace["r4_model_version"].lower())
        self.assertTrue(steno_trace["multi_query"])
        self.assertEqual(steno_trace["query_count"], 2)
        self.assertEqual(steno_trace["union_pool_size"], 18)
        self.assertEqual(steno_trace["fusion_strategy"], {
            "mode": "equal_rrf",
            "primary_weight": 1.0,
            "primary_top_k_floor": 0,
        })

        # Layer 2-4: Exact delivered primary IDs, token count, and rendered packet text
        exam_primary_ids = list(dict.fromkeys(it.span.root_id for it in exam_receipt.plan.p1_primary))
        product_primary_ids = tw_meta["selected_source_ids"]
        self.assertEqual(product_primary_ids, exam_primary_ids)
        self.assertEqual(steno_trace["final_tokens"], exam_receipt.final_tokens)
        self.assertLessEqual(steno_trace["final_tokens"], TOTAL_BUDGET)
        self.assertLessEqual(count_tokens(product_resp.answer), TOTAL_BUDGET)
        self.assertEqual(product_resp.answer, exam_receipt.text)

        # Functional checks: temporal anchor, Five4 v2 correction, and supplementary-query-only hit all delivered
        self.assertIn("c_temporal", product_primary_ids)
        self.assertIn("c_hotel_v2", product_primary_ids)
        self.assertIn("c_supp_epipen", product_primary_ids)
        self.assertIn("Hotel Beta on Oak Avenue", product_resp.answer)
        self.assertIn("EpiPen", product_resp.answer)
        self.assertIn("2026-11-10", product_resp.answer)
        # Prove max_primary=18 capacity exceeds legacy 12 cap!
        self.assertGreater(len(product_primary_ids), 12)
        self.assertLessEqual(len(product_primary_ids), 18)

    def test_same_input_layer_by_layer_parity_arm20_weighted_rrf(self) -> None:
        """Arm 20 (primary_weight=1.5, floor=0) matches Exam Entry bit-for-bit."""
        exam_receipt, product_resp = self._run_both_paths(
            primary_weight=1.5,
            primary_top_k_floor=0,
            extra_env={
                ENV_STENO_V3_PRIMARY_WEIGHT: "1.5",
                ENV_STENO_V3_PRIMARY_TOP_K_FLOOR: "0",
            },
        )
        tw_meta = product_resp.metadata["twinwake"]
        steno_trace = product_resp.metadata["runtime_trace"]
        self.assertEqual(tw_meta["trace"]["selection_path"], "steno_v3")
        self.assertEqual(steno_trace["fusion_strategy"], {
            "mode": "weighted_rrf",
            "primary_weight": 1.5,
            "primary_top_k_floor": 0,
        })
        exam_primary_ids = list(dict.fromkeys(it.span.root_id for it in exam_receipt.plan.p1_primary))
        self.assertEqual(tw_meta["selected_source_ids"], exam_primary_ids)
        self.assertEqual(product_resp.answer, exam_receipt.text)
        self.assertEqual(steno_trace["final_tokens"], exam_receipt.final_tokens)

    def test_search_entry_switch_three_states(self) -> None:
        """Verify all 3 search entry switch states in reme/steps/index/search.py."""
        chunks, primary_query, _queries, q_embs = _build_realistic_corpus()
        store = _ParityFileStore(chunks, q_embs)
        base_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"REME_TWINWAKE", ENV_STENO_V3, ENV_STENO_V3_R4, "REME_SEARCH_LIMIT"}
        }

        # State 1: Default (both unset) -> Steno v3.2.1 + R4 with max_primary=18
        step_default = _make_search_step(store, {"query": primary_query}, pin_now=NOW)
        with patch.dict(os.environ, base_env, clear=True):
            resp_default = asyncio.run(step_default.execute())
        self.assertEqual(resp_default.metadata["twinwake"]["trace"]["selection_path"], "steno_v3")
        self.assertTrue(resp_default.metadata["runtime_trace"]["r4_reranker_active"])
        self.assertGreater(len(resp_default.metadata["twinwake"]["selected_source_ids"]), 12)

        # State 2: Rollback (REME_STENO_V3=0, REME_TWINWAKE unset) -> upstream ReMe native search
        step_native = _make_search_step(store, {"query": primary_query, "expand_links": False}, pin_now=None)
        with patch.dict(os.environ, {**base_env, ENV_STENO_V3: "0"}, clear=True):
            with patch("reme.twinwake.search.run_search", side_effect=AssertionError("Should not enter twinwake")):
                resp_native = asyncio.run(step_native.execute())
        self.assertNotIn("twinwake", resp_native.metadata)
        self.assertLessEqual(resp_native.metadata["counts"]["returned"], 5)

        # State 3: Legacy TwinWake (REME_STENO_V3=0, REME_TWINWAKE=1) -> legacy TwinWake (_MAX_SELECTED=12)
        step_legacy = _make_search_step(store, {"query": primary_query, "limit": 18}, pin_now=NOW)
        with patch.dict(
            os.environ,
            {**base_env, ENV_STENO_V3: "0", "REME_TWINWAKE": "1", "REME_V12_RETRIEVAL": "0"},
            clear=True,
        ):
            with patch(
                "reme.twinwake.search.build_selector",
                side_effect=RuntimeError("legacy_selector_stub"),
            ):
                resp_legacy = asyncio.run(step_legacy.execute())
        self.assertIn("twinwake", resp_legacy.metadata)
        self.assertEqual(resp_legacy.metadata["twinwake"]["trace"]["selection_path"], "fallback")
        self.assertLessEqual(len(resp_legacy.metadata["twinwake"]["selected_source_ids"]), 12)


if __name__ == "__main__":
    unittest.main()
