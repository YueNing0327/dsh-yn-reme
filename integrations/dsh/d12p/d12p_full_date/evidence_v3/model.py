"""Small source-independent gap model. Inputs are numbers calculated from the current packet only."""
from bisect import bisect_left
from functools import cache
from hashlib import sha256
from pathlib import Path
from d12p_vectors.weights import reader_root
import json,math

HERE=Path(__file__).resolve().parent

@cache
def load():
    raw=(reader_root() / "core" / "evidence_v3" / "model.json").read_bytes()
    if sha256(raw).hexdigest()!='6b623bad82cee6b6973296360dc8be982b4c1a3c99bc2018a0f5ee910687679f':
        raise ValueError("Changed score model")
    result=json.loads(raw)
    if result["features_sha"]!=sha256((HERE/"semantics.py").read_bytes().replace(b'from d12p_full_date.',b'from ')).hexdigest():
        raise ValueError("Feature implementation drift")
    return result

def raw_score(item,weights):
    coefficients=weights["coefficients"]
    features=weights["columns"]
    if len(item)!=len(coefficients):
        raise ValueError("Unexpected feature dimension")
    z=weights["intercept"]+math.fsum(a*item[key] for key,a in zip(features,coefficients,strict=True))
    return 1./(1.+math.exp(-min(20.,max(-20.,z))))

def score(rows,parameters):
    raw={key:raw_score(item,parameters["weights"]) for key,item in rows}
    highest=max(raw.values())
    reference=parameters["reference"]
    risk=sum(bisect_left(batch,highest)/len(batch) for batch in reference)/len(reference)
    return raw,risk
