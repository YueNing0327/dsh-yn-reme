"""Resolve authorization-scoped ranks and atomic source dependencies without scoring."""
from collections import defaultdict
from datetime import datetime
from math import isfinite


LANES = ("vector", "keyword", "summary")
PROVIDERS = ("links", "clockwork", "repair")


def stamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def collect(ctx, now, valid, covered):
    ranks = {lane: {} for lane in LANES}
    for lane in LANES:
        for index, n in enumerate(ctx.get(lane, ()), 1):
            if type(n) is int and n in valid:
                ranks[lane].setdefault(n, index)
    pool = {n for n in ctx.get("pool", ()) if type(n) is int and n in valid}
    candidates = set(pool).union(*ranks.values()) - covered
    tags, groups = defaultdict(set), defaultdict(set)
    proposals, invalid = defaultdict(dict), set()
    for offer in ctx.get("proposed", ()):
        n, group = offer.get("turn"), str(offer.get("group") or "")
        score, owner = offer.get("score"), offer.get("source")
        if (type(n) is not int or n not in valid or owner not in PROVIDERS
                or type(score) not in (float, int) or not isfinite(score) or not 0 <= score <= 1):
            if group:
                invalid.add(group)
            continue
        if n in covered:
            continue
        candidates.add(n)
        proposals[n][owner] = max(float(score), proposals[n].get(owner, 0))
        if group:
            groups[group].add(n)
    approved = {node["id"]: node for node in ctx.get("nodes", ())}
    for rank, chain in enumerate(ctx.get("summary_groups", ()), 1):
        group = "summary-rank/" + str(rank)
        for identity in chain:
            row = approved.get(identity)
            if not row:
                invalid.add(group)
                continue
            when = stamp(row.get("known_at"))
            if when is None or when > now or row.get("domain") != ctx["domain"]:
                invalid.add(group)
            for n in row.get("source_ids", ()):
                if type(n) is not int or n not in valid:
                    invalid.add(group)
                elif n not in covered:
                    groups[group].add(n)
                    if n not in ranks["summary"]:
                        invalid.add(group)
                    else:
                        ranks["summary"][n] = min(rank, ranks["summary"][n])
    for group, members in groups.items():
        for number in members:
            tags[number].add(group)
    # Walk the bipartite source-group graph. A non-proposed required member
    # remains in the component, making the entire group ineligible.
    visited, pieces = set(), []
    for seed in sorted(candidates):
        if seed in visited:
            continue
        piece, pending = set(), {seed}
        while pending:
            n = pending.pop()
            if n in piece:
                continue
            piece.add(n)
            for group in tags[n]:
                pending.update(groups[group] - piece)
        if piece - candidates:
            invalid.update(group for n in piece for group in tags[n])
        visited.update(piece)
        pieces.append(piece)
    return ranks, pool, proposals, tags, invalid, pieces
