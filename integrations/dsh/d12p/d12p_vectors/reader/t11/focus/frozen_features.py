"""Read-only row ranking for a trusted, already authorized V2 packet.
The host computes frozen Qwen embeddings for the exact strings returned by inputs().
No memory lookup, network, insertion, model service or generative output here.
"""
import hashlib
import importlib.util
import json
import math
import re
from pathlib import Path
import numpy as np

HERE=Path(__file__).resolve().parent
LITERAL="eec8699368876525d0e790ea1782d1a4d283a72d7a22414f77f1c655f3fa8676"
ENCODER="2b0cf8f17b4c723c27303015383c27ec4bf2d8314bb677d05e920dd70bb0f16b"
VERSION="t05-frozen-semantic-1"
WIDTH=1024
EXTRA=("cosine","cosine_rr","cosine_gap","cosine_z","residual_cosine","residual_rr",
       "block_gap","partner_similarity","paired_gain","cosine_minus_bm25_rr")


def require(test,message):
    if not test:raise ValueError(message)


def sha(value):
    return hashlib.sha256(value.encode()if isinstance(value,str)else value).hexdigest()


def _literal():
    path=HERE/"literal.py"
    require(sha(path.read_bytes())==LITERAL,"original feature code mismatch")
    spec=importlib.util.spec_from_file_location("v2_literal_features",path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


original=_literal()
COLUMNS=tuple(original.FEATURES)+EXTRA
BM=COLUMNS.index("bm25_rr")


def _project(question,body):
    require(type(question)is str and question.strip() and type(body)is str,"missing packet")
    records,locations,hints=original.parse(body)
    if not records:return [],[],[],[]
    lines=body.split("\n")
    texts=[question]
    for rec,(path,_)in zip(records,locations,strict=True):
        start=rec.line
        if path.endswith(".jsonl"):
            end=start+1
            while end<len(lines) and not lines[end].startswith(("========== ","【最近对话】","【作答核对】","【作答契约】")):
                if original._JSON_ROLE.fullmatch(lines[end]):break
                end+=1
            if end<len(lines)and not original._JSON_ROLE.fullmatch(lines[end]):
                require(lines[end-1]=="","ambiguous transcript gap")
                end-=1
            value="\n".join(lines[start:end])
        else:
            value=lines[start]
        require(rec.content in value,"projection mismatch")
        texts.append(value)
    return records,locations,hints,texts


def inputs(question,body):
    """Return the exact encoder strings and their physical, zero-based user lines."""
    records,_,_,texts=_project(question,body)
    return dict(texts=texts,lines=[r.line for r in records],sha256=[sha(t) for t in texts])


def _rank_reciprocal(values):
    sorted_values=np.sort(-values)
    return 1.0/(1+np.searchsorted(sorted_values,-values,side="left"))


def features(base,blocks,vectors):
    """Append within-packet features; row zero of vectors is always the question."""
    n=len(base)
    require(n>0 and len(blocks)==n and all(len(v)==len(original.FEATURES)for v in base),
            "incorrect original feature dimensions")
    raw=np.asarray(vectors)
    require(raw.shape==(n+1,WIDTH) and raw.dtype.kind=="f" and np.isfinite(raw).all(),"embedding width or value")
    v=raw.astype(np.float64,copy=True)
    norm=np.linalg.norm(v,axis=1)
    require(np.isfinite(norm).all() and np.all(norm>1.e-10),"zero embedding")
    v/=norm[:,None]
    q=v[0];u=v[1:]
    cos=np.einsum("ij,j->i",u,q)
    rr=_rank_reciprocal(cos)
    top=cos.max()
    centered=(cos-cos.mean())/(cos.std()+.02)
    # Remove the direction shared by this packet before matching again.
    centre=u.mean(axis=0)
    centre_square=centre@centre
    residual=np.zeros(n,dtype=np.float64)
    if centre_square>1.e-20:
        proj=v-(np.einsum("ij,j->i",v,centre)/centre_square)[:,None]*centre
        lengths=np.linalg.norm(proj,axis=1)
        denom=lengths[1:]*lengths[0]
        np.divide(np.einsum("ij,j->i",proj[1:],proj[0]),denom,out=residual,where=denom>1.e-10)
    residual_rr=_rank_reciprocal(residual)
    local={}
    for b,value in zip(blocks,cos,strict=True):local[b]=max(local.get(b,-math.inf),value)
    partner=np.zeros(n,dtype=np.float64);gain=np.zeros_like(partner)
    if n>1:
        order=np.argsort(-cos,kind="stable")
        other=np.full(n,order[0],dtype=int);other[order[0]]=order[1]
        peer=u[other]
        partner=np.einsum("ij,ij->i",u,peer)
        pair_norm=np.linalg.norm(u+peer,axis=1)
        viable=pair_norm>1.e-10
        gain[viable]=(cos[viable]+cos[other[viable]])/pair_norm[viable]-cos[other[viable]]
    combined=[]
    for i,old in enumerate(base):
        nums=[cos[i],rr[i],top-cos[i],centered[i],residual[i],residual_rr[i],
              local[blocks[i]]-cos[i],partner[i],gain[i],rr[i]-old[BM]]
        row=list(old)+[round(float(x),7)for x in nums]
        require(len(row)==len(COLUMNS) and all(math.isfinite(z)for z in row),"non-finite features")
        combined.append(row)
    return combined


def validate(model,held=None):
    require(model["version"]==VERSION and model["features"]==list(COLUMNS),"wrong model schema")
    require(model["encoder_weight_sha256"]==ENCODER and model["dim"]==WIDTH,"encoder mismatch")
    require(model["usage"]==("development_only"if held is None else "oof"),"wrong role")
    require(model["excluded"]==([]if held is None else [held]),"wrong fold")
    require(model["rate"]==.1 and len(model["trees"])==72,"wrong model size")
    for nodes in model["trees"]:
        require(type(nodes)is list and 0<len(nodes)<=31,"invalid tree")
        seen=set()
        for i,node in enumerate(nodes):
            require(type(node)is list and len(node)in(1,4) and
                    all(type(k)in(int,float)and math.isfinite(k)for k in node),"invalid node")
            if len(node)==4:
                require(type(node[0])is int and 0<=node[0]<len(COLUMNS),"invalid field")
                for child in node[2:]:
                    require(type(child)is int and i<child<len(nodes) and child not in seen,"invalid branch")
                    seen.add(child)
        require(seen==set(range(1,len(nodes))),"unreachable branch")
    return model


def load_model(file=None,expected_sha256=None):
    """Read the exported full development model. Fold models are for the separate audit."""
    path=Path(file) if file is not None else HERE/"full.json"
    if expected_sha256 is None:
        manifest=json.loads((HERE/"manifest.json").read_bytes())
        expected_sha256=manifest["files"]["full.json"]
        for fname in ("literal.py","semantic_rank.py"):
            require(sha((HERE/fname).read_bytes())==manifest["files"][fname],"package mismatch")
    raw=path.read_bytes()
    require(sha(raw)==expected_sha256,"weight mismatch")
    return validate(json.loads(raw))


def _scores(model,x):
    result=[]
    for row in x:
        require(len(row)==len(COLUMNS)and all(math.isfinite(z)for z in row),"feature width or value")
        score=0.
        for tree in model["trees"]:
            ptr=0
            for _ in range(5):
                node=tree[ptr]
                if len(node)==1:
                    score+=model["rate"]*node[0]
                    break
                col,cut,lo,hi=node
                ptr=lo if row[col]<=cut else hi
            else:raise ValueError("tree too deep")
        require(math.isfinite(score),"invalid score")
        result.append(score)
    return result


def rank(question,body,encoded,source_by_line,model,*,encoder_sha256):
    """encoded = [(sha256_of_exact_text, float_vector), ...] in inputs() order.
    source_by_line is a host-authorized one-to-one map. Every response is advisory.
    """
    validate(model)
    require(encoder_sha256==ENCODER,"use the fitting encoder and its original projection")
    records,_,card,texts=_project(question,body)
    lines=[r.line for r in records]
    require(type(source_by_line)is dict and all(type(i)is int for i in source_by_line)
            and set(source_by_line)==set(lines),"unauthorized or missing line")
    ids=[source_by_line[l]for l in lines]
    require(all((type(v)is str and v.strip())or(type(v)is int and v>=0)for v in ids)and
            len(set(ids))==len(ids),"ambiguous source")
    require(len(encoded)==len(texts),"encoder alignment")
    if not records:return dict(ids=[],lines=[],scores=[],order=[])
    vectors=[]
    for pair,text in zip(encoded,texts,strict=True):
        require(len(pair)==2 and pair[0]==sha(text),"embedding order mismatch")
        vectors.append(pair[1])
    base=original.matrix(question,records,card)[0]
    x=features(base,[r.block for r in records],vectors)
    scores=_scores(model,x)
    order=sorted(range(len(scores)),key=scores.__getitem__,reverse=True)
    return dict(ids=ids,lines=lines,scores=scores,order=[ids[i]for i in order])
