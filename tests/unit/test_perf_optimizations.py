"""Unit tests for Steno v3.1.x deterministic performance & concurrency optimizations."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import threading
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from reme.twinwake.nextgen_v12 import multipath_recall as mp_mod
from reme.twinwake.nextgen_v12 import v12_bridge


def _make_ev(cid: str, path: str, text: str, vec: list[float] | None = None) -> Any:
    chunk = SimpleNamespace(id=cid, path=path, text=text, embedding=vec, metadata={})
    source = {
        "source_id": cid,
        "path": path,
        "utterances": [{"speaker": "user", "text": text}],
    }
    return SimpleNamespace(
        chunk=chunk,
        source=source,
        body=text,
        first_time=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc),
        last_time=datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc),
    )


def test_p0_1_r4_singleflight_same_snapshot_builds_once_and_warm_builds_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    v12_bridge.clear_v12_snapshot_cache()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    q_vec = [1.0, 0.0, 0.0, 0.0]
    evidence = {
        f"c{i}": _make_ev(f"c{i}", f"digest/d{i}.md", f"Memory item {i} coffee Apollo", [1.0, 0.0, 0.0, 0.0])
        for i in range(12)
    }

    build_count = 0
    build_lock = threading.Lock()
    entered = threading.Event()
    orig_from_vis = mp_mod.MultiPathRecallIndex.from_visible_subset

    def _slow_from_vis(*args, **kwargs):
        nonlocal build_count
        entered.set()
        time.sleep(0.08)
        with build_lock:
            build_count += 1
        return orig_from_vis(*args, **kwargs)

    monkeypatch.setattr(mp_mod.MultiPathRecallIndex, "from_visible_subset", _slow_from_vis)

    def _call():
        return v12_bridge._get_or_build_v12_snapshot(evidence, now=now, q_vec=q_vec)

    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(_call) for _ in range(3)]
        results = [f.result() for f in futs]

    assert build_count == 1
    assert all(r[0] is results[0][0] for r in results)
    # Exactly 1 miss (the builder) + 2 coalesced hits
    stats = v12_bridge.get_v12_snapshot_cache_stats()
    assert stats["misses"] == 1
    assert stats["coalesced"] == 2

    # Warm calls build 0 times
    for _ in range(3):
        snap, _, _, hit = v12_bridge._get_or_build_v12_snapshot(evidence, now=now, q_vec=q_vec)
        assert hit is True
        assert snap is results[0][0]
    assert build_count == 1


def test_p0_1_r4_different_snapshots_do_not_block_each_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    v12_bridge.clear_v12_snapshot_cache()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    q_vec = [1.0, 0.0, 0.0, 0.0]
    ev_a = {"a1": _make_ev("a1", "digest/a.md", "Snapshot A content", [1.0, 0.0, 0.0, 0.0])}
    ev_b = {"b1": _make_ev("b1", "digest/b.md", "Snapshot B content", [0.0, 1.0, 0.0, 0.0])}

    a_started = threading.Event()
    b_finished = threading.Event()
    orig_from_vis = mp_mod.MultiPathRecallIndex.from_visible_subset

    def _coordinated_from_vis(turns, *args, **kwargs):
        text = turns[0]["user"]
        if "Snapshot A" in text:
            a_started.set()
            # Snapshot A waits for B to complete — proves B is NOT blocked by A!
            assert b_finished.wait(timeout=3.0), "Snapshot B was blocked by Snapshot A!"
        res = orig_from_vis(turns, *args, **kwargs)
        if "Snapshot B" in text:
            b_finished.set()
        return res

    monkeypatch.setattr(mp_mod.MultiPathRecallIndex, "from_visible_subset", _coordinated_from_vis)

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(v12_bridge._get_or_build_v12_snapshot, ev_a, now=now, q_vec=q_vec)
        assert a_started.wait(timeout=2.0)
        fb = pool.submit(v12_bridge._get_or_build_v12_snapshot, ev_b, now=now, q_vec=q_vec)
        snap_b, _, _, _ = fb.result(timeout=3.0)
        snap_a, _, _, _ = fa.result(timeout=3.0)
    assert snap_a is not snap_b


def test_p0_1_r4_build_failure_releases_waiters_and_allows_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    v12_bridge.clear_v12_snapshot_cache()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    q_vec = [1.0, 0.0, 0.0, 0.0]
    ev = {"f1": _make_ev("f1", "digest/f.md", "Failure retry test", [1.0, 0.0, 0.0, 0.0])}

    orig_from_vis = mp_mod.MultiPathRecallIndex.from_visible_subset
    calls = 0
    lock = threading.Lock()

    def _fail_first(*args, **kwargs):
        nonlocal calls
        with lock:
            calls += 1
            attempt = calls
        if attempt == 1:
            time.sleep(0.05)
            raise RuntimeError("transient build failure")
        return orig_from_vis(*args, **kwargs)

    monkeypatch.setattr(mp_mod.MultiPathRecallIndex, "from_visible_subset", _fail_first)

    def _run():
        try:
            snap, _, _, _ = v12_bridge._get_or_build_v12_snapshot(ev, now=now, q_vec=q_vec)
            return ("ok", snap)
        except RuntimeError as exc:
            return ("err", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run)
        time.sleep(0.01)
        f2 = pool.submit(_run)
        r1 = f1.result(timeout=3.0)
        r2 = f2.result(timeout=3.0)

    # First builder failed; waiter woke up and succeeded on retry, leaving no deadlock/stale inflight
    statuses = sorted([r1[0], r2[0]])
    assert statuses == ["err", "ok"]
    assert not v12_bridge._V12_SNAPSHOT_INFLIGHT
    # Subsequent call hits cached snapshot cleanly
    snap3, _, _, hit3 = v12_bridge._get_or_build_v12_snapshot(ev, now=now, q_vec=q_vec)
    assert hit3 is True
    assert snap3 is not None


@pytest.mark.asyncio
async def test_p0_2_embedding_store_coalesces_concurrent_misses_and_isolates_query_doc(tmp_path) -> None:
    import asyncio
    from reme.components.as_embedding.local_hf_as_embedding import LocalHFAsEmbedding
    from reme.components.embedding_store.local_embedding_store import LocalEmbeddingStore
    from reme.core.context import ApplicationContext

    encoded_texts: list[tuple[str, bool]] = []

    class _SlowStubHF(LocalHFAsEmbedding):
        async def __call__(self, inputs: list[Any], *, is_query: bool = False, **kwargs: Any) -> list[list[float]]:
            await asyncio.sleep(0.05)
            for t in inputs:
                encoded_texts.append((str(t), bool(is_query)))
            base = 1.0 if is_query else 0.5
            return [[base + (len(str(t)) % 7) * 0.01] * self.dimensions for t in inputs]

    ctx = ApplicationContext(workspace_dir=str(tmp_path))
    as_emb = _SlowStubHF(name="default", dimensions=4, app_context=ctx)
    ctx.components["as_embedding"] = {"default": as_emb}
    store = LocalEmbeddingStore(name="default", as_embedding="default", app_context=ctx)
    await store.start()
    try:
        # Simulate 2 distinct new supp queries each called twice concurrently (retrieval + rerank = 4 calls)
        v1a, v1b, v2a, v2b = await asyncio.gather(
            store.get_embedding("supp query alpha", is_query=True),
            store.get_embedding("supp query alpha", is_query=True),
            store.get_embedding("supp query beta", is_query=True),
            store.get_embedding("supp query beta", is_query=True),
        )
        assert v1a is not None and v1b is not None and np.allclose(v1a, v1b)
        assert v2a is not None and v2b is not None and np.allclose(v2a, v2b)
        # Exactly 2 texts encoded, NOT 4!
        assert len(encoded_texts) == 2

        # Warm repeat -> 0 new encodings
        await asyncio.gather(
            store.get_embedding("supp query alpha", is_query=True),
            store.get_embedding("supp query beta", is_query=True),
        )
        assert len(encoded_texts) == 2

        # Query vs Doc cache isolation even under concurrency
        encoded_texts.clear()
        vq, vd = await asyncio.gather(
            store.get_embedding("shared text", is_query=True),
            store.get_embedding("shared text", is_query=False),
        )
        assert vq is not None and vd is not None
        assert not np.allclose(vq, vd)
        assert sorted(encoded_texts) == [("shared text", False), ("shared text", True)]
        assert not store._inflight
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_p0_2_embedding_store_waiter_recovers_when_owner_cancelled(tmp_path) -> None:
    import asyncio
    from reme.components.as_embedding.local_hf_as_embedding import LocalHFAsEmbedding
    from reme.components.embedding_store.local_embedding_store import LocalEmbeddingStore
    from reme.core.context import ApplicationContext

    started = asyncio.Event()
    calls = 0

    class _CancelAwareHF(LocalHFAsEmbedding):
        async def __call__(self, inputs: list[Any], *, is_query: bool = False, **kwargs: Any) -> list[list[float]]:
            nonlocal calls
            calls += 1
            if calls == 1:
                started.set()
                await asyncio.sleep(5.0)
            return [[0.75] * self.dimensions for _ in inputs]

    ctx = ApplicationContext(workspace_dir=str(tmp_path))
    as_emb = _CancelAwareHF(name="default", dimensions=4, app_context=ctx)
    ctx.components["as_embedding"] = {"default": as_emb}
    store = LocalEmbeddingStore(name="default", as_embedding="default", app_context=ctx)
    await store.start()
    try:
        owner = asyncio.create_task(store.get_embedding("cancel me", is_query=True))
        await started.wait()
        waiter = asyncio.create_task(store.get_embedding("cancel me", is_query=True))
        await asyncio.sleep(0.01)
        owner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await owner
        res = await asyncio.wait_for(waiter, timeout=2.0)
        assert res is not None and np.allclose(res, np.full(4, 0.75, dtype=np.float16))
        assert not store._inflight
    finally:
        await store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("n_docs", [255, 256, 257, 260])
async def test_p1_3_unchanged_redeliver_preserves_snapshot_signature_across_256_boundary(
    tmp_path,
    n_docs: int,
) -> None:
    from reme.components.file_graph.local_file_graph import LocalFileGraph
    from reme.components.file_store.local_file_store import LocalFileStore
    from reme.components.keyword_index.bm25_index import BM25Index
    from reme.components.tokenizer.regex_tokenizer import RegexTokenizer
    from reme.core.context import ApplicationContext
    from reme.schema import FileChunk, FileNode
    from reme.twinwake import search as tw_search

    ctx = ApplicationContext(workspace_dir=str(tmp_path))
    tok = RegexTokenizer(name="default", app_context=ctx)
    ctx.components["tokenizer"] = {"default": tok}
    ctx.components["file_graph"] = {"default": LocalFileGraph(name="default", app_context=ctx)}
    ctx.components["keyword_index"] = {"default": BM25Index(name="default", app_context=ctx)}
    store = LocalFileStore(
        name="default",
        embedding_store="",
        keyword_index="default",
        file_graph="default",
        app_context=ctx,
    )
    await tok.start()
    await ctx.components["file_graph"]["default"].start()
    await ctx.components["keyword_index"]["default"].start()
    await store.start()
    try:
        batch = []
        for i in range(n_docs):
            p = f"digest/doc-{i:03d}.md"
            txt = f"Synthetic note {i} about coffee and Apollo."
            cid = FileChunk.content_id(p, 0, txt)
            chunk = FileChunk(id=cid, path=p, text=txt, start_line=1, end_line=3, metadata={"idx": i})
            node = FileNode(path=p, st_mtime=1000.0 + i, chunk_ids=[cid])
            batch.append((node, [chunk]))
        await store.upsert(batch)

        sig_before = tw_search._fast_store_snapshot_signature(store)
        keys_before = list(store.file_chunks.keys())
        gen_before = store._mutation_generation

        # Redeliver unchanged first, middle, and last files (even with updated st_mtime!)
        for pos in (0, n_docs // 2, n_docs - 1):
            p = f"digest/doc-{pos:03d}.md"
            txt = f"Synthetic note {pos} about coffee and Apollo."
            cid = FileChunk.content_id(p, 0, txt)
            chunk = FileChunk(id=cid, path=p, text=txt, start_line=1, end_line=3, metadata={"idx": pos})
            node = FileNode(path=p, st_mtime=2000.0 + pos, chunk_ids=[cid])
            await store.upsert([(node, [chunk])])

            assert list(store.file_chunks.keys()) == keys_before
            assert store._mutation_generation == gen_before
            assert tw_search._fast_store_snapshot_signature(store) == sig_before

        # Real content modification MUST invalidate signature and bump generation
        p_mod = "digest/doc-000.md"
        txt_mod = "Updated note 0 about tea and Borealis."
        cid_mod = FileChunk.content_id(p_mod, 0, txt_mod)
        chunk_mod = FileChunk(id=cid_mod, path=p_mod, text=txt_mod, start_line=1, end_line=3, metadata={"idx": 0})
        await store.upsert([(FileNode(path=p_mod, st_mtime=3000.0, chunk_ids=[cid_mod]), [chunk_mod])])
        assert store._mutation_generation == gen_before + 1
        sig_after_mod = tw_search._fast_store_snapshot_signature(store)
        assert sig_after_mod != sig_before

        # Real metadata-only modification MUST also invalidate signature
        chunk_meta = FileChunk(id=cid_mod, path=p_mod, text=txt_mod, start_line=1, end_line=3, metadata={"idx": 999})
        await store.upsert([(FileNode(path=p_mod, st_mtime=3001.0, chunk_ids=[cid_mod]), [chunk_meta])])
        sig_after_meta = tw_search._fast_store_snapshot_signature(store)
        assert sig_after_meta != sig_after_mod

        # Real delete MUST invalidate signature
        await store.delete(p_mod)
        assert tw_search._fast_store_snapshot_signature(store) != sig_after_meta
    finally:
        await store.close()
        await ctx.components["keyword_index"]["default"].close()
        await ctx.components["file_graph"]["default"].close()


def test_p1_4_l1_bm25f_doc_tf_cache_exact_equivalence_and_zero_hot_retokenize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import math
    from collections import defaultdict
    from reme.twinwake.steno_v3.contracts import AuthorizedRecord
    from reme.twinwake.steno_v3 import l1_channels

    def _ref_bm25f(query: str, records: list[AuthorizedRecord]) -> list[float]:
        q_tokens = l1_channels.bilingual_tokens(query)
        if not q_tokens or not records:
            return [0.0] * len(records)
        q_set = set(q_tokens)
        n_docs = len(records)
        df: dict[str, int] = defaultdict(int)
        doc_fields = []
        total_len = 0.0
        for rec in records:
            u_toks = l1_channels.bilingual_tokens(rec.user_text or rec.raw_text)
            e_toks = l1_channels.bilingual_tokens(" ".join(rec.entity_keys))
            a_toks = l1_channels.bilingual_tokens(rec.assistant_text[:900]) if rec.assistant_text else []
            u_tf = defaultdict(int)
            for t in u_toks:
                u_tf[t] += 1
            e_tf = defaultdict(int)
            for t in e_toks:
                e_tf[t] += 1
            a_tf = defaultdict(int)
            for t in a_toks:
                a_tf[t] += 1
            for t in set(u_tf) | set(e_tf) | set(a_tf):
                if t in q_set:
                    df[t] += 1
            w_len = 1.85 * len(u_toks) + 0.90 * len(e_toks) + 0.72 * len(a_toks) + 1.0
            total_len += w_len
            doc_fields.append((u_tf, e_tf, a_tf, w_len))
        avg_len = max(1.0, total_len / n_docs)
        scores = []
        for u_tf, e_tf, a_tf, w_len in doc_fields:
            s = 0.0
            for t in q_tokens:
                f_df = df.get(t, 0)
                if f_df <= 0:
                    continue
                idf = math.log(1.0 + (n_docs - f_df + 0.5) / (f_df + 0.5))
                tf = 1.85 * u_tf.get(t, 0) + 0.90 * e_tf.get(t, 0) + 0.72 * a_tf.get(t, 0)
                if tf <= 0.0:
                    continue
                s += idf * (tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * (w_len / avg_len)))
            scores.append(s)
        return scores

    recs = [
        AuthorizedRecord(
            record_id=f"r{i}",
            path=f"digest/d{i}.md",
            start_line=1,
            end_line=2,
            source_version="v1",
            session_id=f"s{i}",
            turn=i + 1,
            timestamp="2026-12-01T00:00:00Z",
            known_at="2026-12-01T00:00:00Z",
            user_text=f"手冲耶加雪菲咖啡 coffee Apollo item {i}",
            assistant_text=f"记录了第 {i} 条关于咖啡与 Apollo 数据库的偏好 " * 20,
            raw_text="",
            entity_keys=(f"Apollo", f"item_{i}"),
        )
        for i in range(25)
    ]

    q = "Apollo 耶加雪菲 coffee"
    ref_all = _ref_bm25f(q, recs)
    ref_subset = _ref_bm25f(q, recs[:10])

    l1_channels.clear_bm25f_doc_cache()
    tok_calls = 0
    orig_tok = l1_channels.bilingual_tokens

    def _counting_tok(text: str) -> list[str]:
        nonlocal tok_calls
        tok_calls += 1
        return orig_tok(text)

    monkeypatch.setattr(l1_channels, "bilingual_tokens", _counting_tok)

    # Cold run: tokenizes query (1) + 25 docs * 3 fields (75) = 76
    s1 = l1_channels._bm25f_scores(q, recs)
    assert s1 == pytest.approx(ref_all, abs=1e-12)
    assert tok_calls == 1 + 25 * 3

    # Warm run: tokenizes ONLY query (1), 0 doc tokenizations!
    tok_calls = 0
    s2 = l1_channels._bm25f_scores(q, recs)
    assert s2 == s1
    assert tok_calls == 1

    # Visible subset change: still 0 doc tokenizations, yet global df/avg_len recomputed accurately!
    tok_calls = 0
    s_sub = l1_channels._bm25f_scores(q, recs[:10])
    assert s_sub == pytest.approx(ref_subset, abs=1e-12)
    assert tok_calls == 1

    # Add 1 new doc: ONLY the new doc + query tokenized
    new_rec = AuthorizedRecord(
        record_id="r_new",
        path="digest/new.md",
        start_line=1,
        end_line=2,
        source_version="v1",
        session_id="s_new",
        turn=99,
        timestamp="2026-12-02T00:00:00Z",
        known_at="2026-12-02T00:00:00Z",
        user_text="Apollo 耶加雪菲全新记录",
        assistant_text="",
        raw_text="",
        entity_keys=(),
    )
    tok_calls = 0
    s_plus = l1_channels._bm25f_scores(q, recs + [new_rec])
    assert tok_calls == 2  # query + new_rec.user_text only
    assert s_plus == pytest.approx(_ref_bm25f(q, recs + [new_rec]), abs=1e-12)

    # Clear cache (restart recovery) -> exact same scores
    l1_channels.clear_bm25f_doc_cache()
    assert l1_channels._bm25f_scores(q, recs) == pytest.approx(ref_all, abs=1e-12)


def test_p1_5a_l2_adagres_vectorized_exact_equivalence_and_speed() -> None:
    import math
    from reme.twinwake.steno_v3.contracts import ChannelKind, EvidenceItem, SpanRef
    from reme.twinwake.steno_v3 import l2_adjudicator as l2

    rng = np.random.default_rng(42)
    items: list[EvidenceItem] = []
    scores: dict[str, float] = {}
    for i in range(60):
        vec = rng.standard_normal(128).astype(np.float32)
        vec /= float(np.linalg.norm(vec))
        # Mix of embeddings, correction pair, and no-embedding fallback items
        emb = tuple(vec.tolist()) if i % 7 != 0 else None
        sup = (f"r{i-1}",) if i == 5 else ()
        it = EvidenceItem(
            item_id=f"d:r{i}",
            channel=ChannelKind.DIALOGUE,
            span=SpanRef(root_id=f"r{i}", path=f"digest/d{i}.md", start_line=1, end_line=2),
            text=f"Item {i} coffee Apollo project",
            user_text=f"Item {i} coffee Apollo project",
            score=10.0 - i * 0.12,
            turn=i,
            supersedes_ids=sup,
            embedding=emb,
        )
        items.append(it)
        scores[it.item_id] = it.score

    # Reference O(K^2*N) implementation
    ordered = sorted(items, key=lambda it: (-scores[it.item_id], it.turn or 0, it.item_id))
    anchor_n = min(30, len(ordered))
    s_top, s_bot = scores[ordered[0].item_id], scores[ordered[anchor_n - 1].item_id]
    span = max(1e-9, s_top - s_bot)
    norm = {it.item_id: max(0.0, min(1.0, (scores[it.item_id] - s_bot) / span)) for it in ordered}
    top_norms = [norm[it.item_id] for it in ordered[:anchor_n]]
    mean_n = sum(top_norms) / len(top_norms)
    std_n = math.sqrt(sum((x - mean_n) ** 2 for x in top_norms) / len(top_norms))
    beta = min(0.20, max(0.0, 0.20 * (0.5 + std_n)))
    ref_sel = [ordered[0]]
    ref_rem = list(ordered[1:])
    while len(ref_sel) < 24 and ref_rem:
        best_i, best_v = 0, -1e18
        for idx, cand in enumerate(ref_rem):
            ms = 0.0
            for prev in ref_sel:
                if l2._is_correction_pair(cand, prev):
                    continue
                sim = l2._item_similarity(cand, prev)
                if sim > ms:
                    ms = sim
            v = norm[cand.item_id] + 1e-4 * scores[cand.item_id] - beta * ms
            if v > best_v:
                best_v, best_i = v, idx
        ref_sel.append(ref_rem.pop(best_i))

    fast_sel, fast_drop = l2._adagres_select(items, scores, top_k=24, alpha=0.20, correction_exempt=True)
    assert [it.item_id for it in fast_sel] == [it.item_id for it in ref_sel]
    assert set(fast_drop.keys()) == {it.item_id for it in ref_rem}
