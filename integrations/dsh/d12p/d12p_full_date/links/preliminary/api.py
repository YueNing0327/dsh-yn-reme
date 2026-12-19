"""D12P+ proposal lane. No requests, file access, writes or model calls."""
from __future__ import annotations

from collections import Counter
from typing import NamedTuple

from .graph import components, describe
from .terms import candidates, plausible_pair


class Proposal(NamedTuple):
    score: float
    kind: str
    records: tuple
    refs: frozenset


def _direction(existing, needed, partial):
    if not existing:
        return "partial" if partial.intersection(needed) else "unanchored"
    if min(needed) > max(existing):
        return "forward"
    if max(needed) < min(existing):
        return "backward"
    return "mixed"


def _strong(record):
    if record.identity:
        return True
    if record.score >= 0.56 and len(record.support) >= 2:
        return True
    return (record.rare and record.score >= 0.73
            and bool(record.support & record.title))


def _proposals(hits, delivered, partial, audit):
    proposals = []
    # A complete delivered user source validates the seed. A partial is a
    # repair target only. Unanchored topics need independent strong evidence.
    anchors = [x for x in hits if x.component.refs & delivered
               and (x.score >= 0.36 or x.identity)]
    for record in hits:
        refs = record.component.refs
        if refs <= delivered:
            continue
        anchored = bool(refs & delivered)
        if len(record.component.nodes) > 1:
            if (_strong(record) or (anchored and record.score >= 0.28
                                    and (record.rare or len(record.support) >= 2))):
                priority = 0.84 + 0.09 * record.score + 0.05 * anchored
                proposals.append(Proposal(priority, "explicit", (record,), refs))
            else:
                audit["weak_query"] += 1
            continue
        if not _strong(record):
            audit["weak_query"] += 1
            continue
        # Missing explicit pointer. Use only corroborated bridges, never
        # transitive inference or an inferred op (a candidate is not a fact).
        match = next((seed for seed in anchors if plausible_pair(seed, record)), None)
        if match is not None:
            score = 0.77 + 0.06 * min(record.score, match.score)
            proposals.append(Proposal(score, "inferred", (match, record),
                                      match.component.refs | refs))
            continue
        # Require agreement when a source was missed entirely. Do not use
        # unlinked text as a weaker substitute for a competing delivered fact.
        if anchors and not refs.intersection(partial) and not record.identity:
            audit["unconfirmed_pair"] += 1
            continue
        if (record.identity or (
                record.score >= 0.68 and bool(record.title & record.support)
                and (record.rare or len(record.support) >= 3)
                and (record.component.rank in (1, 2) or record.score >= 0.86))):
            proposals.append(Proposal(0.74 + 0.05 * record.score,
                                      "independent", (record,), refs))
        else:
            audit["weak_independent"] += 1
    return sorted(proposals, key=lambda p: (-p.score, tuple(sorted(p.refs))))


def run(ctx: dict) -> dict:
    """Return at most two atomic source bundles, never a rewritten answer.

    contract: authorized packet. ctx belongs to caller. Group
    members are ordered for deterministic auditing; the final packer retains
    all original bytes and performs a second, exact budget check.
    """
    audit = {"chains": [], "rejected": {}, "version": 1}
    output = {"candidates": [], "audit": audit}
    if not ctx.get("nodes"):
        audit["reason"] = "no_visible_nodes"
        return output
    if not ctx.get("question", "").strip():
        audit["reason"] = "empty_query"
        return output
    visible, count = components(ctx)
    rejected = Counter(quarantined=count)
    delivered = set(ctx["delivered"])
    partial = set(ctx["partial"]) - delivered
    hits = candidates(ctx, visible, rejected)
    proposals = _proposals(hits, delivered, partial, rejected)
    audit.update(components=len(visible), matched=len(hits), considered=len(proposals))
    taken, remaining = set(), ctx["remaining"]
    for proposal in proposals:
        anchors = proposal.refs & delivered
        additions = proposal.refs - delivered
        if additions.intersection(taken):
            rejected["overlap"] += 1
            continue
        ordered = sorted(additions)
        cost = sum(ctx["cost"](n) for n in ordered)
        if cost > remaining:
            rejected["over_budget"] += 1
            continue
        rows = [node for feature in proposal.records for node in describe(feature.component)]
        rows.sort(key=lambda row: (row["publish_seq"], row["id"]))
        group = "links." + ".".join(map(str, ordered))
        direction = _direction(anchors, additions, partial)
        score = round(proposal.score, 6)
        audit["chains"].append({
            "kind": proposal.kind, "inferred": proposal.kind == "inferred",
            "direction": direction, "group": group, "score": score,
            "anchors": sorted(anchors), "added": ordered, "cost": cost, "nodes": rows,
            "ranks": [record.component.rank for record in proposal.records],
            "partial": sorted(additions & partial),
        })
        for number in ordered:
            output["candidates"].append({
                "turn": number, "score": score, "group": group,
                "reason": "links." + proposal.kind + "." + direction,
            })
        taken.update(additions)
        remaining -= cost
        if len(audit["chains"]) >= 2:
            break
    audit["rejected"] = dict(rejected)
    audit["reason"] = "proposed" if taken else "no_supported_gap"
    return output
