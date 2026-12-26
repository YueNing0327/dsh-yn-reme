"""Request-local Bala observation, including L3 retry, rejection and unfold paths."""
from __future__ import annotations

import pytest

from reme.twinwake.rb_v10_distill_bala import render_kept_spans, split_sentences, verify_substring_fidelity
from reme.twinwake.steno_v3.contracts import AdjudicationPlan, ChannelKind, EvidenceItem, PipelineProfile, SpanRef
from reme.twinwake.steno_v3.l0_auth import build_authorized_view
from reme.twinwake.steno_v3.l3_arbiter import CompressionObservation, _load_rb10_pruner, arbitrate_and_pack


def _case(budget=300, suffix="", supplements=()):
    body = " ".join(f"Sample segment {n} stores the distinct details of the voyage in a chapter." for n in range(60))
    body += suffix
    item = EvidenceItem(
        item_id="main",
        channel=ChannelKind.DIALOGUE,
        span=SpanRef("main", "local"),
        text=f"用户：details\n助手：{body}",
        user_text="details",
        assistant_text=body,
        allow_assistant_compress=True,
    )
    view = build_authorized_view(
        query="voyage records",
        raw_records=[],
        profile=PipelineProfile(total_budget=budget, include_contract=False),
    )
    return view, AdjudicationPlan((item,), (), supplements, (), False, False)


def _check_observation(plan, item, observation):
    assert item is plan.p1_primary[0]
    assert isinstance(observation, CompressionObservation)
    assert observation.spans == tuple(split_sentences(item.assistant_text))
    assert isinstance(observation.scores, tuple) and len(observation.scores) == len(observation.spans)
    assert set(observation.anchor_indices) <= set(observation.kept_indices) < set(range(len(observation.spans)))
    body, segments = render_kept_spans(item.assistant_text, observation.spans, observation.kept_indices)
    assert verify_substring_fidelity(item.assistant_text, segments)
    assert plan.text_overrides == {item.item_id: f"用户：{item.user_text}\n助手：{body}"}


def test_native_observer_does_not_change_the_plan():
    view, adj = _case()
    plain = arbitrate_and_pack(view, adj)
    events = []
    observed = arbitrate_and_pack(view, adj, observer=lambda item, obs: events.append((item, obs)))
    assert observed == plain
    (event,) = events
    _check_observation(observed, *event)


def test_pruner_caches_only_within_a_request_and_observes_only_the_accepted_quota():
    view, adj = _case()
    native = _load_rb10_pruner()
    calls = []
    selected = []
    for direction in (1, -1):
        events = []

        def score(query, spans, *, same_turn_user):
            calls.append((query, spans, same_turn_user))
            return [direction * n / len(spans) + 1.0 for n in range(len(spans))]

        plan = arbitrate_and_pack(view, adj, pruner=score, observer=lambda item, obs: events.append((item, obs)))
        assert plan.ledger.compressed_items > 1  # Multiple quota attempts for one turn.
        ((item, observation),) = events
        _check_observation(plan, item, observation)
        assert calls[-1] == (view.query, observation.spans, item.user_text)
        assert observation.scores[0] > 1.0  # Native fact-preservation bonuses, not raw model score.
        selected.append(observation.kept_indices)

    assert len(calls) == 2 and selected[0] != selected[1]
    assert _load_rb10_pruner() is native


@pytest.mark.parametrize("suffix", [" [...]", " ```code```"])
def test_ambiguous_or_code_folds_are_not_refillable(suffix):
    events = []
    plan = arbitrate_and_pack(*_case(suffix=suffix), observer=lambda item, obs: events.append(obs))
    assert plan.text_overrides and not events


def test_discarded_or_unfolded_proposals_never_escape_l3():
    event = EvidenceItem("event", ChannelKind.EVENT, SpanRef("event", "local"), "Short event.")
    for view, adj in (_case(20), _case(1100, supplements=(event,))):
        events = []
        plan = arbitrate_and_pack(view, adj, observer=lambda item, obs: events.append(obs))
        assert plan.ledger.compressed_items > 0
        assert not plan.text_overrides and not events
        assert bool(plan.p1_primary) == bool(adj.supplement_candidates)


@pytest.mark.parametrize("failure", ["empty", "nonfinite", "exception"])
def test_fallback_scores_are_never_offered_for_refill(failure):
    def score(query, spans, *, same_turn_user):
        if failure == "exception":
            raise ValueError("unavailable")
        return [] if failure == "empty" else [float("nan")] * len(spans)

    events = []
    plan = arbitrate_and_pack(*_case(), pruner=score, observer=lambda item, obs: events.append(obs))
    assert plan.text_overrides and not events
