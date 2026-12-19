"""Small numeric source model and whole-packet gate. Compatible with authorized contexts only."""
import math
from functools import cache
from hashlib import sha256
from pathlib import Path
from d12p_vectors.weights import reader_root
import json
from . import features

ROOT=Path(__file__).resolve().parent
def sigmoid(z):
    return 1./(1.+math.exp(-max(-35.,min(35.,z))))

def evaluate_linear(values,weights):
    return weights["intercept"]+math.fsum(a*b for a,b in zip(values,weights["coefficients"],strict=True))

def evaluate_tree(values,model):
    total=model["base"]
    for tree in model["trees"]:
        node=tree
        while isinstance(node,list):
            column,bound,left,right=node
            node=left if values[column]<=bound else right
        total+=node
    return total

EXTREMA=("direct","relative_semantic","relative_lexical","residual","gain","focus_gain","new_fact","complement",
          "near","near_priority","query_bridge","affinity","unique_relation","conflict","evolution",
          "continuity","missing_quantity","missing_time","missing_change","missing_state","missing_polarity",
          "gained_quantity","gained_time","gained_change","gained_state","gained_polarity")
PROFILE=("known_mass","known_peak","known_focus","known_composite","known_independent",
         "visible_sem","visible_second","known_separation","known_fit","known_semantic_deficit",
         "known_lexical_deficit","compound_query","dispersion")
def aggregate(matrix,names,scores):
    import numpy as np
    pos={name:i for i,name in enumerate(names)}
    values=[]
    for name in PROFILE:
        values.append(float(matrix[0,pos[name]]))
    for name in EXTREMA:
        column=matrix[:,pos[name]]
        values.append(float(column.max()))
    # Contrast directly relevant alternatives to nonmatching alternatives at the same time.
    priority=np.asarray(scores,dtype=float)
    best=int(np.argmax(priority))
    ordered=np.sort(priority)
    peer=float(ordered[max(0,len(ordered)-2)])
    peak=float(ordered[-1])
    median=float(np.median(ordered))
    values.extend([peak,peer,peak-peer,median,peak-median,float(np.mean(ordered[-3:])),
                   float(np.mean(ordered)),float(np.std(ordered))])
    values.extend(float(matrix[best,pos[name]]) for name in ("residual","gain","direct","near","query_bridge",
                                                            "time_direction","complement","new_fact","overlap"))
    return values

@cache
def load(excluded_history):
    if excluded_history is not None:
        raise ValueError("only the new-history profile is available")
    variant="new"
    path=reader_root()/"core/evidence_v4/weights/new.json"
    manifest={'models': {'new': '2a078b4f2933c92c5c93773aea8202acc93b5f25aac973efce9d4a0215157346'}, 'features': '785d2f5a530ab76f6a7a58fce2924d109441537f11a774313ba46270333e49a6'}
    raw=path.read_bytes()
    if manifest["models"][variant]!=sha256(raw).hexdigest() or manifest["features"]!=sha256((ROOT/"features.py").read_bytes().replace(b'from d12p_full_date.',b'from ')).hexdigest():
        raise ValueError("source model mismatch")
    model=json.loads(raw)
    if model["excluded"]!=excluded_history or excluded_history in model["training"]:
        raise ValueError("unexpected evaluation fold")
    return model,manifest["models"][variant]

def score(items,model):
    import numpy as np
    rows=items[0]
    matrix=np.array([[row[name] for name in model["columns"]] for _,row in rows],dtype=np.float64)
    if not np.isfinite(matrix).all():
        raise ValueError("Nonfinite feature")
    source_scores=matrix@np.asarray(model["rank"]["coefficients"])+model["rank"]["intercept"]
    summary=aggregate(matrix,model["columns"],source_scores)
    logit=.55*evaluate_linear(summary,model["linear"])+.45*evaluate_tree(summary,model["boost"])
    raw=sigmoid(logit)
    order=np.argsort(-source_scores,kind="stable")
    coverage={rows[i][0]:sigmoid(float(source_scores[i])) for i in order}
    return raw,coverage
