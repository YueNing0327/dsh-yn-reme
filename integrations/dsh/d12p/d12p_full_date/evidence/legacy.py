"""Legacy reader scoring for D12P. Uses only the authorized new-history profile."""
from __future__ import annotations
from functools import cache
from hashlib import sha256
from types import SimpleNamespace,FunctionType
import json
from . import api,protocol
from .cache import vectors
from .protocol import ROOT,require
from d12p_vectors.weights import reader_root
RISK=reader_root()/"t06"
MODELS=("T11",)
PINS={}

def pinned_json(path,expected):
    data=path.read_bytes()
    require(sha256(data).hexdigest()==expected,"legacy model checksum")
    return json.loads(data)

@cache
def thresholds():
    return json.loads((reader_root()/"core/evidence/calibration.json").read_bytes())["models"]

@cache
def t06(history):
    base=protocol.checked(RISK/"risk.py","9d95dd918047b61a24da948eb864f02f04fd7254fedf8ebeefe852ccc2a73972")
    require(history is None,"new histories only")
    path=RISK/"run/models/full.json"
    expected=PINS[history][0] if history else "e32d2eeceedcce839cf48b31a836286a5700cd938b5f9c6f3c934be0416f5b88"
    pinned_json(path,expected)
    return base,base.load_model(path)

@cache
def engine(history):
    require(history is None,"new histories only")
    return protocol.bridge().Shadow()

def predict(ctx,models,excluded_history):
    args,kwargs,plan=protocol.prepare(ctx)
    bank=vectors()
    if not all(h in bank for h in plan["sha256"]):
        raise ValueError("missing_vector")
    predictor=engine(excluded_history)
    scored=predictor.score(*args,**kwargs,encoded=[(h,bank[h]) for h in plan["sha256"]],
                       binding=plan["binding"],encoder_sha256=protocol.ENCODER,models=models)["models"]
    allowed=set(ctx["delivered"])-set(ctx["partial"])
    return {tag:dict(risk=values["review_priority"],focus=[k for k in values["order"] if k in allowed][:3]) for tag,values in scored.items()}

def run(ctx,*,excluded_history=None,risk_model="T11",focus_model="T11"):
    history=excluded_history if excluded_history is not None else ctx.get("excluded_history")
    require(history is None or history in PINS,"unknown exclusion")
    require(risk_model in MODELS and focus_model in MODELS,"unsupported variant")
    base=api.run(ctx)
    path=risk_model
    focus_path=focus_model
    fallback=None
    try:
        result=predict(ctx,tuple(dict.fromkeys((risk_model,focus_model))),history)
        risk=result[risk_model]["risk"]
        focus=result[focus_model]["focus"]
    except (ValueError,ImportError,KeyError,IndexError,TypeError,OSError) as exc:
        fallback=str(exc) if str(exc) in ("no_memory","missing_vector","changed_delivery","header_not_authorized","no_user_header") else "unsupported_input"
        path="v1"
        focus_path="v1"
        risk,focus=base["risk"],base["focus"]
        if fallback in ("missing_vector","no_user_header") and base["audit"]["unit_count"]:
            try:
                scorer,model=t06(history)
                risk=scorer.predict(model,ctx["question"],ctx["memory"])
                path="T06"
            except (OSError,ValueError,TypeError,KeyError):
                pass
    cut=thresholds()[path]
    insufficient=bool(risk>=cut["threshold"])
    state="high" if insufficient else "uncertain" if risk>=cut["low"] else "low"
    reasons=[s for s in base["reasons"] if s!="predicted_source_gap"]
    if insufficient:
        reasons.append("predicted_source_gap")
    return dict(risk=risk,insufficient=insufficient,focus=focus,missing_terms=base["missing_terms"],reasons=reasons,
                audit=dict(path=path,focus_path=focus_path,fallback_reason=fallback,excluded_history=history,
                         risk_label="response_failure_rank" if path=="T06" else "source_risk_rank",
                         threshold=cut["threshold"],uncertain_from=cut["low"],risk_band=state,
                         unit_count=base["audit"]["unit_count"],external_calls=0))

def run_t13(ctx,*,excluded_history=None):
    return run(ctx,excluded_history=excluded_history,risk_model="T13",focus_model="T13")
