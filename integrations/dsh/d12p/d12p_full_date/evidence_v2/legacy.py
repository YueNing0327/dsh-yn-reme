"""D12P evidence triage. Use the retained ranker for emphasis and a matched candidate contrast for repair."""
from __future__ import annotations
from functools import cache
from hashlib import sha256
from d12p_vectors.weights import reader_root
import json
from pathlib import Path
from bisect import bisect_left
from math import exp
from . import contrast,projection

ROOT=Path(__file__).resolve().parent
MODEL_SHA="1388089ff9e55fa5942cf3260ae513f57b1b33fad55d75f71963a5bcaafb61ae"

@cache
def model():
    raw=(reader_root() / "core" / "evidence_v2" / "contrast_model.json").read_bytes()
    if sha256(raw).hexdigest()!=MODEL_SHA:
        raise ValueError("incorrect contrast model")
    package=json.loads(raw)
    if sha256((ROOT/"contrast.py").read_bytes().replace(b'from d12p_full_date.',b'from ')).hexdigest()!=package["features_sha256"]:
        raise ValueError("incorrect contrast features")
    return package

def calculate(values):
    """Same traversal as the original T06 trainer; thresholds are calibrator ranks, not probabilities."""
    package=model()
    ranker=package["model"]
    row=[values[name] for name in ranker["features"]]
    score=ranker["base"]
    for tree in ranker["trees"]:
        branch=tree
        while isinstance(branch,list):
            column,cut,left,right=branch
            branch=left if row[column]<=cut else right
        score+=branch
    raw=1./(1.+exp(-score))
    tables=package["distributions"]
    rank=sum(bisect_left(table,raw)/len(table) for table in tables)/len(tables)
    return raw,rank

def run(ctx,*,excluded_history=None,risk_model="T11",focus_model="T11"):
    state=projection.run(ctx,excluded_history=excluded_history,risk_model=risk_model,focus_model=focus_model)
    visible,reserve=contrast.context(ctx)
    features,flags=contrast.features(ctx["question"],visible,reserve)
    raw,rank=calculate(features)
    pack=model()
    audit=state["audit"]
    audit.update(legacy_priority=state["risk"],legacy_insufficient=state["insufficient"],legacy_cutoff=audit["threshold"],
                 candidate_comparison=flags,contrast_model=MODEL_SHA,contrast_score=raw)
    # Fallback is explicit: without a usable reserve no comparison is possible. When
    # query support is weak and a second search is needed, retain the historical decision.
    if not visible:
        rank=1.
        mode="no_complete_user"
    elif not reserve or not flags["supported_query_mass"]:
        audit["gate"]="historical"
        audit["rank_unavailable"]=True
        return state
    else:
        mode="candidate_contrast"
    flag=bool(rank>=pack["gate"])
    audit.update(gate=mode,risk_label="sufficient_reference_percentile",
                 threshold=pack["gate"],uncertain_from=pack["uncertain"],
                 risk_band="high" if flag else "uncertain" if rank>=pack["uncertain"] else "low")
    reasons=[r for r in state["reasons"] if r!="predicted_source_gap"]
    if flag:
        reasons.append("predicted_source_gap")
    state.update(risk=rank,insufficient=flag,reasons=reasons)
    return state

def run_t13(ctx,*,excluded_history=None):
    return run(ctx,excluded_history=excluded_history,risk_model="T13",focus_model="T13")

def rank_only(ctx,*,excluded_history=None):
    return projection.run(ctx,excluded_history=excluded_history)
