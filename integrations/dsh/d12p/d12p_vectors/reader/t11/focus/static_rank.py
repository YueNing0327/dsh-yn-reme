"""Static, untimed, single-history benchmark only. Not a live-memory authorization layer.

Approval must come from an independent, trusted host that verified the complete snapshot,
each line's identity and visibility, the synthetic session prefix flag and current scope.
"""
from pathlib import Path
import hashlib
import importlib.util
import json
import re
import numpy as np

HERE=Path(__file__).resolve().parent
VERSION="offline-static-jsonl-1"
PATH="session/dialog/history.jsonl"


def require(cond,message):
    if not cond:
        raise ValueError(message)


def sha(value):
    return hashlib.sha256(value if type(value)is bytes else value.encode()).hexdigest()


def _module(name,digest):
    path=HERE/name
    require(sha(path.read_bytes())==digest,"module mismatch")
    spec=importlib.util.spec_from_file_location("_static_"+path.stem,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


adapter=_module("span_rank.py","c6853fb226e94c1c22055c2c1ecc6ab99584c2f2ed1332db96ab6cabd6cf7648")
project=_module("project.py","7872fa78f3600d93a62e8b817d1636ba619d16b46607287834d4da3207d8e200").project
ranker=adapter.frozen
ENCODER=adapter.ENCODER
COLUMNS=adapter.COLUMNS
load_model=adapter.load_model
SCOPE={"authorized","revoked","domain","revision","untimed_static","session_tags",
       "question_sha256","body_sha256","units_sha256"}


def digest(value):
    return sha(json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(",",":"),sort_keys=True))


def _prepare(question,body,units,*,approval):
    require(type(approval)is dict and set(approval)==SCOPE and
            approval["authorized"] is True and approval["revoked"] is False and
            approval["untimed_static"] is True and type(approval["session_tags"])is bool and
            all(type(approval[k])is str and approval[k].strip() for k in SCOPE-
                {"authorized","revoked","untimed_static","session_tags"}),"missing verified scope")
    require(type(question)is str and question.strip() and type(body)is str and body.strip() and
            type(units)is list and units,"expected a complete static packet")
    for u in units:
        require(type(u)is dict and set(u)=={"id","line","text"} and type(u["id"])is int
                and 0<u["id"]<2**53 and type(u["line"])is int and u["line"]>=0 and
                type(u["text"])is str and u["text"].startswith("[user] ") and "\n"not in u["text"],
                "static units require unambiguous user rows")
    require(approval["question_sha256"]==sha(question) and approval["body_sha256"]==sha(body)
            and approval["units_sha256"]==digest(units),"approval binding")
    records,loc,card,raw=ranker._project(question,body)
    ids=[u["id"]for u in units]
    lines=[u["line"]for u in units]
    require(loc==[(PATH,u)for u in ids] and len(set(ids))==len(ids) and
            all(r.clock is None for r in records) and [r.line for r in records]==lines and
            raw==[question]+[u["text"]for u in units],"source mismatch")
    prefix=body.partition("\n\n【作答契约】")[0].partition("\n\n【作答核对】")[0]
    require(body.startswith(prefix+"\n\n【作答") and "【作答"not in prefix,"card boundary")
    visible=set(lines)
    for n,line in enumerate(prefix.split("\n")):
        if n in visible or line in ("","【相关记忆】","【最近对话】"):continue
        match=ranker.original._HEADER.fullmatch(line)
        require(match is not None and match[1]==PATH,"unexpected row in static snapshot")
    texts=raw
    if approval["session_tags"]:
        texts=[question]+[project(t)for t in raw[1:]]
        require(all(v!=u and v.removeprefix("[user] ").strip() for v,u in
                    zip(texts[1:],raw[1:],strict=True)),"unverified session tag layout")
    signatures=[sha(t)for t in texts]
    ticket=digest([VERSION,ENCODER,approval,signatures])
    return dict(texts=texts,ids=ids,lines=lines,sha256=signatures,binding=ticket),records,card


def inputs(question,body,units,*,approval):
    return _prepare(question,body,units,approval=approval)[0]


def matrix(question,records,card,vectors):
    """Original T10 content matrix. These JSONL rows have no continuation fragments."""
    base=ranker.original.matrix(question,records,card)[0]
    return adapter.combine(question,records,card,records,base,vectors)


def rank(question,body,units,encoded,model,*,approval,binding,encoder_sha256):
    require(encoder_sha256==ENCODER,"encoder mismatch")
    adapter.validate(model)
    plan,records,card=_prepare(question,body,units,approval=approval)
    require(plan["binding"]==binding and type(encoded)in(list,tuple)
            and len(encoded)==len(plan["texts"]),"stale binding")
    vectors=[]
    for pair,sig in zip(encoded,plan["sha256"],strict=True):
        require(type(pair)in(list,tuple) and len(pair)==2 and pair[0]==sig,"encoding order")
        v=np.asarray(pair[1])
        require(v.dtype.kind=="f"and v.shape==(adapter.WIDTH,)and np.isfinite(v).all(),"invalid encoding")
        vectors.append(v)
    scores=ranker._scores(model,matrix(question,records,card,vectors))
    order=[plan["ids"][i]for i in sorted(range(len(scores)),key=lambda i:-scores[i])]
    return dict(ids=plan["ids"],lines=plan["lines"],order=order,top3=order[:3],scores=scores,binding=binding)
