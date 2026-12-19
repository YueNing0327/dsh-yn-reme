"""Semantic marginal packing on the host-authorized candidate set.

No calls to an encoder, model, external database or new history index. If
the host cannot supply a complete signed projection, use the second version.
"""
from __future__ import annotations

from collections import Counter
from itertools import combinations
from math import sqrt
import re
import unicodedata

from d12p_full_date.links_v2.indexed import build
from d12p_full_date.packing_v2.api import _approved, _fingerprints, run as fallback
from d12p_full_date.packing_v2.sources import LANES, PROVIDERS, collect
from d12p_full_date.packing_v2.utility import _UNRESOLVED, _values, _words
from d12p_full_date.repair_v2.intent import intention
from .geometry import Residuals
from .anchors import Anchors


POLICY = "semantic-residual-v3"
_END = re.compile(r"[。.!！;；\n]")
_STRONG = frozenset(("explicit_timeline", "quoted_topic", "identifier_match"))
_CONFLICT = frozenset(("different_quoted_topic", "competing_qualifier", "different_qualifier",
                       "name_only", "unsupported_topic_prefix"))


def _clip(value):
    return max(0.0, min(1.0, float(value)))


def _fallback(ctx, why):
    output = fallback(ctx)
    output["audit"]["semantic_fallback"] = why
    return output


def _rank(detail, ranks):
    # Average the strongest route with bounded corroboration. A standalone
    # retrieval is allowed to outscore a redundant three-way coincidence.
    strengths = []
    for lane in LANES:
        best = min((entry["lanes"][lane] for entry in detail["provenance"]
                    if lane in entry["lanes"]), default=None)
        if best is not None:
            relative = (best - 1) / max(1, len(ranks[lane]))
            strengths.append((1 - _clip(relative)) / sqrt(1 + (best - 1) / 4))
    strengths.sort(reverse=True)
    return 0.80 * (strengths[0] if strengths else 0) + 0.20 * (strengths[1] if len(strengths)>1 else 0)


def _shape(text):
    canonical = unicodedata.normalize("NFKC", text).strip().casefold()
    if not canonical:
        return "empty"
    if canonical.endswith("?") and not _END.search(canonical.rstrip("?")):
        return "question"
    if _UNRESOLVED.search(canonical) and not _values(canonical):
        return "unresolved"
    return "statement"


def _units(ctx, audit, scope, valid, covered, partial):
    ranks, pool, proposals, tags, invalid, groups = scope
    invited, why = intention(ctx["question"])
    audit["intent"] = why
    checker = build(ctx, valid - covered)
    receipts = _fingerprints(ctx, covered)
    result = []
    for group in groups:
        numbers = sorted(group)
        names = sorted(set().union(*(tags[n] for n in numbers)))
        detail = dict(turns=numbers, groups=names)
        if invalid.intersection(names) or not group <= valid:
            audit["dropped"].append(dict(detail, reason="incomplete_group"))
            continue
        if ctx.get("proposals_only") and not group <= proposals.keys():
            audit["dropped"].append(dict(detail, reason="not_proposed"))
            continue
        offers = {owner: max(proposals[n].get(owner, 0.0) for n in numbers)
                  for owner in PROVIDERS}
        requested = max(offers.values())
        special = offers["clockwork"] >= 0.70 or offers["links"] >= 0.84
        if not invited and not special:
            audit["dropped"].append(dict(detail, reason="no_factual_request"))
            continue
        assessment = checker.assess(numbers)
        detail.update(context=assessment["reason"], requested=requested)
        if assessment["blockers"] and not (special and all(
                reason == "identifier_conflict" and proposals[n].get("clockwork", 0.0) >= 0.70
                for n, reason in assessment["blockers"].items())):
            audit["dropped"].append(dict(detail, reason="identity_conflict"))
            continue
        if (not special and any(reason in _CONFLICT for reason in assessment["reasons"].values())
                and not any(reason in _STRONG for reason in assessment["reasons"].values())):
            audit["dropped"].append(dict(detail, reason="ambiguous_identity"))
            continue
        if not requested and _fingerprints(ctx, group) & receipts:
            audit["dropped"].append(dict(detail, reason="duplicate_text_and_time"))
            continue
        usable = [n for n in numbers if _shape(ctx["turns"][n]["user"]) == "statement"]
        if not usable and not special:
            audit["dropped"].append(dict(detail, reason="no_statement"))
            continue
        provenance = []
        for n in numbers:
            price = ctx["cost"](n)
            if type(price) is not int or price < 1:
                raise ValueError("invalid per-source charge")
            provenance.append(dict(turn=n, pool=n in pool, partial=n in partial, cost=price,
                                   origin="partial" if n in partial else "new_turn",
                                   lanes={lane: order[n] for lane, order in ranks.items() if n in order},
                                   proposed=dict(sorted(proposals[n].items()))))
        detail["provenance"] = provenance
        detail["cost"] = sum(item["cost"] for item in provenance)
        if detail["cost"] > audit["available"]:
            audit["dropped"].append(dict(detail, reason="budget"))
            continue
        detail.update(corroboration=round(_rank(detail, ranks), 6), special=special,
                      supported=any(value in _STRONG for value in assessment["reasons"].values()),
                      uncertain=bool(assessment["doubtful"]) and not assessment["supported"],
                      usable=usable or numbers)
        result.append(detail)
    return result


