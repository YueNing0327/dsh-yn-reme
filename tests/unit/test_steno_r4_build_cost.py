"""R4's optional indexes must stay lazy, snapshot-local and numerically unchanged."""

from concurrent.futures import ThreadPoolExecutor
import math

import numpy as np
import pytest

from reme.twinwake.nextgen_v12 import _recall_tracks as tracks
from reme.twinwake.nextgen_v12 import _recall_utils as utils


@pytest.mark.parametrize("numpy", [True, False])
def test_flat_fallback_is_singleflight_over_frozen_capped_fields(monkeypatch, numpy):
    monkeypatch.setattr(tracks, "_HAS_NUMPY", numpy)
    monkeypatch.setattr(utils, "_HAS_NUMPY", numpy)
    turns = [
        dict(user="alpha alpha 计划", assistant="alpha beta TRUNCATED", date="2025-12-10"),
        dict(user="beta 计划", assistant="alpha", date="2025-12-11"),
        dict(user="gamma", assistant="beta", date="2025-12-12"),
    ]
    index = tracks.FieldedBM25FClean(turns, asst_char_cap=10)
    original = list(index.score_all("alpha 计划 beta alpha"))
    assert index._flat_postings is None
    turns[0].update(user="changed", assistant="changed")
    turns.clear()

    builds = []
    build = index._build_flat_postings

    def counted():
        builds.append(True)
        return build()

    monkeypatch.setattr(index, "_build_flat_postings", counted)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: index.flat_postings, range(16)))
    assert len(builds) == 1 and all(item is results[0] for item in results)
    assert not index._flat_fields
    assert list(index.flat_postings) == ["alpha", "计", "划", "计划", "beta", "gamma"]
    assert list(index.score_all("alpha 计划 beta alpha")) == original

    def weight(tf, df, length):
        norm = 0.25 + 0.75 * (length / (14 / 3))
        idf = math.log((3 - df + 0.5) / (df + 0.5) + 1.0)
        return idf * (tf * 2.2) / (tf + 1.2 * norm)

    # Flat includes the two capped fields, not header words or date terms.
    assert list(index.score_single_field("alpha alpha 2025 changed truncated")) == [
        2 * weight(3, 2, 7),
        2 * weight(1, 2, 5),
        0.0,
    ]
    assert list(index.score_single_field("beta")) == [weight(1, 3, length) for length in (7, 5, 2)]


def test_lazy_failure_can_retry_and_empty_index_is_valid(monkeypatch):
    index = tracks.FieldedBM25FClean([{"user": "retained"}])
    with monkeypatch.context() as patch:
        patch.setattr(tracks, "tokenize_lexical", lambda _: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            _ = index.flat_postings
    assert "retained" in index.flat_postings
    assert tracks.FieldedBM25FClean([]).flat_postings == {}


def test_graph_filters_before_gate_and_freezes_deferred_centroids(monkeypatch):
    text = "alpha bravo charlie delta echo common"
    turns = [dict(user=t) for t in (text, text, "common shareonly broad", "common shareonly broad", "common broad")]
    vectors = np.array([[1.0, 0.0], [0.0, 1.0], [1.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
    sessions = ["s", "t", "x", "x", "z"]
    graph = tracks.EntityPassageGraph2HopClean(turns, sessions, vectors)
    # "common" exceeds max_df, "shareonly" occurs twice in one session.
    assert graph.e_list == ["alpha", "bravo", "charlie", "delta", "echo", "broad"]
    assert graph.has_centroids and graph._centroid_inputs is not None
    assert graph.expand("alpha", set(range(5)), [0], [1])[0] == [1]
    assert graph._centroids is None
    vectors.fill(0)
    graph.e_sorted_turns["alpha"].clear()
    with monkeypatch.context() as patch:
        patch.setattr(np.linalg, "norm", lambda *args, **kwargs: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            _ = graph.e_coherence
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: (graph.e_centroids, graph.e_coherence), range(16)))
    assert graph._centroid_inputs is None
    assert all(v is graph.e_centroids and c is graph.e_coherence for v, c in results)
    np.testing.assert_allclose(graph.e_centroids[:5], np.full((5, 2), 1 / math.sqrt(2)))
    np.testing.assert_allclose(graph.e_coherence[:5], np.full(5, 1 / math.sqrt(2)))
    np.testing.assert_allclose(graph.e_centroids[5], np.array([2, 1]) / math.sqrt(5))
    assert graph.expand("alpha", set(range(5)), [0], [1], q_vec=[1, 0], use_coherence_gate=True)[0] == [1]

    vectors[0, 0] = np.nan
    with pytest.raises(ValueError, match="Non-finite"):
        tracks.EntityPassageGraph2HopClean(turns, sessions, vectors)
