"""Advisory T13. The T11 score and its bounded residual are always evaluated together."""
from pathlib import Path
import hashlib,importlib.util,json,math
import numpy as np

HERE=Path(__file__).resolve().parent
VERSION="v2-t11-residual-1"
T11_FULL="272e2ad418ea8d0aea4fc26b9b5d64ed54439cead1064b9975b9e27c49b8b33f"
PARAMS=dict(trees=24,depth=3,bins=32,rate=.05,l2=1.,min_rows=20,min_hessian=.2,min_gain=1e-12,leaf_limit=1.)
PENALTY=.05


def require(value,why):
    if not value:raise ValueError(why)


def sha(raw):
    return hashlib.sha256(raw if type(raw)is bytes else raw.encode()).hexdigest()


def canonical(x):
    return (json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()


def _module(name,digest):
    path=HERE/name
    require(sha(path.read_bytes())==digest,"feature component mismatch")
    spec=importlib.util.spec_from_file_location("_retain_"+path.stem,path)
    mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
    return mod


base_api=_module("span_rank.py","c6853fb226e94c1c22055c2c1ecc6ab99584c2f2ed1332db96ab6cabd6cf7648")
static_api=_module("static_rank.py","69507590648e40114b68c7c2590a06ca8072ed8d89b0bcc1484c7ecadbc5cbda")
frozen=base_api.frozen
COLUMNS=frozen.COLUMNS
ENCODER=frozen.ENCODER
WIDTH=frozen.WIDTH
inputs=base_api.inputs
static_inputs=static_api.inputs


def validate(model,held=None,*,base_sha256=None):
    require(type(model)is dict and model["version"]==VERSION and model["features"]==list(COLUMNS),"protocol")
    require(model["encoder_weight_sha256"]==ENCODER and model["dim"]==WIDTH,"encoder")
    require(model["usage"]==("development_only"if held is None else"oof")and
            model["excluded"]==([]if held is None else[held]),"wrong evaluation role")
    require(model["parameters"]==PARAMS and model["penalty"]==PENALTY,"wrong residual parameters")
    original=model["base"]
    if held is None:
        require(base_sha256 in (None,T11_FULL),"unexpected development base")
        base_sha256=T11_FULL
    require(model["base_sha256"]==base_sha256==sha(canonical(original)),"unverified T11 model")
    reference_held=next(iter(original["excluded"]),None)
    if held is None or base_sha256==T11_FULL:require(reference_held is None,"unexpected fold")
    else:require(reference_held==held,"different teacher fold")
    base_api.validate(original,reference_held)
    trees=model["residual"]
    require(type(trees)is list and len(trees)==24,"unexpected tree count")
    for tree in trees:
        require(type(tree)is list and 0<len(tree)<=15,"invalid tree")
        levels={0:0}
        for index,node in enumerate(tree):
            require(index in levels and type(node)is list and len(node)in (1,4)and
                    all(type(z)in(int,float)and math.isfinite(z)for z in node),"invalid tree node")
            if len(node)==1:
                require(abs(node[0])<=1.,"bound exceeded")
            else:
                col,cut,left,right=node
                require(type(col)is int and 0<=col<len(COLUMNS)and levels[index]<3,"invalid tree depth or column")
                for child in (left,right):
                    require(type(child)is int and index<child<len(tree)and child not in levels,"topology")
                    levels[child]=levels[index]+1
    return model


def load_model(file=None,expected_sha256=None):
    path=Path(file)if file is not None else HERE/"full.json"
    if expected_sha256 is None:
        m=json.loads((HERE/"manifest.json").read_bytes())
        require(m["version"]==VERSION and m["base_sha256"]==T11_FULL,"bundle mismatch")
        for n in ("literal.py","frozen_features.py","spans.py","span_rank.py","static_rank.py","project.py","retain_rank.py"):
            require(sha((HERE/n).read_bytes())==m["files"][n],"code checksum")
        expected_sha256=m["files"]["full.json"]
    raw=path.read_bytes()
    require(sha(raw)==expected_sha256,"weight checksum")
    return validate(json.loads(raw))


def _scores(model,x):
    baseline=frozen._scores(model["base"],x)
    adjust=frozen._scores(dict(trees=model["residual"],rate=model["parameters"]["rate"]),x)
    require(all(abs(v)<=1.2000000001 for v in adjust),"residual out of bounds")
    return [a+b for a,b in zip(baseline,adjust,strict=True)]


def score_matrix(model,x):
    """Only for hosts that already verified the exact original 78-column feature projection."""
    validate(model)
    return _scores(model,x)


def _vectors(plan,encoded,binding):
    require(plan["binding"]==binding and len(encoded)==len(plan["texts"]),"wrong binding")
    vectors=[]
    for item,sig in zip(encoded,plan["sha256"],strict=True):
        require(type(item)in(list,tuple)and len(item)==2 and item[0]==sig,"encoding order")
        v=np.asarray(item[1])
        require(v.dtype.kind=="f"and v.shape==(WIDTH,)and np.isfinite(v).all(),"embedding")
        vectors.append(v)
    return vectors


def _result(plan,scores):
    order=[plan["ids"][i]for i in sorted(range(len(scores)),key=lambda i:-scores[i])]
    return dict(ids=plan["ids"],lines=plan["lines"],order=order,top3=order[:3],scores=scores,binding=plan["binding"])


def rank(question,body,source_by_line,proof,encoded,model,*,approved_digest,cutoff,binding,encoder_sha256):
    require(encoder_sha256==ENCODER,"encoder mismatch")
    validate(model)
    plan,records,card,expanded=base_api._prepare(question,body,source_by_line,proof,approved_digest,cutoff)
    v=_vectors(plan,encoded,binding)
    x=frozen.original.matrix(question,records,card)[0]
    return _result(plan,_scores(model,base_api.combine(question,records,card,expanded,x,v)))


def rank_static(question,body,units,encoded,model,*,approval,binding,encoder_sha256):
    require(encoder_sha256==ENCODER,"encoder mismatch")
    validate(model)
    plan,records,card=static_api._prepare(question,body,units,approval=approval)
    v=_vectors(plan,encoded,binding)
    return _result(plan,_scores(model,static_api.matrix(question,records,card,v)))
