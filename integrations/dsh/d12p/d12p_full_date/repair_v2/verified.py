"""One explicit query, one candidate, one actual recheck."""
from __future__ import annotations

from hashlib import sha256
from math import isfinite
from time import monotonic

from d12p_full_date.evidence.api import run as light
from d12p_full_date.links_v2.indexed import build as make_guard
from d12p_full_date.shared.render import coverage, render, restore, require
from .intent import intention
from .rank import check_time, rank, signature


def path(result):
    return result.get("audit",{}).get("path","v1")


def risk(result):
    value=result["risk"]
    require(type(value) in (float,int) and isfinite(value) and 0<=value<=1
            and type(result["insufficient"]) is bool,"invalid detector")
    return value


def reconstruct(ctx,number):
    memory,edits=render(ctx,[number])
    require(restore(memory,edits)==ctx["memory"],"unrecoverable base")
    tokens=ctx["count_tokens"](memory)
    require(tokens<=min(4500,ctx["limit"]) and tokens-ctx["tokens"]<=768, "budget")
    complete,partial=coverage(memory,ctx["turns"],ctx["base"])
    require(set(complete)==set(ctx["delivered"])|{number} and number not in partial,
            "partial delivery")
    return dict(ctx,memory=memory,delivered=complete,partial=partial,evidence={},tokens=tokens,
                remaining=ctx["limit"]-tokens)


def dispatch(ctx,assess,deadline):
    audit=dict(trigger=False,mode="gated" if ctx.get("evidence") else "always",
               pool_selected=[],outside_selected=[],query_terms=[],attempts=[],risk_pre=None,
               risk_post=None,detector_pre=None,detector_post=None,risk_comparable=True,
               stop_reason="unstarted",fact_status="unconfirmed",gap_status="unconfirmed",
               verified_support=[],cost=0,assessed=0,simulated=True,
               projection_ms=ctx.get("repair_projection_ms",0))
    def finish(reason,candidates=()):
        audit["stop_reason"]=reason
        return {"candidates":list(candidates),"audit":audit}
    request,intent=intention(ctx["question"])
    audit["intent"]=intent
    if not request:
        return finish("no_explicit_query")
    if not ctx["turns"]:
        return finish("empty_input")
    if ctx["remaining"]<=0:
        return finish("no_room")
    digest=signature(ctx)
    require(all(i in ctx["turns"] for i in ctx["delivered"]),"bad delivered reference")
    diagnostic=ctx.get("evidence")
    if not diagnostic:
        diagnostic=assess(ctx)
        audit["assessed"]+=1
    before=risk(diagnostic)
    audit.update(risk_pre=before,risk_post=before,detector_pre=path(diagnostic),
                 detector_post=path(diagnostic),fallback_pre=diagnostic.get("audit",{}).get("fallback_reason"))
    if audit["mode"]=="gated" and not diagnostic["insufficient"]:
        return finish("sufficient")
    audit["trigger"]=True
    if ctx.get("repair_index") is not None:
        holder=ctx["repair_index"]
        built=getattr(holder,"status",None)=="pending"
        index=ctx["repair_index"](ctx)
        audit["projection_ms"]=getattr(holder,"projection_ms",0.) if built else 0.
        audit["projection_status"]=getattr(holder,"status","external")
        audit["projection_cached"]=not built
        require(index is None or index.signature==digest,"unbound index")
    else:
        index=None
    # The clock module provides only current open-agenda suppressions.
    # A direct request about the historical arrangement can still use its past.
    excluded=set(ctx.get("clock_blocked",()))
    if ctx.get("historical_schedule_query") is True:
        excluded.clear()
    audit["blocked_by_clock"]=len(excluded)
    check_time(deadline)
    choices,trial=rank(ctx,diagnostic,make_guard,excluded,index,deadline)
    audit["query_terms"].append(trial)
    if not choices:
        return finish("no_match")
    attempt=None
    for candidate in choices:
        check_time(deadline)
        cost=ctx["cost"](candidate.number)
        require(type(cost) is int and cost>0,"invalid source cost")
        if cost<=min(768,ctx["remaining"]):
            attempt=candidate
            break
    if not attempt:
        return finish("budget")
    number=attempt.number
    inside=number in ctx["pool"]
    delivered=reconstruct(ctx,number)
    check_time(deadline)
    post=assess(delivered)
    check_time(deadline)
    after=risk(post)
    audit["assessed"]+=1
    gate_before=diagnostic.get("audit",{}).get("gate")
    gate_after=post.get("audit",{}).get("gate")
    comparable=path(diagnostic)==path(post) and gate_before==gate_after
    weak={"weak_quantity_support","weak_time_support","weak_change_support"}
    corrected=sorted((set(diagnostic.get("reasons",())) - set(post.get("reasons",()))) & weak)
    partial=number in ctx["partial"]
    proof=[]
    if partial:
        proof.append("complete_original_fragment")
    if attempt.gap:
        proof.append("new_query_term")
    if attempt.same_code:
        proof.append("same_identifier")
    if corrected and comparable:
        proof.append("covered_missing_attribute")
    if attempt.reason=="explicit_timeline":
        proof.append("bound_history_chain")
    accepted=bool(proof) and (not comparable or after<=before)
    event=dict(turn=number,source="pool" if inside else "outside",accepted=accepted,
               risk_pre=before,risk_post=after,detector_pre=path(diagnostic),detector_post=path(post),
               gate_pre=gate_before,gate_post=gate_after,
               fallback_post=post.get("audit",{}).get("fallback_reason"),risk_comparable=comparable,
               sufficient_after=not post["insufficient"],proofs=proof,matched=list(attempt.matched),
               closed=list(attempt.gap),bridge=list(attempt.clues),guard=attempt.reason,
               sha256=sha256(ctx["turns"][number]["user"].encode()).hexdigest())
    audit["attempts"].append(event)
    if not accepted:
        return finish("no_progress")
    require(signature(ctx)==digest,"stale source")
    audit["pool_selected" if inside else "outside_selected"].append(number)
    audit.update(cost=delivered["tokens"]-ctx["tokens"],risk_post=after,detector_post=path(post),
                 risk_comparable=comparable,verified_support=[event],
                 gap_status="source_completed" if partial else "feature_gain")
    score=.72+.24*min(1.,max(0.,attempt.score))
    reason="detector_changed" if not comparable else "detector_sufficient" if not post["insufficient"] else "one_gap_limit"
    return finish(reason,[dict(turn=number,score=round(score,6),reason="requery_"+event["source"])])


def propose(ctx,assess):
    try:
        deadline=monotonic()+2.5
        result=dispatch(ctx,assess,deadline)
        if ctx.get("repair_policy")=="outside_if_needed":
            from .outside import extra
            return extra(ctx,assess,result,deadline)
        return result
    except (TimeoutError,KeyError,TypeError,ValueError,AttributeError,IndexError,OverflowError) as exc:
        return {"candidates":[],"audit":dict(trigger=False,pool_selected=[],outside_selected=[],
                query_terms=[],attempts=[],risk_pre=None,risk_post=None,fact_status="unconfirmed",
                stop_reason="work_limit" if isinstance(exc,TimeoutError) else "invalid_snapshot",
                error=str(exc)[:100])}


def run(ctx):
    return propose(ctx,light)
