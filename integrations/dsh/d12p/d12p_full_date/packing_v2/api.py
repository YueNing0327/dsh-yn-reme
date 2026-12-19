"""Atomic, context-checked selection with two-group lookahead.

The D12P packet stays immutable. Only approved original user turn ids are
returned to the caller. No item ids, gold data or model calls are used.
"""
from __future__ import annotations

from collections import Counter
from itertools import combinations
from math import isfinite, log2

from d12p_full_date.links_v2.indexed import build
from d12p_full_date.links_v2.guard import eligible
from .sources import LANES, PROVIDERS, collect, stamp
from .utility import Query


POLICY = "joint-evidence-v2"


def _checked(ctx, number, now, denied, maximum):
    if type(number) is not int or not 0 < number <= maximum or number in denied or now is None:
        return False
    turn = ctx["turns"].get(number)
    if not turn or turn.get("user_index", 0) is None:
        return False
    return eligible(number, turn, ctx["domain"], now)


def _approved(ctx):
    denied = set(ctx.get("denied", ())) | set(ctx.get("withdrawn", ()))
    denied.update(n for n in ctx.get("clock_blocked", ()) if n not in ctx.get("delivered", ()))
    maximum = ctx.get("base", max(ctx["turns"], default=0))
    now = stamp(ctx["now"])
    requested = {n for key in (*LANES, "pool", "partial", "delivered")
                 for n in ctx.get(key, ()) if type(n) is int}
    requested.update(p["turn"] for p in ctx.get("proposed", ()) if type(p.get("turn")) is int)
    approved = {n for n in requested if _checked(ctx, n, now, denied, maximum)}
    return requested, approved, now


def _fingerprints(ctx, numbers):
    return {(ctx["turns"][n]["time"], ctx["turns"][n]["user"]) for n in numbers}


def _best(query, units, available, selected, witnesses):
    """Evaluate each feasible singleton and each feasible complementary pair.

    Once a choice is committed, its words stop earning marginal coverage.
    No source-count cap is imposed. Explicit dependencies remain indivisible.
    """
    options = []
    used = set().union(*(u.hits for u in selected))
    ordinary_count = sum(not u.protection for u in selected)
    for unit, detail, fingerprint in units:
        if unit.price > available or not unit.protection and witnesses.intersection(fingerprint):
            continue
        gain = query.fraction(unit.hits - used - query.spoken)
        value = unit.score
        if not unit.protection:
            duplicate = max((len(u.words & unit.words) / max(1, len(u.words | unit.words))
                             for u in selected), default=0)
            value += 0.09 * gain - 0.075 * ordinary_count
            value -= max(0, duplicate - 0.50) * 0.50
            if used and unit.hits <= used:
                value -= 0.15
        options.append((unit, detail, fingerprint, value))
    best, choice, combined = (0.0, 0, ()), [], 0.0

    def compare(items, bonus=0.0):
        nonlocal best, choice, combined
        worth = sum(entry[3] for entry in items) + bonus
        if worth <= 0:
            return
        price = sum(entry[0].price for entry in items)
        # Prefer a stronger complete combination to a cheap fragment even
        # when that fragment alone has a larger per-token score.
        adjusted = worth / (1 + 0.18 * price / max(1, available))
        tie = tuple(-entry[0].turns[0] for entry in items)
        key = (round(adjusted, 10), -price, tie)
        if key > best:
            best, choice, combined = key, items, bonus

    for entry in options:
        compare([entry])
    for entry, other in combinations(options, 2):
        left, right = entry[0], other[0]
        if left.price + right.price > available:
            continue
        if not left.protection and not right.protection and entry[2].intersection(other[2]):
            continue
        if left.protection and right.protection:
            compare([entry, other])
            continue
        if used and (left.hits <= used or right.hits <= used):
            continue
        bonus = query.pair(left, right)
        if bonus:
            compare([entry, other], bonus)
    return choice, combined


