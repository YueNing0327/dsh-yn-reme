"""Two-hop controller driven by actual source gaps, independent of dataset identifiers."""
from __future__ import annotations

from hashlib import sha256
from time import monotonic

from d12p_full_date.evidence.api import run as light
from d12p_full_date.repair_v2.rank import check_time,signature
from d12p_full_date.repair_v2.intent import intention
from d12p_full_date.repair_v2.verified import path,risk,propose as lexical
from d12p_full_date.shared.render import render,coverage,restore,require

from .semantic import get,check_scope
from .retrieve import retrieve


def _snapshot(ctx, added):
    memory,edits=render(ctx,added)
    require(restore(memory,edits)==ctx["memory"],"non-reversible insertion")
    delivered,partial=coverage(memory,ctx["turns"],ctx["base"])
    require(set(delivered)==set(ctx["delivered"])|set(added),"incomplete recheck")
    count=ctx["count_tokens"](memory)
    require(count<=min(4500,ctx["limit"]) and count-ctx["tokens"]<=768,"budget exceeded")
    return dict(ctx,memory=memory,tokens=count,remaining=ctx["limit"]-count,
                delivered=delivered,partial=partial,evidence={})


def _changes(row, current, previous, after):
    proof=[]
    if row.number in current["partial"]:
        proof.append("complete_partial")
    if row.gap:
        proof.append("question_term")
    if row.identity:
        proof.append("identity")
    if row.anchor is not None and row.strength>=.32 and row.connects:
        proof.append("anchored_link")
    if row.provenance in ("explicit_timeline","verified_subject_continuation","quoted_topic"):
        proof.append("source_relation")
    return proof


def _trace():
    return dict(trigger=False,mode="gated",pool_selected=[],outside_selected=[],
                beyond_original_routes=[],query_terms=[],attempts=[],risk_pre=None,risk_post=None,
                risk_comparable=True,detector_pre=None,detector_post=None,stop_reason="unstarted",
                fact_status="unconfirmed",gap_status="unconfirmed",verified_support=[],cost=0,
                assessed=0,simulated=True,semantic=False,external_calls=0)


