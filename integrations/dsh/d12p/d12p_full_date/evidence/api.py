"""In-process D12P sidecar. Caller must enforce authorization and delivered-text provenance."""
from __future__ import annotations

from datetime import datetime
from functools import cache
import hashlib
from d12p_vectors.weights import reader_root
import json
import math
from pathlib import Path

from .features import linear, logistic, make_features

ROOT = Path(__file__).resolve().parent

@cache
def _load():
    blob = (reader_root() / "core" / "evidence" / "model.json").read_bytes()
    actual = hashlib.sha256(blob).hexdigest()
    expected = '46c97db457f9d0c6a75ee351b9b503279a748e3e169787acb9abc82ac0bc9511'
    if actual != expected:
        raise ValueError("evidence model hash mismatch")
    model = json.loads(blob)
    if (model["version"] != 1 or not 0 <= model["threshold"] <= 1 or
        model["feature_hash"] != hashlib.sha256((ROOT/"features.py").read_bytes().replace(b'from d12p_full_date.',b'from ')).hexdigest()):
        raise ValueError("incompatible evidence model")
    for item in ("risk","focus","calibration"):
        if not all(math.isfinite(v) for v in [model[item]["intercept"],*model[item]["coefficients"]]):
            raise ValueError("nonfinite evidence model")
    return model,actual

def _date(text):
    if not isinstance(text,str):
        return None
    try:
        value = datetime.fromisoformat(text)
        return value if value.tzinfo is not None else None
    except (ValueError,TypeError):
        return None

def _read(ctx):
    blocked = set(ctx.get("partial",()))
    now = _date(ctx.get("now"))
    turns = ctx["turns"]
    ids, texts = [],[]
    for key in dict.fromkeys(ctx["delivered"]):
        record = turns.get(key)
        if type(key) is not int or key in blocked or not record or record.get("id") != key:
            continue
        if record.get("domain",ctx.get("domain")) != ctx.get("domain"):
            continue
        if record.get("withdrawn") or record.get("revoked") or record.get("denied") or record.get("allowed") is False:
            continue
        stamp = _date(record.get("time"))
        text = record.get("user")
        if now is None or stamp is None or stamp > now or not isinstance(text,str) or not text.strip():
            continue
        ids.append(key)
        texts.append(text)
    return ids,texts

def _infer(question,ids,texts):
    if len(ids) != len(texts):
        raise ValueError("document/ID mismatch")
    model,actual = _load()
    vector,rows,overlap,details = make_features(question,texts)
    raw = linear(model["risk"],vector)
    risk = logistic(linear(model["calibration"],[raw]))
    scores = [linear(model["focus"],doc) for doc in rows]
    ordering = sorted(range(len(ids)),key=scores.__getitem__,reverse=True)
    reasons = []
    if not ids:
        reasons.append("no_complete_user_evidence")
        risk = 1.
    if details["coverage"] < .5:
        reasons.append("low_query_coverage")
    if details["number_missing"]:
        reasons.append("weak_quantity_support")
    if details["time_missing"]:
        reasons.append("weak_time_support")
    if details["change_missing"]:
        reasons.append("weak_change_support")
    flag = risk >= model["threshold"]
    if flag:
        reasons.append("predicted_source_gap")
    output = {
        "risk": risk,
        "insufficient": flag,
        "focus": [ids[index] for index in ordering[:3]],
        "missing_terms": details["hint"],
        "reasons": reasons,
        "audit":{"model_sha256":actual,"unit_count":len(ids),"threshold":model["threshold"],
                 "query_coverage":details["coverage"],"best_overlap":details["best_overlap"],
                 "risk_label":"missing_marked_source","external_calls":0}
    }
    return output,overlap

def run(ctx: dict) -> dict:
    """Assess full authorized user utterances only. Extra context fields are never features."""
    ids,texts = _read(ctx)
    return _infer(ctx["question"],ids,texts)[0]
