"""Candidate-size matched evidence reference; ranker and observed source IDs are unchanged."""
from __future__ import annotations
from bisect import bisect_left
from statistics import median
import math
from functools import cache
from pathlib import Path
from hashlib import sha256
from d12p_vectors.weights import reader_root
import json

HERE=Path(__file__).resolve().parent
METHODS=("raw","relative","hybrid")
SIZES=(1,2,4,8,16,24,32,48,64,80)

def logit(p):
    return math.log(max(1e-8,p)/max(1e-8,1-p))

def summaries(raw):
    scores=sorted(logit(p) for p in raw.values())
    n=len(scores)
    if not n:
        raise ValueError("empty reserve")
    top=scores[-1]
    if n<2:
        return {name:top for name in METHODS}
    second=scores[-2]
    middle=median(scores)
    p80=scores[int(.8*(n-1))]
    lower=scores[int(.2*(n-1))]
    concentration=max(.75,p80-lower)
    relative=(top-middle+.5*(top-p80)+.5*(top-second))/(1.+math.sqrt(concentration))
    hybrid=.55*top+.25*(top-middle)+.2*(top-second)
    return dict(raw=top,relative=relative,hybrid=hybrid)

def reference_score(summary,size,study,method):
    left=next((n for n in reversed(SIZES) if size>=n),SIZES[0])
    right=next((n for n in SIZES if size<=n),SIZES[-1])
    def percentile(width):
        values=study[method][str(width)]
        return bisect_left(values,summary[method])/len(values)
    if left==right:
        return percentile(left)
    fraction=math.log(size/left)/math.log(right/left)
    return (1.-fraction)*percentile(left)+fraction*percentile(right)

@cache
def load():
    raw=(reader_root() / "core" / "evidence_v3" / "adaptive.json").read_bytes()
    if sha256(raw).hexdigest()!='2e1706b7a6475eb9836f4732d16fec5436e607a2014d56252c96e7ee411d73e4':
        raise ValueError("calibration mismatch")
    package=json.loads(raw)
    if package["base_model"]!='02b53ace06f6a36530931603d5123d530342d7371a44b665d967ad50f85174aa':
        raise ValueError("base evidence model changed")
    return package["tables"]

def evaluate(raw,method="hybrid"):
    return reference_score(summaries(raw),len(raw),load(),method)
