"""Offline T10 row focus. The host must authorize both the complete V2 packet and
the independent span attestation before invoking this adapter, then recheck on use.
"""
from pathlib import Path
from datetime import datetime,timezone
import importlib.util
import hashlib
import json
import re
import numpy as np

HERE=Path(__file__).resolve().parent
VERSION="v2-span-content-focus-1"
SPAN_SHA="c08b014663afbbf938a0dd372d5b0edcee35f2fffebb31c0bc010a232ba18158"
FROZEN_SHA="855b595165ba56cbe6d1acd63b47143a67eefa02e6921c29ff68b94797a839fb"


def require(condition,message):
    if not condition:raise ValueError(message)


def sha(value):
    return hashlib.sha256(value if type(value)is bytes else value.encode()).hexdigest()


def _module(file,digest):
    path=HERE/file
    require(sha(path.read_bytes())==digest,"component checksum")
    spec=importlib.util.spec_from_file_location("_v2_focus_"+path.stem,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


frozen=_module("frozen_features.py",FROZEN_SHA)
spans=_module("spans.py",SPAN_SHA)
ENCODER=frozen.ENCODER
WIDTH=frozen.WIDTH
COLUMNS=frozen.COLUMNS


def _clock(s):
    require(type(s)is str and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)",s),
            "timezone and timestamp required")
    return datetime.fromisoformat(s).astimezone(timezone.utc)


def _prepare(question,body,source_by_line,proof,approved_digest,cutoff):
    require(type(question)is str and question.strip() and type(body)is str and body.strip(),"missing question or body")
    require(type(proof)is dict and type(approved_digest)is str and
            re.fullmatch("[0-9a-f]{64}",approved_digest) and approved_digest==spans.fingerprint(proof),
            "incorrect proof binding")
    when=_clock(cutoff)
    require(type(proof.get("version"))is int and proof["version"]==1 and
            type(proof.get("heads"))is list and type(proof.get("parts"))is list,"proof shape")
    if "scope"in proof:
        scope=proof["scope"]
        require(type(scope)is dict and scope.get("authorized")is True and scope.get("revoked")is False
                and type(scope.get("domain"))is str and scope["domain"].strip()
                and type(scope.get("cutoff"))is int and scope["cutoff"]>=0
                and _clock(scope["now"])<=when,"unavailable scope")
    else:require(not proof["parts"] and not proof["heads"],"unattributed source")
    observations,locations,hints,original=frozen._project(question,body)
    lines=[v.line for v in observations]
    require(lines and type(source_by_line)is dict and all(type(k)is int for k in source_by_line)
            and set(source_by_line)==set(lines),"incomplete or unexpected source mapping")
    ids=[source_by_line[n]for n in lines]
    require(all((type(v)is str and v.strip() and len(v)<=256)or(type(v)is int and 0<=v<2**53)for v in ids)
            and len(set(ids))==len(ids),"invalid source identity")
    prefix=body.partition("\n\n【作答契约】")[0].partition("\n\n【作答核对】")[0]
    require(body.startswith(prefix+"\n\n【作答") and "【作答" not in prefix,"layout mismatch")
    # Check timestamped role starts before any externally callable encoding step.
    for line in prefix.split("\n"):
        stamp=re.match(r"^\[(?:(?:user|assistant|system) @ )?(\d{4}-\d\d-\d\dT[^\]]+)\]",line)
        if stamp:require(_clock(stamp[1])<=when,"evidence beyond cutoff")
    require(all(v.clock is not None for v in observations),"unattributed time")
    old_units=[dict(id=uid,line=v.line,text=text,content=v.content,block=v.block)
               for uid,v,text in zip(ids,observations,original[1:],strict=True)]
    restored=spans.restore(prefix,old_units,proof,approved_digest=approved_digest)
    require([v["line"]for v in restored]==lines and [v["id"]for v in restored]==ids,"changed source mapping")
    texts=[question]+[u["text"] for u in restored]
    require(all(type(s)is str and s.startswith(t)for s,t in zip(texts,original,strict=True)),
            "unexpected source replacement")
    hashes=[sha(t)for t in texts]
    ticket=sha(json.dumps([VERSION,sha(body),approved_digest,cutoff,ENCODER,ids,lines,hashes],
                          ensure_ascii=False,separators=(",",":"),allow_nan=False))
    changed=[old._replace(content=u["content"])for old,u in zip(observations,restored,strict=True)]
    return dict(texts=texts,ids=ids,lines=lines,sha256=hashes,binding=ticket),observations,hints,changed


def inputs(question,body,source_by_line,proof,*,approved_digest,cutoff):
    """Question then one authorized string per original user line in original order."""
    return _prepare(question,body,source_by_line,proof,approved_digest,cutoff)[0]


def validate(model,held=None):
    require(model["version"]==VERSION and model["span_sha256"]==SPAN_SHA and
            model["frozen_sha256"]==FROZEN_SHA,"wrong feature protocol")
    frozen.validate(dict(model,version=frozen.VERSION),held)
    return model


def load_model(file=None,expected_sha256=None):
    """Load the development-only weights, not the historical evaluation folds."""
    path=Path(file) if file is not None else HERE/"full.json"
    if expected_sha256 is None:
        manifest=json.loads((HERE/"manifest.json").read_bytes())
        require(manifest["version"]==VERSION and manifest["encoder_weight_sha256"]==ENCODER,"package mismatch")
        for name in ("literal.py","frozen_features.py","spans.py","span_rank.py"):
            require(sha((HERE/name).read_bytes())==manifest["files"][name],"code checksum")
        expected_sha256=manifest["files"]["full.json"]
    raw=path.read_bytes()
    require(sha(raw)==expected_sha256,"weight checksum")
    return validate(json.loads(raw))


def rank(question,body,source_by_line,proof,encoded,model,*,approved_digest,cutoff,binding,encoder_sha256):
    """The caller pairs each embedding with the SHA-256 of the exact UTF-8 input."""
    require(encoder_sha256==ENCODER,"encoder mismatch")
    validate(model)
    plan,observations,hints,changed=_prepare(question,body,source_by_line,proof,approved_digest,cutoff)
    require(binding==plan["binding"] and len(encoded)==len(plan["texts"]),"packet or encoder binding")
    vector=[]
    for pair,sig in zip(encoded,plan["sha256"],strict=True):
        require(type(pair)in(list,tuple) and len(pair)==2 and pair[0]==sig,"embedding order")
        row=np.asarray(pair[1])
        require(row.dtype.kind=="f"and row.shape==(WIDTH,) and np.isfinite(row).all(),"vector shape or type")
        vector.append(row)
    baseline=frozen.original.matrix(question,observations,hints)[0]
    features=combine(question,observations,hints,changed,baseline,vector)
    scores=frozen._scores(model,features)
    order=[plan["ids"][i]for i in sorted(range(len(scores)),key=lambda i:-scores[i])]
    return dict(ids=plan["ids"],lines=plan["lines"],order=order,top3=order[:3],scores=scores,binding=binding)


def combine(question,observations,hints,changed,baseline,vector):
    """Only T05's content field changes. The 10 frozen vector columns stay identical."""
    old=frozen.features(baseline,[r.block for r in observations],vector)
    if observations==changed:return old
    require(len(observations)==len(changed) and all(x._replace(content=y.content)==y
            for x,y in zip(observations,changed,strict=True)),"unexpected metadata")
    new=frozen.original.matrix(question,changed,hints)[0]
    return [a+b[68:]for a,b in zip(new,old,strict=True)]