def _score(ctx, matrix, detail, number, anchors):
    data = matrix.signals(number)
    similarity = _clip((data["similarity"] - 0.32) / 0.43)
    support = _clip(sqrt(data["initial_gain"]) / 0.46)
    words = anchors.words[number]
    overlap = words & anchors.query
    is_fresh = bool(overlap - anchors.original_terms)
    value = bool(anchors.values[number] - anchors.old_values)
    shared, inherited, mismatch = anchors.signature(number)
    evidence = ctx.get("evidence", {})
    hints = evidence.get("coverage") or {}
    hint = _clip(hints.get(number, hints.get(str(number), 0.0))) if isinstance(hints, dict) else 0.0
    exact = detail["supported"]
    # A semantic match can stand alone. Word coverage and lane agreement
    # break ties and do not become prerequisites for admission.
    direct = (0.205 * similarity + 0.205 * data["direct_rank"] + 0.13 * support
              + 0.105 * data["gain_rank"] + 0.14 * data["continuity_rank"]
              + 0.085 * detail["corroboration"])
    continuity = (0.15 * data["continuity_rank"] + 0.23 * data["independent_rank"]
                  + 0.17 * _clip((data["independent_link"] - 0.10) / 0.45)
                  + 0.11 * _clip((data["continuity"] - 0.30) / 0.45)
                  + 0.22 * shared + 0.10 * inherited)
    anchored = bool(anchors.nearby)
    quality = (0.46 * direct + 0.54 * continuity if anchored else direct)
    quality += 0.065 * hint + 0.024 * is_fresh + 0.05 * value + 0.07 * exact + 0.14 * inherited
    if mismatch and not exact:
        quality -= 0.32
    if number in anchors.pending:
        quality -= 0.30
    if number in ctx["partial"]:
        quality += 0.035
    if detail["uncertain"] and not exact:
        quality -= 0.04 * (1-shared)
    duplicate = _clip((data["witness"] - 0.84) / 0.14)
    if not exact:
        quality -= duplicate * 0.30
    coverage = _clip((matrix.best_original - data["similarity"] + 0.02) / 0.17)
    if not is_fresh and not exact:
        quality -= 0.055 * coverage
    if evidence and evidence.get("insufficient") is False and not exact:
        quality -= 0.045 * (1 - hint)
    occupied = sum(g >= 0.025 for g in matrix.prior_gains)
    if occupied >= 2 and not exact and not inherited:
        # A high rank among the leftovers is not necessarily evidence of a
        # gap. Compare marginal energy with support already in the packet.
        saturation = _clip((0.74 - matrix.initial_energy) / 0.25)
        small_gain = _clip((0.13 - data["initial_gain"]) / 0.10)
        quality -= (0.12 + 0.16 * saturation) * small_gain * (1 - hint)
    return quality, dict(**{k:round(v, 6) for k, v in data.items()}, literal=bool(overlap),
                         new_term=is_fresh, new_value=value, coverage_hint=round(hint, 6),
                         inherited_key=inherited, competing_key=mismatch, anchor_terms=round(shared, 6))


