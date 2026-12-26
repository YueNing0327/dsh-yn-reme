"""S2 ranking is a read-only view of native candidates, not another retrieval."""

from dataclasses import replace
import math

import pytest

from reme.twinwake.steno_v3.contracts import ChannelKind, EvidenceItem, SpanRef
from reme.twinwake.steno_v3.refill_rank import RankedCandidates, rank_candidates


def _item(key, text, **fields):
    return EvidenceItem(key, ChannelKind.DIALOGUE, SpanRef(f"root-{key}", "local"), text, user_text=text, **fields)


ANCHOR = _item("anchor", "shore")
MIDDLE = _item("middle", "narrow")
TAIL = _item("tail", "phase 8")
SCORES = {"anchor": 1.0, "middle": 0.001, "tail": 0.0}
VECTORS = {"anchor": (1.0, 0.0), "middle": (0.0, 1.0), "tail": (1.0, 0.0)}


def _rank(items, primary, **changes):
    options = dict(alpha=0.2, correction_exempt=True, query="", eligible=set(SCORES), vectors=VECTORS, head=1)
    return rank_candidates(items, SCORES, primary, **(options | changes))


def test_no_tail_preserves_native_scores_and_no_eligible_slot_does_not_widen_scope():
    items = (ANCHOR, MIDDLE, TAIL)
    assert _rank(items, items[:2], eligible={"tail"}) == RankedCandidates((), {}, frozenset(), 0)
    assert _rank(items, items[:2], eligible=set()) == RankedCandidates((), {}, frozenset(), 0)
    locked = _rank(items, items[:2], head=2)
    assert locked == RankedCandidates(items[:2], {"anchor": 1.0, "middle": 0.001}, frozenset(), 0)
    restricted = _rank(items, items[:2], eligible={"anchor", "tail"})
    assert restricted == RankedCandidates((ANCHOR,), {"anchor": 1.0}, frozenset(), 0)


def test_real_edge_changes_tail_only_and_exports_utility_before_diversity():
    items = [TAIL, ANCHOR, MIDDLE]
    primary = [ANCHOR, MIDDLE]
    ranked = _rank(items, primary)
    assert ranked.items[0] is ANCHOR and ranked.items[1] is TAIL
    assert items == [TAIL, ANCHOR, MIDDLE] and primary == [ANCHOR, MIDDLE]
    assert ranked.positive_ids == {"tail"} and ranked.pool_size == 3
    floor = 0.02 * math.exp(-1)
    assert ranked.scores["tail"] == pytest.approx(floor + 0.12 * 0.75 * 0.55 * (1 - floor / 0.45))

    # Item embeddings, unlike the optional graph side vectors, also incur L2's diversity penalty.
    embedded = tuple(replace(item, embedding=VECTORS[item.item_id]) for item in (ANCHOR, MIDDLE, TAIL))
    penalized = _rank(embedded, embedded[:2], vectors=None)
    assert penalized.items == embedded[:2]
    assert penalized.scores == ranked.scores
    assert penalized.positive_ids == {"tail"}  # Still part of E, even when outside the shortlist.


def test_ineligible_slot_is_never_reused_or_returned():
    extra = _item("extra", "unknown")
    items = [ANCHOR, extra, MIDDLE, TAIL]
    ranked = rank_candidates(
        items, SCORES | {"extra": 0.8}, items[:3],
        alpha=0, correction_exempt=False, query="", eligible=set(SCORES), vectors=VECTORS, head=1,
    )
    assert ranked.items == (ANCHOR, TAIL)
    assert ranked.pool_size == 3 and set(ranked.scores) == set(SCORES)


def test_displacement_of_correction_vetoes_order_not_graph_values():
    update = replace(MIDDLE, supersedes_ids=("root-tail",))
    items = (ANCHOR, update, TAIL)
    ranked = _rank(items, items[:2])
    assert ranked.items == items[:2]
    assert ranked.scores["tail"] > ranked.scores["middle"]
    assert ranked.positive_ids == {"tail"}
    assert _rank(items, items).items == items  # Reordering would invert a correction pair.


@pytest.mark.parametrize("tail", [replace(TAIL, span=ANCHOR.span), replace(TAIL, user_text=ANCHOR.user_text)])
def test_same_source_or_duplicate_user_text_cannot_supply_an_edge(tail):
    items = (ANCHOR, MIDDLE, tail)
    assert not _rank(items, items).positive_ids


def test_strong_query_alone_is_not_an_edge_and_graph_does_not_propagate():
    direct = _item("tail", "zebra kite pine launch")
    items = (ANCHOR, MIDDLE, direct)
    assert not _rank(items, items, query=direct.user_text, vectors=None).positive_ids
    # Middle is connected to anchor and tail. Tail has no direct edge to anchor.
    side = {"anchor": (1.0, 0.0), "middle": (0.8, 0.6), "tail": (0.28, 0.96)}
    assert _rank(items, items, vectors=side).positive_ids == {"middle"}


def test_native_identity_and_unique_ids_are_required():
    items = (ANCHOR, MIDDLE, TAIL)
    with pytest.raises(ValueError):
        _rank(items, (replace(ANCHOR),))
    with pytest.raises(ValueError):
        _rank(items + (TAIL,), items)