def run(ctx: dict) -> dict:
    remaining = max(0, min(4500 - ctx["tokens"], ctx["limit"] - ctx["tokens"], ctx["remaining"]))
    requested, valid, now = _approved(ctx)
    covered = set(ctx.get("delivered", ())) & valid
    partial = (set(ctx.get("partial", ())) & valid) - covered
    audit = dict(policy=POLICY, available=remaining, cost=0, units=[], dropped=[],
                 lane_hits={}, covered=sorted(covered), ineligible=sorted(requested - valid),
                 joint_pairs=0, no_model_calls=True)
    if ctx.get("clock_blocked"):
        audit["clock_blocked"] = sorted(set(ctx["clock_blocked"]) & requested)
    if ctx.get("writer_quarantined") or not valid or not remaining:
        audit["reason"] = ("quarantined" if ctx.get("writer_quarantined")
                           else "budget" if not remaining else "empty")
        return dict(selected=[], audit=audit)
    ranks, pool, proposals, tags, invalid, components = collect(ctx, now, valid, covered)
    if ctx.get("proposals_only", False):
        permitted = set(proposals)
        audit["proposals_only"] = True
        for members in components:
            if not members <= permitted:
                audit["dropped"].append(dict(turns=sorted(members), reason="not_proposed"))
        components = [members for members in components if members <= permitted]
        if not components:
            audit["reason"] = "no_proposals"
            return dict(selected=[], audit=audit)
    witnesses = _fingerprints(ctx, covered)
    query = Query(ctx, valid - covered, covered)
    guard = build(ctx, valid - covered)
    audit.update(focus=sorted(query.focus), missing=len(query.missing), intent=query.intent_reason)
    options = []
    for members in components:
        turns = sorted(members)
        group_names = sorted(set().union(*(tags[n] for n in turns)))
        detail = dict(turns=turns, groups=group_names)
        if invalid.intersection(group_names) or not members <= valid:
            audit["dropped"].append(dict(detail, reason="incomplete_group"))
            continue
        detail["provenance"] = [
            dict(turn=n, pool=n in pool, partial=n in partial,
                 lanes={name: ranking[n] for name, ranking in ranks.items() if n in ranking},
                 proposed=dict(sorted(proposals[n].items()))) for n in turns]
        offers = {owner: max(proposals[n].get(owner, 0.0) for n in turns)
                  for owner in PROVIDERS}
        detail["requested"] = max(offers.values())
        if not query.invited and offers["clockwork"] < 0.70 and offers["links"] < 0.84:
            audit["dropped"].append(dict(detail, reason="no_factual_request"))
            continue
        assessment = guard.assess(turns)
        detail["context"] = assessment["reason"]
        explicit_time = offers["clockwork"] >= 0.70
        # An unsolicited due event can be independent of the query. This
        # exception cannot override scope, role, time or withdrawal checks.
        if assessment["blockers"] and not (explicit_time and all(
                value == "identifier_conflict" and proposals[n].get("clockwork", 0.0) >= 0.70
                for n, value in assessment["blockers"].items())):
            audit["dropped"].append(dict(detail, reason="identity_conflict"))
            continue
        if assessment["doubtful"] and not explicit_time and not assessment["supported"]:
            audit["dropped"].append(dict(detail, reason="ambiguous_topic"))
            continue
        fp = _fingerprints(ctx, turns)
        if not detail["requested"] and fp.intersection(witnesses):
            audit["dropped"].append(dict(detail, reason="duplicate_text_and_time"))
            continue
        route_weights = sorted((1 / log2(min(ranks[name][n] for n in turns if n in ranks[name]) + 1)
                                for name in LANES if any(n in ranks[name] for n in turns)), reverse=True)
        priority = route_weights[0] if route_weights else 0.0
        direct = route_weights[1] if len(route_weights) > 1 else 0.0
        if (not detail["requested"] and not any(query.words[n] & query.question
                                                 or query.continuity(query.texts[n]) >= 0.7 for n in turns)):
            audit["dropped"].append(dict(detail, reason="no_query_contact"))
            continue
        costs = [ctx["cost"](number) for number in turns]
        if any(type(c) is not int or c < 1 for c in costs):
            raise ValueError("cost must be a positive integer")
        detail["cost"] = sum(costs)
        for source_row, price in zip(detail["provenance"], costs):
            source_row["cost"] = price
            source_row["origin"] = ("partial" if source_row["partial"] else "new_turn")
        if detail["cost"] > remaining:
            audit["dropped"].append(dict(detail, reason="budget"))
            continue
        detail["focus_effect"] = query.focus_effect(turns)
        effect = detail["focus_effect"]["delta"]
        unit = query.assess(turns, cost=detail["cost"], direct=direct, priority=priority,
                            offers=offers, matched=assessment["reason"], focus_effect=effect,
                            partial=bool(members & partial))
        detail.update(confidence=round(max(unit.strength, unit.requested), 6),
                      relevance=round(unit.literal, 6), value_shape=round(unit.shape, 6),
                      independent=unit.independent, score=round(unit.score, 6))
        if unit.score <= 0 and not unit.independent:
            audit["dropped"].append(dict(detail, reason="weak_support"))
            continue
        options.append((unit, detail, fp))
    selected, chosen_units = [], []
    lane_counts = Counter()
    while options:
        capacity = remaining - audit["cost"]
        choice, synergy = _best(query, options, capacity, chosen_units, witnesses)
        if not choice:
            break
        if synergy > 0:
            audit["joint_pairs"] += 1
        for unit, detail, fp, value in choice:
            chosen_units.append(unit)
            selected.extend(unit.turns)
            witnesses.update(fp)
            audit["cost"] += unit.price
            audit["units"].append(dict(detail, utility=round(value, 6),
                                       pair_gain=round(synergy, 6)))
            for entry in detail["provenance"]:
                lane_counts.update(entry["lanes"].keys())
                lane_counts.update(entry["proposed"].keys())
        accepted = {item[0].turns for item in choice}
        options = [item for item in options if item[0].turns not in accepted]
    for unit, detail, fp in options:
        reason = ("budget" if unit.price + audit["cost"] > remaining else
                  "duplicate_text_and_time" if fp.intersection(witnesses) else "low_marginal_value")
        audit["dropped"].append(dict(detail, reason=reason))
    if len(set(selected)) != len(selected) or audit["cost"] > remaining or not isfinite(audit["cost"]):
        raise ValueError("unsafe packing result")
    audit["lane_hits"] = dict(sorted(lane_counts.items()))
    audit["reason"] = "added" if selected else "no_value"
    return dict(selected=selected, audit=audit)
