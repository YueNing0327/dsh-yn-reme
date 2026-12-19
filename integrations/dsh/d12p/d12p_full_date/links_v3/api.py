"""Evidence-first event lookup for a specific user question.

No grading metadata, public question ID or generated answer is consumed.
The time channel invokes event_index.expand directly after admitting a due event.
This channel requires a distinct, strong original-text or semantic hit.
"""
from __future__ import annotations

from collections import Counter
from math import fsum, isfinite, log

from d12p_full_date.clockwork.dates import find,instant
from d12p_full_date.clockwork.events import _HUSH, _PRIVATE
from d12p_full_date.clockwork_v2.temporal import _HUSH_MORE
from d12p_full_date.links.preliminary.terms import identifiers
from d12p_full_date.links_v2.guard import eligible
from d12p_full_date.links_v2.indexed import build as build_guard
from .event_index import expand, _distinct, _words


def _denied(ctx):
    denied=set()
    for field in ("denied","withdrawn","revoked"):
        denied.update(ctx.get(field,()))
    # Historical questions may expressly ask about a prior cancellation.
    # Privacy and access decisions stay binding at all times.
    if ctx.get("clock_mode") != "historical":
        denied.update(ctx.get("clock_blocked",()))
    return denied


def _routes(ctx, denied, current):
    semantic = ctx.get("semantic") or {}
    ranks = {name:{} for name in ("keyword","vector","summary","dense")}
    candidates = {}
    accepted = set(ctx["delivered"])
    projected = set(ctx.get("partial",()))
    for name in ranks:
        lane = semantic.get("order",())[:16] if name=="dense" else ctx.get(name,())
        for position,turn in enumerate(lane,1):
            if type(turn) is int:
                ranks[name].setdefault(turn,position)
    source = set(accepted) | projected | set(ctx.get("pool",()))
    for rank in ranks.values():
        source.update(rank)
    for number in sorted(n for n in source if type(n) is int):
        if number in denied or number>ctx["base"]:
            continue
        turn = ctx["turns"].get(number)
        if (not eligible(number,turn,ctx["domain"],current) or turn.get("user_index",0) is None
                or _PRIVATE(turn["user"]) or _HUSH(turn["user"]) or _HUSH_MORE.search(turn["user"])):
            continue
        text=turn["user"]
        if not 3<=len(text)<=900:
            continue
        stamp=instant(turn["time"])
        candidates[number] = (_words(text,find(text,stamp.date())), identifiers(text))
    return candidates,ranks


def _anchors(ctx, denied):
    now=instant(ctx["now"])
    question=ctx["question"]
    words=_words(question,find(question,now.date()))
    codes=identifiers(question)
    if not words and not codes:
        return []
    candidates,ranks=_routes(ctx,denied,now)
    if not candidates:
        return []
    semantic=ctx.get("semantic") or {}
    scores=semantic.get("scores",{})
    visible=set(ctx["delivered"])
    frequency=Counter(word for terms,_ in candidates.values() for word in terms & words)
    weights={t:1.0+log((len(candidates)+1)/(1+frequency[t])) for t in sorted(frequency)}
    total=fsum(weights.values()) or 1.0
    results=[]
    for number,(terms,serials) in candidates.items():
        if codes and serials and codes.isdisjoint(serials):
            continue
        literal=bool(codes & serials)
        match=words & terms
        distinct=_distinct(match)
        overlap=fsum(weights[t] for t in sorted(match))/total
        related=[name for name,ranking in ranks.items() if ranking.get(number,999)<=10]
        dense=float(scores.get(number,0))
        if not isfinite(dense):
            dense=0.
        dense=max(0.,min(1.,dense))
        # Delivered evidence, literal IDs, and independent lanes are distinct
        # witnesses. Semantic retrieval alone is never enough to supply a fact.
        user_evidence=number in visible
        if not literal:
            if not match:
                continue
            if distinct < 2 and not (dense>=0.64 and overlap>=0.4):
                continue
            if overlap<0.34 and dense<0.62:
                continue
            if not user_evidence and not (len(related)>=2 or
                    "summary" in related and overlap>=0.65 or
                    "dense" in related and dense>=0.68 and overlap>=0.40):
                continue
        relevance=(0.48*overlap + 0.18*dense + 0.08*min(3,len(related)) +
                   0.08*user_evidence + 0.02*distinct)
        if literal:
            relevance=max(relevance,0.93)
        results.append(dict(turn=number, required=[number], kind="original", literal=literal,
                            lexical=round(overlap,4), distinct=distinct, routes=related,
                            score=round(min(1.,relevance),4),semantic=round(dense,4)))
    results.sort(key=lambda item:(-item["score"],item["turn"]))
    if not results:
        return []
    # Judge subjects against each other before chasing details.
    guard=build_guard(ctx,[row["turn"] for row in results])
    retained=[]
    for record in results:
        if len(retained)==2:
            break
        number=record["turn"]
        vote=guard.assess([number])
        if vote["decision"] in {"conflict","abstain"}:
            continue
        if not record["literal"] and record["score"] < 0.40:
            continue
        if retained and (record["score"] < retained[0]["score"]-0.17
                         or any(candidates[number][0]==candidates[m["turn"]][0] for m in retained)):
            continue
        retained.append(record)
    return retained


def run(ctx):
    audit={"reason":"no_strong_original","anchors":[],"timelines":[],"rejected":{}}
    output={"candidates":[],"audit":audit}
    if (not ctx.get("turns") or not ctx.get("question","").strip() or not ctx.get("remaining",0)
            or ctx.get("clock_mode")=="quiet"):
        audit["reason"]="inactive"
        return output
    denied=_denied(ctx)
    calendar={p["turn"] for p in ctx.get("proposed",()) if p.get("source")=="clockwork"}
    anchors=[record for record in _anchors(ctx,denied)
             if record["turn"] not in calendar]
    if not anchors:
        return output
    audit["anchors"]=anchors
    expanded=expand(ctx,anchors,blocked=denied|calendar,max_extra=3,extra_budget=420)
    audit["rejected"]=expanded["audit"]["rejected"]
    by_root={entry["turn"]:entry for entry in anchors}
    committed=set(ctx["delivered"])|calendar
    spent=0
    # A second strong source can supply an independent angle. Never add
    # disconnected singletons just because of a high summary rank.
    for timeline in expanded["audit"]["timelines"]:
        root=timeline["root"]
        numbers=[n for n in timeline["added"] if n not in committed]
        if not numbers and (root in committed or not timeline["witnessed"]):
            continue
        if root not in committed:
            numbers.insert(0,root)
        if set(numbers)&denied:
            continue
        price=sum(ctx["cost"](n) for n in numbers)
        if spent+price>ctx["remaining"]:
            continue
        score=max((item["score"] for item in timeline["evidence"]), default=0.90)
        root_strength=by_root[root]["score"]
        priority=round(min(0.98,0.78*score+0.22*root_strength),5)
        group=f"original-event.{root}"
        for number in sorted(numbers):
            output["candidates"].append(dict(turn=number,score=priority,group=group,
                reason="original_event_root" if number==root else "original_event_detail"))
        committed.update(numbers)
        spent+=price
        audit["timelines"].append(dict(timeline,group=group,ordered=sorted(numbers)))
    audit["reason"]="proposed" if output["candidates"] else "no_supported_detail"
    return output