def _loop(ctx, assess, audit, deadline):
    selected=[]
    proposals=[]
    provisional=None
    def finish(reason):
        if provisional is not None and len(proposals)<2:
            audit.update(provisional_rollback=True,verified_support=[],gap_status="unconfirmed",
                         pool_selected=[],outside_selected=[],beyond_original_routes=[],
                         cost=0,risk_post=audit["risk_pre"],detector_post=audit["detector_pre"],
                         risk_comparable=True)
            proposals.clear()
        audit["stop_reason"]=reason
        return dict(candidates=proposals,audit=audit)
    eligible,kind=intention(ctx["question"])
    audit["intent"]=kind
    if not eligible:
        return finish("no_explicit_query")
    if not ctx["turns"]:
        return finish("empty_input")
    if ctx["remaining"]<=0:
        return finish("no_room")
    current=ctx
    state=ctx.get("evidence")
    if not state:
        audit["mode"]="always"
        state=assess(ctx)
        audit["assessed"]+=1
    first=risk(state)
    audit.update(risk_pre=first,risk_post=first,detector_pre=path(state),detector_post=path(state),
                 fallback_pre=state.get("audit",{}).get("fallback_reason"))
    if audit["mode"]=="gated" and not state["insufficient"]:
        return finish("sufficient")
    original_view=get(ctx)
    if original_view is None:
        # Never dispatch a dataset-specific adapter on blind or fresh history.
        clean={k:v for k,v in ctx.items() if not k.startswith("repair_index")}
        result=lexical(clean,assess)
        result["audit"].update(semantic=False,semantic_fallback="no_authorized_embedding_view")
        return result
    original_signature=signature(ctx)
    audit.update(trigger=True,semantic=True,semantic_rows=len(original_view.ids),
                 projection=original_view.source_digest)
    initial_lanes=set(ctx["pool"]+ctx["vector"]+ctx["keyword"]+ctx["summary"])
    for step in (1,2):
        check_time(deadline)
        if selected:
            # Rebuild only the visible evidence mask. Reuse the immutable
            # question and user embeddings already checked for this request.
            from dataclasses import replace
            view=replace(original_view,delivered=frozenset(current["delivered"])-original_view.excluded)
        else:
            view=original_view
        ranked,query=retrieve(current,view,state,deadline,latest=selected)
        query["step"]=step
        audit["query_terms"].append(query)
        if not ranked:
            return finish("no_match")
        choice=None
        for candidate in ranked:
            check_time(deadline)
            if step==2:
                # The second turn must complete the first turn's identity link,
                # or address a still missing term with verified common context.
                linked=candidate.anchor in selected and (candidate.strength>=.32 or candidate.identity)
                if provisional is not None and candidate.number!=provisional:
                    continue
                direct=bool(candidate.gap) and candidate.provenance in (
                    "explicit_timeline","verified_subject_continuation","matched_context","identifier_match")
                if not (linked or candidate.provenance=="verified_subject_continuation" or
                        len(candidate.gap)>=2 and candidate.direct>=.70 or
                        direct and (state["insufficient"] or candidate.direct>=.70)):
                    continue
            price=ctx["cost"](candidate.number)
            if type(price) is not int or price<=0:
                raise ValueError("unverified cost")
            if price>min(ctx["remaining"]-audit["cost"],768-audit["cost"]):
                continue
            choice=candidate
            break
        if choice is None:
            return finish("budget_or_no_link")
        check_time(deadline)
        n=choice.number
        after_ctx=_snapshot(ctx,selected+[n])
        after=assess(after_ctx)
        check_time(deadline)
        audit["assessed"]+=1
        prior_raw=risk(state)
        after_raw=risk(after)
        before_gate=state.get("audit",{}).get("gate")
        after_gate=after.get("audit",{}).get("gate")
        comparable=path(state)==path(after) and before_gate==after_gate
        proof=_changes(choice,current,state,after)
        if choice.gap and choice.direct>query["visible_top"]:
            proof.append("stronger_question_witness")
        if choice.partner is not None:
            proof.append("linked_pair_candidate")
            if not choice.gap and not choice.identity and not choice.anchor:
                provisional=choice.partner
        # A detector can miss an association. Keep support from concrete identity
        # evidence even if the detector is not calibrated after the update.
        structural=bool(set(proof)&{"identity","source_relation","anchored_link","complete_partial",
                                     "stronger_question_witness",
                                     "linked_pair_candidate"})
        improved=bool(proof) and (structural or not comparable or after_raw<=prior_raw)
        in_pool=n in ctx["pool"]
        audit_row=dict(turn=n,step=step,source="pool" if in_pool else "outside",
                       accepted=improved,proofs=proof,matched=list(choice.topical),
                       closed=list(choice.gap),bridge=list(choice.connects),anchor=choice.anchor,
                       similarity=choice.direct,anchor_similarity=choice.coupled,
                       anchor_strength=choice.strength,guard=choice.provenance,
                       risk_pre=prior_raw,risk_post=after_raw,detector_pre=path(state),detector_post=path(after),
                       fallback_post=after.get("audit",{}).get("fallback_reason"),
                       risk_comparable=comparable,gate_pre=before_gate,gate_post=after_gate,
                       sufficient_after=not after["insufficient"],
                       sha256=sha256(ctx["turns"][n]["user"].encode()).hexdigest())
        audit["attempts"].append(audit_row)
        if not improved:
            return finish("no_progress")
        require(original_signature==signature(ctx),"changed source snapshot")
        audit["pool_selected" if in_pool else "outside_selected"].append(n)
        if n not in initial_lanes:
            audit["beyond_original_routes"].append(n)
        audit["verified_support"].append(audit_row)
        audit.update(risk_post=after_raw,detector_post=path(after),
                     risk_comparable=bool(audit["risk_comparable"] and comparable),
                     cost=after_ctx["tokens"]-ctx["tokens"],gap_status="source_gain")
        selected.append(n)
        proposed=dict(turn=n,score=round(min(.98,.6+.4*choice.score),7),reason="semantic_"+audit_row["source"])
        if step==2:
            proposed["group"]="repair:verified-pair"
            proposals[0]["group"]=proposed["group"]
        proposals.append(proposed)
        if step==2:
            return finish("two_step_limit")
        # A newly found primary subject may still require a factual partner even
        # when the score turned green. Only run that query if an original
        # witness was weak and the first answer was not a complete identity link.
        discovery=(choice.partner is not None and choice.anchor is None or
                   choice.direct>query["visible_top"] and
                   (not structural or not choice.anchor or choice.strength<choice.direct))
        if not after["insufficient"] and not discovery:
            return finish("detector_sufficient" if comparable else "detector_changed")
        current,state=after_ctx,after
    return finish("two_step_limit")


def propose(ctx,assess):
    audit=_trace()
    try:
        check_scope(ctx)
        def checked(active):
            check_scope(ctx)
            check_scope(active)
            state=assess(active)
            check_scope(active)
            check_scope(ctx)
            return state
        result=_loop(ctx,checked,audit,monotonic()+2.5)
        check_scope(ctx)
        return result
    except (TimeoutError,ValueError,KeyError,OverflowError,TypeError,AttributeError,IndexError,PermissionError) as error:
        empty=_trace()
        empty.update(stop_reason="work_limit" if isinstance(error,TimeoutError) else "invalid_snapshot",
                     error=type(error).__name__)
        return {"candidates":[],"audit":empty}


def run(ctx):
    return propose(ctx,light)
