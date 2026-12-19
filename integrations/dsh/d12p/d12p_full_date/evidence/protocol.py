"""D12P -> pre-existing T11/T13 caller proof, with explicit source and time checks."""
from __future__ import annotations

from functools import cache
from pathlib import Path
from datetime import datetime
from hashlib import sha256
import importlib.util
import json
import re

from .api import _read

ROOT=Path(__file__).resolve().parent
from d12p_vectors.weights import reader_root
DEPLOY=reader_root()/"t11"
ENCODER="2b0cf8f17b4c723c27303015383c27ec4bf2d8314bb677d05e920dd70bb0f16b"
HEAD=re.compile(r"========== (daily/(\d{4}-\d\d-\d\d)/ornn-(\d{6})\.md):(\d+)-(\d+) \[[^\n]*\] ==========")
ADDED_DATE=re.compile(r"\(\d{4}-\d\d-\d\d 周[一二三四五六日天]\)")

def checked(path,digest):
    actual=sha256(path.read_bytes()).hexdigest()
    if actual!=digest:
        raise ValueError("artifact changed: "+str(path))
    spec=importlib.util.spec_from_file_location("packet_"+path.stem,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

@cache
def bridge():
    model=checked(DEPLOY/"compare.py","6c3f6348520f6a345ee3c3a70c6bfbf3dbb0fd44c4af72e1ec8fb48fd5b43eff")
    if model.ENCODER!=ENCODER:
        raise ValueError("invalid legacy encoder")
    return model

def require(ok,code):
    if not ok:
        raise ValueError(code)

def restrict(ctx):
    """Validate all referenced IDs and current delivered IDs before touching any predictive feature."""
    from d12p_full_date.shared.render import coverage
    source=ctx["turns"]
    body=ctx["memory"]
    require(type(body) is str and body.startswith("【相关记忆】\n"),"no_memory")
    text=body.partition("\n\n【作答契约】")[0].partition("\n\n【作答核对】")[0]
    require(text!=body and "【作答" not in text,"privacy_boundary")
    headers=[HEAD.fullmatch(line) for line in text.split("\n") if line.startswith("========== ")]
    require(headers and all(headers),"unsupported_header")
    refs={int(header[3]) for header in headers}
    permitted,_=_read(dict(ctx,delivered=sorted(refs),partial=[]))
    require(set(permitted)==refs,"header_not_authorized")
    require(all(header[2]==source[int(header[3])]["time"][:10] for header in headers),"source_date")
    complete,partial=coverage(body,source,max(refs))
    require(set(complete)==set(ctx["delivered"]) and set(partial)==set(ctx["partial"]),"changed_delivery")
    return text

def prepare(ctx):
    """Use the submitted D12P bytes, not a synthesized prompt. Only proven user lines are extended."""
    text=restrict(ctx)
    ticket=bridge()
    spans=ticket.ranker.spans
    body=ctx["memory"]
    question=ctx["question"]
    observations,locations,hints,raw=ticket.ranker.frozen._project(question,body)
    require(bool(observations),"no_user_header")
    line_to_path={entry.line:loc[0] for entry,loc in zip(observations,locations,strict=True)}
    source=ctx["turns"]
    domain=ctx["domain"]
    by_head={}
    fragments={}
    mapping={}
    heads=[]
    offset=0
    block=-1
    section=None
    for line_id,line in enumerate(text.split("\n")):
        position=offset
        offset+=len(line)+1
        header=HEAD.fullmatch(line)
        if header:
            block+=1
            key=int(header[3])
            turn=source[key]
            user_lines=("["+turn["time"]+"] 用户："+turn["user"]).split("\n")
            section=(header[1],key,turn,user_lines,int(header[4]),int(header[5]),line_id)
            continue
        if not section or not line.strip():
            continue
        path,key,turn,user_lines,start_line,end_line,header_id=section
        original_line=start_line+line_id-header_id-1
        if not (3<=original_line<=end_line and original_line-3<len(user_lines)):
            continue
        original=user_lines[original_line-3]
        if line in original:
            literal=line
        else:
            literal=ADDED_DATE.sub("",line)
            if not literal or literal not in original:
                continue
        start=original.index(literal)
        marker=sha256(json.dumps([domain,key,path,turn["time"],turn["user"]],ensure_ascii=False).encode()).hexdigest()
        part=dict(id=key,block=block,source_id=marker,start=position,end=position+len(line),
                  source_start=start,source_end=start+len(literal),source_line=original_line,
                  display_line=line_id,path=path,time=turn["time"],role="user",domain=domain,
                  allowed=True,revoked=False,sha=spans.sha(line))
        if line_id in line_to_path:
            require(line_to_path[line_id]==path and key not in by_head and original_line==3 and start==0,
                    "ambiguous_head")
            mapping[line_id]=key
            part["line"]=line_id
            by_head[key]=part
            heads.append(dict(id=key,line=line_id,text=line))
        elif not spans.blocked(line) and original.count(literal)==1:
            fragments.setdefault(key,[]).append(part)
    require(set(mapping)==set(line_to_path),"unattested_head")
    proof_heads=[]
    parts=[]
    for key,head in by_head.items():
        last=head
        for part in sorted(fragments.get(key,()),key=lambda x:(x["source_line"],x["source_start"])):
            point=part["source_line"],part["source_start"]
            end=last["source_line"],last["source_end"]
            if point<end:
                continue
            if last is head:
                proof_heads.append(head)
            parts.append(dict(part,line=head["line"],join=spans.joiner(*end,*point)))
            last=part
    proof=dict(version=1,body_sha=spans.sha(text),unit_sha=spans.signature(heads),
               scope=dict(domain=domain,now=ctx["now"],cutoff=max(source),authorized=True,revoked=False),
               heads=proof_heads,parts=parts)
    args=(question,body,mapping,proof)
    kwargs=dict(domain=domain,approved_digest=spans.fingerprint(proof),cutoff=ctx["now"])
    plan=ticket.plan(*args,**kwargs)
    require(all(x in ctx["turns"] for x in plan["ids"]),"unverified_turn")
    return args,kwargs,plan
