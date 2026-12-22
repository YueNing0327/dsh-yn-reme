"""Fourth D12P evidence gate. Old emphasis remains, risk is derived from cross-fitted coverage."""
from __future__ import annotations
from . import estimator,features
from d12p_full_date.evidence import legacy as scoring
from d12p_full_date.evidence_v2 import projection
from d12p_full_date.evidence_v3 import legacy as previous

def fallback(ctx,history,risk_model,focus_model,policy,reason):
    if policy not in ("contrast_only","semantic_only"):
        policy="joint_calibrated"
    output=previous.run(dict(ctx,evidence_policy=policy),excluded_history=history,
                        risk_model=risk_model,focus_model=focus_model)
    output["audit"].update(cross_history_status=reason)
    return output

def run(ctx,*,excluded_history=None,risk_model="T11",focus_model="T11"):
    history=excluded_history if excluded_history is not None else ctx.get("excluded_history")
    policy=ctx.get("evidence_policy") or "joint_calibrated"
    if ctx.get("authorized") is False or ctx.get("revoked"):
        raise PermissionError("Only approved live history may be assessed")
    if policy in ("contrast_only","semantic_only","previous"):
        return fallback(ctx,history,risk_model,focus_model,policy,"comparison")
    if policy not in ("joint_calibrated","cross_history","previous_ranked"):
        raise ValueError("Unregistered evidence gate")
    # The host separately validates query, time, domain, text and vector binding.
    memo={}
    prepared=features.extract(ctx,memo=memo)
    if not prepared:
        return fallback(ctx,history,risk_model,focus_model,policy,"no_comparable_reserve")
    if policy=="cross_history":
        ensure=ctx.get("ensure_evidence_vectors")
        if callable(ensure):
            ensure(ctx)
        result=projection.run(ctx,excluded_history=history,risk_model=risk_model,focus_model=focus_model)
    else:
        result=previous.run(dict(ctx,evidence_policy="joint_calibrated"),excluded_history=history,
                            risk_model=risk_model,focus_model=focus_model)
    model,signature=estimator.load(history)
    score,coverage=estimator.score(prepared,model)
    cutoff=model["threshold"]
    audit=result["audit"]
    prior_score=result["risk"]
    prior_trigger=result["insufficient"]
    candidate=next(iter(coverage))
    focused=dict(prepared[0])[candidate]
    raw=score
    added_score=None
    progress=None
    proposal=False
    if policy=="previous_ranked":
        result["coverage"]=coverage
        audit.update(source_gate_sha256=signature,cross_history_status="rank_only",candidate_gate=raw,
                     candidate_comparison=prepared[1],best_unseen=list(coverage)[:4])
        return result
    if policy=="joint_calibrated":
        if not prior_trigger:
            # Recompute the same question's support after provisionally revealing
            # only one approved full source. This does not edit the reader packet.
            other=features.extract(ctx,visible=[*ctx["delivered"],candidate],memo=memo)
            if other is not None:
                added_score=estimator.score(other,model)[0]
                progress=raw-added_score
            delta=bool(progress is not None and progress>0)
            direct_better=focused["relative_semantic"]>0 and (focused["gain"]>0 or focused["residual"]>0)
            proposal=bool((delta and (raw>=cutoff or direct_better))
                          or (other is None and direct_better and coverage[candidate]>=.5))
        triggered=bool(prior_trigger or proposal)
        original_cutoff=audit["threshold"]
        old_strength=prior_score/max(original_cutoff,1.e-6)
        new_strength=1.+max(0.,progress or 0.) if proposal else min(.999,raw/cutoff)
        score=min(1.,.85*max(old_strength,new_strength))
        cutoff=.85
        score=max(cutoff,score) if triggered else min(score,cutoff-1.e-12)
    else:
        triggered=score>=cutoff
    if audit["path"]=="T06":
        audit["fallback_weight"]=scoring.PINS[history][0] if history else "fd58a0ed2186e4878643eb51d413369836bfce9f7a2043ed82f183fbdfb80240"
    audit.update(excluded_history=history,source_gate_sha256=signature,
                 gate="cross_history" if policy=="cross_history" else "joint_cross_history",
                 previous_risk=prior_score,previous_trigger=prior_trigger,candidate_gate=raw,
                 hypothetical_turn=candidate,hypothetical_risk=added_score,marginal_progress=progress,additional_trigger=proposal,
                 cross_history_status="active",legacy_priority=result["risk"],legacy_insufficient=result["insufficient"],
                 threshold=cutoff,uncertain_from=max(.0,cutoff-.1),
                 risk_band="high" if triggered else "uncertain" if score>=cutoff-.1 else "low",
                 risk_label="missing_user_source_rank",semantic_path="authorized",
                 candidate_comparison=prepared[1],best_unseen=list(coverage)[:4],
                 semantic_signature=ctx["semantic"].get("source_digest"),evidence_model="marginal_coverage_v4")
    reasons=[text for text in result["reasons"] if text!="predicted_source_gap"]
    if triggered:
        reasons.append("predicted_source_gap")
    result.update(coverage=coverage,risk=score,insufficient=bool(triggered),reasons=reasons)
    return result

def run_t13(ctx,*,excluded_history=None):
    return run(ctx,excluded_history=excluded_history,risk_model="T13",focus_model="T13")