def _choose(matrix, candidates, capacity, witnesses, prior, ctx, anchors):
    gains = matrix.single_gain()
    best = (0.0, 0, ())
    selected = []
    gain = 0.0
    offers = []
    for detail in candidates:
        if detail["cost"] > capacity:
            continue
        if not detail["requested"] and witnesses & _fingerprints(ctx, detail["turns"]):
            continue
        idx = matrix.position[detail["representative"]]
        retained = _clip(gains[idx] / max(1.e-8, matrix.initial_gap[idx]))
        charge = detail["cost"]
        overhead = 0.115 * charge / (charge + 260) + 0.04 * charge / max(1, capacity)
        objective = detail["confidence"] - 0.434 - overhead
        objective -= 0.16 * (1 - retained) + 0.105 * prior
        if detail["special"]:
            objective = max(objective, 0.33 + (detail["requested"] - 0.70) * 0.75 - overhead * 0.5)
        elif detail["requested"] >= 0.70 and (not detail["uncertain"] or detail["confidence"] >= 0.41):
            objective = max(objective, 0.14 + 0.45 * (detail["requested"] - 0.7) - overhead * 0.5)
        if detail["signal"]["witness"] >= 0.9999 and not detail["requested"]:
            continue
        offers.append((objective, idx, detail))

    def consider(items, bonus=0):
        nonlocal best, selected, gain
        cost = sum(item[2]["cost"] for item in items)
        utility = sum(item[0] for item in items) + bonus
        if cost > capacity or utility <= 0:
            return
        priority = utility / (1 + 0.20 * cost / max(1, capacity))
        key = (round(priority, 8), -cost, tuple(-entry[2]["turns"][0] for entry in items))
        if key > best:
            best, selected, gain = key, items, bonus

    for entry in offers:
        consider([entry])
    for first, second in combinations(offers, 2):
        va, a, left = first
        vb, b, right = second
        if left["cost"] + right["cost"] > capacity or min(va, vb) < -0.23:
            continue
        if not left["requested"] and not right["requested"]:
            if (_fingerprints(ctx, left["turns"]) & _fingerprints(ctx, right["turns"])
                    or matrix.gram[a, b] >= 0.94):
                continue
        extra = matrix.pair_gain(a, b) - max(gains[a], gains[b])
        # The pair bonus pays for information unavailable from the better
        # single group. Repeated rephrasings of that group earn little.
        shared = anchors.shared(left["representative"], right["representative"])
        conditioned = _clip((float(matrix.conditioned_gram[a,b]) - 0.20) / 0.35)
        continuity = _clip(max(left["signal"]["independent_rank"], right["signal"]["independent_rank"]))
        shared_key = left["signal"]["inherited_key"] and right["signal"]["inherited_key"]
        bridge = max(shared, 0.5 * min(left["signal"]["continuity_rank"],
                                       right["signal"]["continuity_rank"]))
        bonus = (0.04 * _clip(extra / 0.085)
                 + (0.07 * conditioned + 0.22 * bridge) * (0.4 + 0.6 * continuity)
                 + 0.10 * shared_key)
        if left["requested"] and right["requested"]:
            consider([first, second], bonus)
        elif min(va, vb) + bonus > 0 and (extra > 0.006 or bridge > 0.30):
            consider([first, second], bonus)
    return selected, gain


def run(ctx: dict) -> dict:
    view = ctx.get("semantic")
    if view is None:
        return _fallback(ctx, "no_view")
    requested, valid, now = _approved(ctx)
    covered = set(ctx.get("delivered", ())) & valid
    partial = (set(ctx.get("partial", ())) & valid) - covered
    if not valid <= view["turns"].keys():
        return _fallback(ctx, "incomplete_view")
    room = max(0, min(4500 - ctx["tokens"], ctx["limit"] - ctx["tokens"], ctx["remaining"]))
    audit = dict(policy=POLICY, available=room, cost=0, units=[], dropped=[], joint_pairs=0,
                 lane_hits={}, covered=sorted(covered), ineligible=sorted(requested - valid),
                 semantic_digest=view.get("source_digest", ""), no_model_calls=True,
                 proposals_only=bool(ctx.get("proposals_only")))
    if ctx.get("writer_quarantined") or not valid or not room:
        audit["reason"] = "unavailable"
        return dict(selected=[], audit=audit)
    parts = collect(ctx, now, valid, covered)
    entries = _units(ctx, audit, parts, valid, covered, partial)
    if not entries:
        audit["reason"] = "no_eligible_groups"
        return dict(selected=[], audit=audit)
    active = {n for unit in entries for n in unit["turns"]}
    focus = ctx.get("evidence", {}).get("focus", ())
    matrix = Residuals(view, active, covered, focus)
    audit["initial_residual"] = round(matrix.initial_energy, 6)
    anchors = Anchors(ctx, matrix, covered, focus)
    for item in entries:
        values = [(*_score(ctx, matrix, item, n, anchors), n)
                  for n in item["usable"]]
        weight, raw, source = max(values, key=lambda value: (value[0], -value[2]))
        item.update(confidence=round(weight, 6), signal=raw, representative=source)

    selected, witnesses, lane_hits = [], _fingerprints(ctx, covered), Counter()
    prior = 0
    while entries:
        decision, bonus = _choose(matrix, entries, room - audit["cost"], witnesses, prior, ctx, anchors)
        if not decision:
            break
        audit["joint_pairs"] += int(bonus > 0)
        for utility, _, unit in decision:
            selected.extend(unit["turns"])
            prior += int(not unit["requested"])
            matrix.add(unit["turns"])
            witnesses.update(_fingerprints(ctx, unit["turns"]))
            audit["cost"] += unit["cost"]
            audit["units"].append(dict(unit, utility=round(utility, 6), pair_gain=round(bonus, 6)))
            for entry in unit["provenance"]:
                lane_hits.update(entry["lanes"].keys())
                lane_hits.update(entry["proposed"].keys())
        chosen = {item[2]["turns"][0] for item in decision}
        entries = [entry for entry in entries if entry["turns"][0] not in chosen]
    for item in entries:
        why = "budget" if item["cost"] > room - audit["cost"] else "low_semantic_gain"
        audit["dropped"].append(dict(item, reason=why))
    if len(set(selected)) != len(selected) or audit["cost"] > room:
        raise ValueError("invalid semantic packing")
    audit.update(after_residual=round(matrix.energy, 6), lane_hits=dict(sorted(lane_hits.items())),
                 reason="added" if selected else "no_value")
    return dict(selected=selected, audit=audit)
