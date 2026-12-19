"""Whole-history semantic proposals with auditable rank-order baselines."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from json import dumps
from math import isfinite

import numpy as np

from d12p_full_date.evidence.api import run as light
from d12p_full_date.repair_v2.rank import signature
from d12p_full_date.repair_v2.intent import intention
from d12p_full_date.repair_v3.verified import propose as lexical_fallback
from d12p_full_date.shared.render import require
from .budget import Budget


def _snapshot(ctx):
    grant=ctx.get("_original_grant")
    if grant is not None:
        grant.check()
    allowed=(ctx.get("authorized",True) is True and ctx.get("allowed",True) is True and
             ctx.get("scope",ctx["domain"])==ctx["domain"] and
             all(ctx.get(flag,False) is False for flag in ("private","deleted","ban")))
    if not allowed:
        raise PermissionError("authorization inactive")
    for flag in ("revoked","denied","withdrawn"):
        removed=ctx.get(flag,())
        if removed is False:
            continue
        if type(removed) not in (list,set,tuple,frozenset) or any(
                type(n) is not int or n<=0 or n in ctx["turns"] for n in removed):
            raise PermissionError("withdrawal not reflected in view")
    require(all(item.get("authorized",True) is True and item.get("user_index",0) is not None
                for item in ctx["turns"].values() if item["user"].strip()),"unverified row role")
    view=ctx.get("semantic")
    if view is not None:
        view.verify(ctx)
    return signature(ctx)


def _audit(policy):
    return dict(policy=policy,mode="control" if policy!="incremental" else "gated",
                trigger=False,semantic=False,pool_selected=[],outside_selected=[],
                beyond_original_routes=[],query_terms=[],attempts=[],assessed=0,
                risk_pre=None,risk_post=None,detector_pre=None,detector_post=None,
                risk_comparable=True,fact_status="unconfirmed",gap_status="unconfirmed",
                verified_support=[],cost=0,simulated=True,external_calls=0,
                ranking=[],trace=[],selection_order=[],stop_reason="unstarted")


def _risk(state):
    score=state.get("risk")
    require(type(score) in (float,int) and isfinite(score) and 0<=score<=1
            and type(state["insufficient"]) is bool,"invalid evidence reading")
    return score,state.get("audit",{}).get("path","v1"),state.get("audit",{}).get("gate")


class Marginal:
    """Keep the raw order. Discount directions already covered by the packet."""
    def __init__(self,ctx,view,ranking,state):
        self.view=view
        self.values=view["turns"]
        self.scores=view["scores"]
        self.start=set(ctx["delivered"]) & self.values.keys()
        self.focus=set(state.get("focus",())) & self.start
        if not self.focus and self.start:
            self.focus={max(self.start,key=lambda n:(self.scores[n],n))}
        self.peak=max([0.]+[self.scores[n] for n in self.start])
        blocked=set(ctx.get("clock_blocked",()))
        room=[n for n in ranking if n not in self.start and n not in blocked]
        median=float(np.median(list(self.scores.values()))) if self.scores else 0.
        self.floor=max(0.,(median+self.scores[room[0]])*.5) if room else 1.
        self.hard=set()
        # Protect specific conflicting entities, not generic low lexical recall.
        # The full raw cosine list remains available to the two control arms.
        if room:
            from d12p_full_date.links_v2.indexed import build
            sample=room[:48]
            verdict=build(ctx,sample).assess(sample)
            self.hard.update(verdict["blockers"])
            self.hard.update(n for n,reason in verdict["reasons"].items()
                             if reason in ("named_modifier_conflict","topic_prefix_conflict","different_quoted_topic"))

    def assess(self,n,chosen):
        score=self.scores[n]
        if score<self.floor:
            return "below_band",{}
        if n in self.hard:
            return "identity_conflict",{}
        existing=self.start.union(chosen)
        similarity={m:float(np.dot(self.values[n],self.values[m])) for m in existing}
        projected=max([0.]+[max(0.,self.scores[m])*max(0.,similarity[m]) for m in existing])
        residual=score-projected
        anchor=max([0.]+[similarity[m] for m in self.focus.union(chosen)])
        gain=score-self.peak
        audit=dict(gain=gain,focus_affinity=anchor,marginal=residual,represented=projected)
        if max([0.]+list(similarity.values()))>.985:
            return "near_duplicate",audit
        if residual<=.10*score:
            return "little_new_direction",audit
        if gain>0:
            return "stronger_query_match",audit
        if anchor>=score and anchor>0:
            return "focus_support",audit
        return "weak_increment",audit


def _run(ctx,assess,policy,audit):
    control=policy!="incremental"
    def finish(reason):
        audit["stop_reason"]=reason
        return dict(candidates=[],audit=audit)
    initial=_snapshot(ctx)
    view=ctx.get("semantic")
    if view is None:
        if control:
            return finish("no_semantic_view")
        # This arm is also used to measure the missing-embedding fallback.
        result=lexical_fallback(ctx,assess)
        result["audit"].update(policy=policy,semantic_fallback="no_authorized_embedding_view")
        return result
    audit.update(semantic=True,semantic_rows=len(view["turns"]),source_digest=view["source_digest"],
                 vectors_digest=view["vectors_digest"])
    state=ctx.get("evidence") or {}
    if not control:
        if not intention(ctx["question"])[0]:
            return finish("no_explicit_query")
        if state and not state.get("insufficient"):
            return finish("sufficient")
        if not state:
            audit["mode"]="always"
            state=assess(ctx)
            audit["assessed"]+=1
            require(initial==_snapshot(ctx),"changed before retrieval")
        risk,path,gate=_risk(state)
        audit.update(risk_pre=risk,risk_post=risk,detector_pre=path,detector_post=path,gate_pre=gate)
    scores=view["scores"]
    ranking=sorted(scores,key=lambda n:(-scores[n],-n))
    audit.update(trigger=True,ranking=ranking if control else ranking[:3],
                 ranking_sha256=sha256(dumps(ranking,separators=(",",":")).encode("ascii")).hexdigest())
    budget=Budget(ctx,policy)
    audit.update(max_turns=budget.max_turns,max_added_tokens=budget.max_tokens,
                 available_tokens=ctx["remaining"])
    blocked=set(ctx.get("clock_blocked",())) if not control else set()
    complete=set(ctx["delivered"])
    native=set(ctx["pool"])
    all_initial=native.union(ctx["vector"],ctx["keyword"],ctx["summary"])
    if not control and ctx.get("repair_variant")=="focus":
        from .focus import Related
        rules=Related(ctx,view,ranking,state)
        ranking=rules.order
        audit.update(variant="focus",adjusted_top=ranking[:3])
    else:
        rules=None if control else Marginal(ctx,view,ranking,state)
    if rules is not None:
        audit.update(visible_best=rules.peak,retention_floor=rules.floor,anchor_ids=sorted(rules.focus))
    candidates=[]
    stop="ranking_exhausted"
    for k,n in enumerate(ranking,1):
        if budget.stop():
            stop=budget.stop()
            break
        entry=dict(rank=k,turn=n,similarity=float(scores[n]),action="skip",selection_order=None)
        audit["trace"].append(entry)
        if n in complete:
            entry["reason"]="already_delivered"
            continue
        if n in blocked:
            entry["reason"]="clock_blocked"
            continue
        reason="cosine_rank"
        if rules is not None:
            reason,metrics=rules.assess(n,budget.selected)
            entry.update(metrics)
            if reason=="below_band":
                entry["reason"]=reason
                stop=reason
                break
            if reason not in ("stronger_query_match","focus_support"):
                entry["reason"]=reason
                continue
        ok,why,delta=budget.attempt(n)
        entry.update(reason=why,actual_delta=delta)
        if not ok:
            continue
        order=len(budget.selected)
        entry.update(action="take",selection_order=order,reason=reason)
        audit["pool_selected" if n in native else "outside_selected"].append(n)
        if n not in all_initial:
            audit["beyond_original_routes"].append(n)
        candidates.append(dict(turn=n,score=max(0.,min(1.,(float(scores[n])+1.)*.5)),reason=reason))
    audit.update(cost=budget.delta,selection_order=list(budget.selected),
                 unspent=budget.max_tokens-budget.delta,
                 cutoff=len(audit["trace"]),unscanned_count=len(ranking)-len(audit["trace"]),
                 tail_reason=stop,skip_counts=dict(Counter(row["reason"] for row in audit["trace"]
                                                           if row["action"]=="skip")))
    audit["stop_reason"]=stop
    if not control and candidates:
        final_ctx=budget.final()
        require(initial==_snapshot(ctx),"changed before reassessment")
        after=assess(final_ctx)
        require(initial==_snapshot(final_ctx),"changed during reassessment")
        new_risk,new_path,new_gate=_risk(after)
        audit.update(assessed=audit["assessed"]+1,risk_post=new_risk,detector_post=new_path,
                     gate_post=new_gate,risk_comparable=(path,gate)==(new_path,new_gate),
                     gap_status="semantic_gain",sufficient_after=not after["insufficient"])
    require(initial==_snapshot(ctx),"changed before commit")
    return dict(candidates=candidates,audit=audit)


def propose(ctx,assess):
    """Support host-injected v3 and v4 estimators without a second model pass in controls."""
    policy=ctx.get("repair_policy","incremental")
    if policy not in ("incremental","cosine","matched"):
        raise ValueError("unrecognized semantic retrieval policy")
    audit=_audit(policy)
    try:
        return _run(ctx,assess,policy,audit)
    except (PermissionError,ValueError,KeyError,IndexError,AttributeError,TypeError,OverflowError) as exc:
        empty=_audit(policy)
        empty.update(stop_reason="invalid_snapshot",error=type(exc).__name__)
        return {"candidates":[],"audit":empty}


def run(ctx):
    return propose(ctx,light)
