"""Balanced, request-local refill of a committed Steno packet.

The native receipt is the rollback point. L4 alone produces text and bills
the whole packet. Every successful edit is invertible to the preceding
receipt; induction therefore preserves all of BaseDelivered.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from itertools import islice
from math import isfinite
from typing import Literal, Mapping

from ..rb_v10_distill_bala.bala_packer import render_kept_spans, verify_substring_fidelity
from . import l1_channels, l3_arbiter, l4_renderer
from .contracts import (
    TOTAL_BUDGET,
    AuthorizedRecord,
    AuthorizedView,
    ChannelKind,
    EvidenceItem,
    PackingPlan,
    RenderReceipt,
)
from .l3_arbiter import CompressionObservation
from .l4_renderer import DisplayOverrides, _format_item_block, count_tokens
from .refill_checks import DIALOGUE_CHANNELS, compact_projection, delivered_items, only_insertion, only_replacements
from .refill_rank import RankedCandidates

_COMPACT_MIN = 3900
_TOP_UNDELIVERED = 24
_MAX_ADDED = 8
_PREFILTER_SLACK = 8


def approve_sentences(count: int, offers: int) -> bool:
    """A rejected partial S3 prefix voids the entire transaction, including S2."""
    if not 0 <= count <= offers:
        raise ValueError("Invalid sentence counts")
    return count in (0, offers) or (count <= 16 and 32 * count >= offers)


def dialogue_mode(pool_size: int, positives: int, offers: int) -> Literal["off", "frontier", "all"]:
    if offers >= 20:
        return "all"
    if offers and 0 < 4 * positives <= 3 * pool_size:
        return "frontier"
    return "off"


def _utc(timestamp: str | None) -> datetime | None:
    # Unlike ordinary display ordering, a naive timestamp is not evidence of recency.
    if not isinstance(timestamp, str):
        return None
    try:
        value = datetime.fromisoformat(timestamp)
        return value.astimezone(timezone.utc) if value.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _authorized(item: EvidenceItem, record: AuthorizedRecord | None, view: AuthorizedView) -> bool:
    return (
        item.channel == ChannelKind.DIALOGUE and record is not None
        and item.span == l1_channels._make_span(record)
        and (item.user_text, item.assistant_text, item.turn, item.timestamp, item.known_at)
        == (record.user_text, record.assistant_text, record.turn, record.timestamp, record.known_at)
        and item.text == l1_channels._format_dialogue_text(record, pair_enabled=view.profile.enable_dialogue_pairing)
        and (not item.date_clue_text or item.date_clue_text == record.extra.get("date_clue_text"))
    )


@dataclass(frozen=True, slots=True)
class _Dialogue:
    item: EvidenceItem
    cost: int
    score: float

    @property
    def density(self) -> float:
        return self.score / max(24, self.cost) ** 0.65


def _dialogues(
    view: AuthorizedView,
    old: tuple[EvidenceItem, ...],
    candidates: tuple[EvidenceItem, ...],
    ranked: RankedCandidates,
    eligible: frozenset[str],
) -> list[_Dialogue]:
    records = {record.record_id: record for record in view.records}
    offers = []
    for item in candidates[:_TOP_UNDELIVERED]:
        if item.item_id not in eligible or not _authorized(item, records.get(item.item_id), view):
            continue
        score = ranked.scores[item.item_id]
        if not isfinite(score):
            raise ValueError("Non-finite dialogue score")
        offers.append(_Dialogue(item, count_tokens(_format_item_block(item, {}) + "\n\n"), score))

    mode = dialogue_mode(ranked.pool_size, len(ranked.positive_ids), len(offers))
    if mode == "off":
        return []
    offers.sort(key=lambda offer: -offer.density)  # Stable in shadow rank order.
    if mode == "all":
        return offers
    dates = [_utc(it.timestamp) for it in old if it.channel in DIALOGUE_CHANNELS and it.user_text]
    if not dates or None in dates:
        return []
    cutoff = max(date for date in dates if date is not None)
    # Reserve two attempts, not two successes. Never promote a substitute on rejection.
    frontier = (
        offer for offer in offers
        if offer.item.item_id in ranked.positive_ids
        and (time := _utc(offer.item.timestamp)) is not None
        and time > cutoff
    )
    return list(islice(frontier, 2))


class _Packed:
    """Apply the same fragment, root and verbatim exclusions as L3, plus correction ordering."""

    def __init__(
        self, view: AuthorizedView, old: tuple[EvidenceItem, ...], candidates: tuple[EvidenceItem, ...]
    ) -> None:
        self.roots: set[str] = set()
        self.coordinates: list[EvidenceItem] = []
        self.words: set[str] = set()
        self.ids: set[str] = set()
        self.newer: dict[str, set[str]] = {}
        for item in old:
            self.add(item)
        for record in view.records:
            for key in record.supersedes_ids:
                self.newer.setdefault(key, set()).add(record.record_id)
        for item in candidates:
            for key in item.supersedes_ids:
                self.newer.setdefault(key, set()).add(item.item_id)

    def add(self, item: EvidenceItem) -> None:
        l3_arbiter._register_packed(item, self.roots, self.coordinates, self.words)
        self.ids.add(item.item_id)

    def blocked(self, item: EvidenceItem, plan: PackingPlan) -> bool:
        key = item.item_id
        return (
            key in self.ids or key in plan.text_overrides
            or l3_arbiter._is_duplicate_of_packed(item, self.roots, self.coordinates, self.words)
            or not set(item.supersedes_ids).isdisjoint(self.ids | self.roots)
            or not self.newer.get(key, set()).issubset(self.roots)
            or (item.metadata.get("status_tag") == "superseded" and key not in self.newer)
        )


def _fold(item: EvidenceItem, observation: CompressionObservation, indices: tuple[int, ...]) -> str:
    text, segments = render_kept_spans(item.assistant_text, observation.spans, indices)
    if not verify_substring_fidelity(item.assistant_text, segments):
        raise ValueError("Sentence source mismatch")
    return f"用户：{item.user_text}\n助手：{text}" if item.user_text else f"助手：{text}"


def _sentences(
    plan: PackingPlan, observations: Mapping[str, CompressionObservation]
) -> list[tuple[float, int, int]]:
    offers = []
    for rank, item in enumerate(plan.p1_primary):
        proposal = observations.get(item.item_id)
        if proposal is None or not item.allow_assistant_compress:
            continue
        kept = set(proposal.kept_indices)
        if (
            "```" in item.assistant_text or "[...]" in item.assistant_text
            or len(proposal.scores) != len(proposal.spans)
            or not all(map(isfinite, proposal.scores))
            or not set(proposal.anchor_indices) <= kept < set(range(len(proposal.spans)))
            or _fold(item, proposal, proposal.kept_indices) != plan.text_overrides.get(item.item_id)
        ):
            continue
        offers.extend((-score, rank, i) for i, score in enumerate(proposal.scores) if i not in kept)
    return sorted(offers)


def _render(view: AuthorizedView, base: RenderReceipt, plan: PackingPlan) -> RenderReceipt:
    trace = base.trace
    return l4_renderer.commit_and_render(
        view, plan, l1_counts=trace.l1_channel_counts, l2_primary_ids=trace.l2_primary_ids,
        l2_dropped=trace.l2_dropped, elapsed_ms=trace.elapsed_ms,
    )


def _denied_ids(result: RenderReceipt) -> set[str]:
    return {key for key, reason in result.plan.dropped_reasons.items() if reason == "commit_gate_revoked"}


class _Revoked(Exception):
    """A previously delivered source failed a live check. Never return the cached base."""

    def __init__(self, denied: set[str]) -> None:
        super().__init__("Live authorization changed")
        self.denied = denied


class _Transaction:
    """Single ledger: the latest accepted L4 bill is the sole balance, including any ellipsis refunds."""

    def __init__(self, view: AuthorizedView, base: RenderReceipt, packed: _Packed) -> None:
        self.view = view
        self.base = self.current = base
        self.packed = packed
        self.cap = min(TOTAL_BUDGET, view.profile.total_budget)
        self.trials = 0
        self.compacted_tokens = base.final_tokens
        self.sentence_tokens = 0

    @property
    def room(self) -> int:
        return self.cap - self.current.final_tokens

    def trial(self, draft: PackingPlan) -> RenderReceipt | None:
        self.trials += 1
        result = _render(self.view, self.base, draft)
        if result.commit_reject_reason:
            denied = _denied_ids(result)
            if denied & self.packed.ids:
                raise _Revoked(denied)
            return None
        return result if result.commit_ok and result.final_tokens <= self.cap else None

    def compact(self, old: tuple[EvidenceItem, ...]) -> None:
        changes = compact_projection(self.base, old)
        if not changes:
            return
        plan = self.base.plan
        overrides = DisplayOverrides(plan.text_overrides, frozenset(changes))
        result = self.trial(replace(plan, text_overrides=overrides))
        if (
            result is not None and result.final_tokens < self.base.final_tokens
            and only_replacements(self.base, result, changes)
        ):
            self.current = result
            self.compacted_tokens = result.final_tokens

    def restore(
        self, offers: list[tuple[float, int, int]], observations: Mapping[str, CompressionObservation]
    ) -> int:
        """Pack-A: extend the original sentence coordinates; stop on the first failure."""
        selected = {key: proposal.kept_indices for key, proposal in observations.items()}
        count = 0
        for _, rank, index in offers:
            if not self.room:
                break
            plan = self.current.plan
            item = plan.p1_primary[rank]
            key = item.item_id
            indices = tuple(sorted((*selected[key], index)))
            overrides = plan.text_overrides
            updated = {**overrides, key: _fold(item, observations[key], indices)}
            if isinstance(overrides, DisplayOverrides):
                updated = DisplayOverrides(updated, overrides.compact_ids)
            result = self.trial(replace(plan, text_overrides=updated))
            if result is None or result.text.count("【作答契约】") != 1:
                break
            if not only_replacements(self.current, result, {key: _format_item_block(item, updated)}):
                break
            self.current = result
            selected[key] = indices
            count += 1
        self.sentence_tokens = self.current.final_tokens - self.compacted_tokens
        return count

    def append(self, offers: list[_Dialogue], pairs: list[tuple[EvidenceItem, EvidenceItem]]) -> int:
        count = 0
        for offer in offers:
            item, plan = offer.item, self.current.plan
            if self.packed.blocked(item, plan) or offer.cost > self.room + _PREFILTER_SLACK:
                continue
            dropped = dict(plan.dropped_reasons)
            dropped.pop(item.item_id, None)
            draft = replace(plan, p1_primary=(*plan.p1_primary, item), dropped_reasons=dropped)
            result = self.trial(draft)
            if (
                result is None or not only_insertion(self.current, result, item)
                or l4_renderer._detect_self_contradictions(draft.p1_primary, self.view.query) != pairs
            ):
                continue
            self.current = result
            self.packed.add(item)
            count += 1
            if count == _MAX_ADDED:
                break
        return count

    def recheck(self, result: RenderReceipt) -> RenderReceipt:
        if self.view.live_auth_checker is None:
            return result
        checked = _render(self.view, self.base, result.plan)
        if checked.commit_reject_reason or not checked.commit_ok:
            if denied := _denied_ids(checked):
                raise _Revoked(denied)
            return checked
        if (
            checked.text != result.text or checked.final_tokens != result.final_tokens
            or checked.trace.delivered_spans != result.trace.delivered_spans
        ):
            raise ValueError("Live commit drift")
        return checked

    def settle(self, restored: int, offered: int, added: int) -> RenderReceipt:
        # The gate evaluates the finished transaction. Rollback is a fresh
        # authorization of the base, never a second draw on compact_room.
        if not restored and not added:
            return self.recheck(self.base)
        result = self.recheck(self.current)
        if not result.commit_ok or result.commit_reject_reason:
            return result
        if not approve_sentences(restored, offered):
            return self.recheck(self.base)

        # Charge original room first. A shorter run of ellipses can refund
        # tokens, so derive the split from exact bills, never summed estimates.
        original_room = self.cap - self.base.final_tokens
        saved = self.base.final_tokens - self.compacted_tokens
        spent = result.final_tokens - self.compacted_tokens
        used = max(0, spent - original_room)
        sentence_share = min(used, max(0, self.sentence_tokens - original_room))
        dialogue_share = used - sentence_share
        unspent = saved - sentence_share - dialogue_share
        if unspent < 0 or self.room != unspent + max(0, original_room - spent):
            raise ValueError("Unbalanced refill ledger")
        ledger = result.plan.ledger
        final = replace(
            ledger,
            final_tokens=result.final_tokens,
            dry_run_calls=ledger.dry_run_calls + self.trials,
            saved_by_compression=max(0, ledger.saved_by_compression - max(0, self.sentence_tokens)),
        )
        return replace(result, plan=replace(result.plan, ledger=final))


def refill(
    view: AuthorizedView,
    base: RenderReceipt,
    *,
    ranked: RankedCandidates,
    eligible: frozenset[str],
    observations: Mapping[str, CompressionObservation],
) -> RenderReceipt:
    """Try one balanced transaction; no new retrieval, vector encoding, or L3 allocation."""
    if (
        not base.commit_ok or base.commit_reject_reason or not base.text
        or base.trace.request_id != view.request_id or not view.profile.include_contract
        or not base.text.endswith(l4_renderer.ANTI_FABRICATION_CONTRACT)
        or base.final_tokens > min(TOTAL_BUDGET, view.profile.total_budget)
    ):
        return base
    encoder = l4_renderer._get_cl100k_encoder()
    if encoder is None or encoder.name != "cl100k_base":
        return base
    old = delivered_items(base)
    if old is None:
        return base
    delivered = {item.span.root_id for item in old}
    candidates = tuple(item for item in ranked.items if item.span.root_id not in delivered)
    packed = _Packed(view, old, candidates)
    dialogues = _dialogues(view, old, candidates, ranked, eligible)
    pairs = l4_renderer._detect_self_contradictions(base.plan.p1_primary, view.query)
    # A frame omitted by L4 for lack of space cannot be reintroduced as a side effect of S3.
    frame_overflow = pairs and base.final_tokens == base.plan.ledger.final_tokens
    sentences = [] if frame_overflow else _sentences(base.plan, observations)
    transaction = _Transaction(view, base, packed)
    try:
        if base.final_tokens >= _COMPACT_MIN and (
            sentences or any(not packed.blocked(offer.item, base.plan) for offer in dialogues)
        ):
            transaction.compact(old)
        restored = transaction.restore(sentences, observations)
        added = transaction.append(dialogues, pairs)
        return transaction.settle(restored, len(sentences), added)
    except _Revoked as error:
        # Latch denials even if a later callback would return True again.
        roots = {item.span.root_id for item in old if item.item_id in error.denied}
        checker = view.live_auth_checker

        def allowed(root: str, path: str, version: str) -> bool:
            return root not in roots and checker is not None and checker(root, path, version)

        return _render(replace(view, live_auth_checker=allowed), base, base.plan)
