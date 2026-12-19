"""Third D12P evidence gate. The host owns permitted scope and optional embedding callbacks."""
from __future__ import annotations
from . import semantics,model,adaptive
from d12p_full_date.evidence import legacy as old_models
from d12p_full_date.evidence_v2 import legacy as second

def run(ctx,*,excluded_history=None,risk_model="T11",focus_model="T11"):
    policy=ctx.get("evidence_policy") or "semantic_only"
    if policy not in ("semantic_only","contrast_only","joint_calibrated"):
        raise ValueError("unknown evidence policy")
    history=excluded_history if excluded_history is not None else ctx.get("excluded_history")
    if ctx.get("authorized") is False or ctx.get("revoked"):
        raise PermissionError("The evidence scope is not active")
    ensure=ctx.get("ensure_evidence_vectors")
    if callable(ensure):
        ensure(ctx)
    result=second.run(ctx,excluded_history=history,risk_model=risk_model,focus_model=focus_model)
    audit=result["audit"]
    audit["excluded_history"]=history
    if audit["path"]=="T06":
        audit["fallback_weight"]=old_models.PINS[history][0] if history else "e32d2eeceedcce839cf48b31a836286a5700cd938b5f9c6f3c934be0416f5b88"
    result["coverage"]={}
    audit.update(previous_gate=audit["gate"],previous_trigger=result["insufficient"],previous_risk=result["risk"],
                 evidence_policy=policy)
    prepared=semantics.qualified(ctx)
    if prepared is None:
        audit["semantic_path"]="unavailable"
        return result
    visible,reserve=prepared
    if not visible or not reserve:
        audit["semantic_path"]="no_delivered_user" if not visible else "no_reserve"
        return result
    semantic=ctx["semantic"]
    rows=semantics.row_features(ctx["question"],visible,reserve,semantic["query"],semantic["turns"])
    package=model.load()
    probabilities,rank=model.score(rows,package)
    best=sorted(probabilities,key=probabilities.get,reverse=True)[:4]
    evidence=next(values for number,values in rows if number==best[0])
    names=("margin","residual","bridge","coverage_increase","anchor_affinity","novelty","synergy")
    audit.update(semantic_path="authorized",evidence_model="semantic_marginal_v1",reserve=len(reserve),best_unseen=best,
                 best_signals={name:float(evidence[name]) for name in names},semantic_signature=semantic.get("source_digest"),
                 semantic_rank=rank)
    result["coverage"]=probabilities
    if policy=="contrast_only":
        return result
    if policy=="joint_calibrated":
        # Both reference sets must identify a strong candidate. The old risk
        # gate stays sufficient on its own, and the focus order is unchanged.
        by_size=adaptive.evaluate(probabilities,"raw")
        hybrid=adaptive.evaluate(probabilities,"hybrid")
        credible=min(rank,by_size)
        if len(probabilities)>=8:
            credible=min(credible,hybrid*.95/.85)
        extra=credible>=.95
        audit.update(size_rank=by_size,hybrid_rank=hybrid,additional_trigger=bool(extra and not result["insufficient"]))
        old_cut=audit["threshold"]
        if not old_cut or old_cut<=0:
            return result
        old_scaled=package["threshold"]*result["risk"]/old_cut
        semantic_scaled=package["threshold"]*credible/.95
        rank=min(1.,max(old_scaled,semantic_scaled))
        flag=bool(result["insufficient"] or extra)
        rank=max(rank,package["threshold"]) if flag else min(rank,package["threshold"]-1.e-12)
    else:
        flag=bool(rank>=package["threshold"])
    level="high" if flag else "uncertain" if rank>=package["uncertain"] else "low"
    audit.update(gate="joint_calibrated" if policy=="joint_calibrated" else "semantic_coverage",
                 risk_band=level,threshold=package["threshold"],uncertain_from=package["uncertain"],
                 risk_label="combined_gate_strength" if policy=="joint_calibrated" else "sufficient_packet_reference_rank")
    reasons=[r for r in result["reasons"] if r!="predicted_source_gap"]
    if flag:
        reasons.append("predicted_source_gap")
    result.update(risk=rank,insufficient=flag,reasons=reasons,coverage=probabilities)
    return result

def run_t13(ctx,*,excluded_history=None):
    return run(ctx,excluded_history=excluded_history,risk_model="T13",focus_model="T13")
