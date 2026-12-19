"""Verified, reversible de-duplication in the scoring view only.

The actual reader memory is never edited. Nonidentical or ambiguous source spans
fail closed to the previous scorer. Only previously delivered bytes are used.
"""
from __future__ import annotations
from functools import cache
from hashlib import sha256
import json
import re
from d12p_full_date.evidence import api,legacy,protocol
from d12p_full_date.evidence.protocol import require
from pathlib import Path
ROOT=Path(__file__).resolve().parent
from .vector_bank import vectors
from d12p_full_date.shared.render import block,coverage,original



def digest(raw):
    return sha256(raw.encode("utf8") if isinstance(raw,str) else raw).hexdigest()

def source_intervals(ctx):
    """Locate memory sections using the same marker grammar as D12P."""
    memory=ctx["memory"]
    sections=list(original()._SECTION.finditer(memory))
    start=len("【相关记忆】\n")
    records=[]
    for i,boundary in enumerate(sections):
        part=memory[start:boundary.start()]
        headers=list(original()._HEADER.finditer(part))
        require(headers and headers[0].start()==0 and len(headers)==part.count("========== daily/"),"bad section")
        for j,m in enumerate(headers):
            terminal=headers[j+1].start()-2 if j+1<len(headers) else len(part)
            require(j+1==len(headers) or part[terminal:terminal+2]=="\n\n","bad delimiter")
            records.append(dict(turn=int(m[2]),date=m[1],line=int(m[3]),section=i,
                                start=start+m.start(),head_end=start+m.end(),end=start+terminal,
                                first=j==0,last=j+1==len(headers)))
        if boundary[1]!="最近对话":
            break
        start=boundary.end()
    return records

def project(ctx):
    raw=ctx["memory"]
    if not raw:
        return ctx,[]
    sections=source_intervals(ctx)
    marked={}
    for row in sections:
        number=row["turn"]
        turn=ctx["turns"].get(number)
        require(turn and turn["time"][:10]==row["date"],"unverified section")
        if raw.startswith("["+turn["time"]+"] 用户：",row["head_end"]):
            marked.setdefault(number,[]).append(row)
    duplicates={n:items for n,items in marked.items() if len(items)>1}
    if not duplicates:
        return ctx,[]
    allowed,_=api._read(ctx)
    to_remove=[]
    for number,rows in duplicates.items():
        require(number in allowed,"partial without full source")
        origin=ctx["turns"][number]
        canonical=block(origin)
        complete=[r for r in rows if raw[r["start"]:r["end"]]==canonical]
        require(len(complete)==1,"full copy must occur once")
        literal="["+origin["time"]+"] 用户："+origin["user"]
        for row in rows:
            if row is complete[0]:
                continue
            fragment=raw[row["head_end"]:row["end"]]
            # A partial user head must be a literal prefix of its fully embedded source.
            require(row["line"]==3 and 0<len(fragment)<len(literal)
                    and literal.startswith(fragment),"unproven partial")
            require(not (row["first"] and row["last"]),"cannot empty a section")
            first=row["start"] if not row["last"] else row["start"]-2
            end=row["end"] if row["last"] else row["end"]+2
            to_remove.append((first,end,number))
    ordered=sorted(to_remove)
    require(all(a[1]<=b[0] for a,b in zip(ordered,ordered[1:])),"overlap")
    changed=raw
    edits=[]
    for start,end,number in reversed(ordered):
        edits.append((start,raw[start:end],number))
        changed=changed[:start]+changed[end:]
    original_bytes=changed
    for start,value,_ in reversed(edits):
        original_bytes=original_bytes[:start]+value+original_bytes[start:]
    require(raw==original_bytes,"reversal")
    complete,partial=coverage(changed,ctx["turns"],ctx.get("base",max(ctx["turns"])))
    require(set(complete)==set(ctx["delivered"]) and set(partial)==set(ctx["partial"]),"coverage changed")
    return dict(ctx,memory=changed),[dict(offset=start,n=len(value),turn=turn,removed_sha=digest(value)) for start,value,turn in edits]

def combine(ctx,view,edits,history,risk_model,focus_model):
    args,kwargs,plan=protocol.prepare(view)
    bank=vectors()

    missing=[h for h in plan["sha256"] if h not in bank]
    if missing:
        raise ValueError("missing_vector")
    model=legacy.engine(history)
    values=model.score(*args,**kwargs,encoded=[(h,bank[h]) for h in plan["sha256"]],
                       binding=plan["binding"],encoder_sha256=protocol.ENCODER,
                       models=tuple(dict.fromkeys((risk_model,focus_model))))["models"]
    allowed=set(ctx["delivered"])-set(ctx["partial"])
    focus=[n for n in values[focus_model]["order"] if n in allowed][:3]
    risk=values[risk_model]["review_priority"]
    base=api.run(ctx)
    cuts=legacy.thresholds()[risk_model]
    insufficient=risk>=cuts["threshold"]
    level="high" if insufficient else "uncertain" if risk>=cuts["low"] else "low"
    reasons=[r for r in base["reasons"] if r!="predicted_source_gap"]
    if insufficient:
        reasons.append("predicted_source_gap")
    audit=dict(path=risk_model,focus_path=focus_model,fallback_reason=None,excluded_history=history,
               risk_label="source_risk_rank",threshold=cuts["threshold"],uncertain_from=cuts["low"],
               risk_band=level,unit_count=base["audit"]["unit_count"],external_calls=0)
    if edits or missing:
        audit.update(scoring_edits=edits,extra_vectors=len(missing),wire_sha=digest(ctx["memory"]),
                     scoring_sha=digest(view["memory"]))
    return dict(risk=risk,insufficient=insufficient,focus=focus,missing_terms=base["missing_terms"],
                reasons=reasons,audit=audit)

def run(ctx,*,excluded_history=None,risk_model="T11",focus_model="T11"):
    history=excluded_history if excluded_history is not None else ctx.get("excluded_history")
    require(history is None or history in legacy.PINS,"unknown exclusion")
    require(risk_model in legacy.MODELS and focus_model in legacy.MODELS,"unsupported variant")
    try:
        view,edits=project(ctx)
        return combine(ctx,view,edits,history,risk_model,focus_model)
    except (ValueError,ImportError,KeyError,IndexError,TypeError,OSError) as exc:
        output=api.run(ctx)
        code=str(exc)
        reason=code if code in ("missing_vector","changed_delivery","no_memory","no_user_header","header_not_authorized","unproven partial") else "unsupported_input"
        path="v1"
        value=output["risk"]
        if reason=="missing_vector" and output["audit"]["unit_count"]>0:
            scorer,model=legacy.t06(history)
            value=scorer.predict(model,ctx["question"],ctx["memory"])
            path="T06"
        cutoff=legacy.thresholds()[path]
        output["risk"]=value
        output["insufficient"]=value>=cutoff["threshold"]
        output["audit"].update(path=path,focus_path="v1",fallback_reason=reason,threshold=cutoff["threshold"],
                               risk_band="high" if output["insufficient"] else "uncertain" if value>=cutoff["low"] else "low")
        if str(exc)=="header_not_authorized":
            sources={row["turn"] for row in source_intervals(ctx)}
            rejected=sources-set(api._read(dict(ctx,delivered=sorted(sources),partial=[]))[0])
            if rejected and all(t in ctx["turns"] and not ctx["turns"][t]["user"].strip()
                                and ctx["turns"][t]["assistant"].strip() for t in rejected):
                output["audit"]["fallback_reason"]="assistant_only_header"
        return output

def run_t13(ctx,*,excluded_history=None):
    return run(ctx,excluded_history=excluded_history,risk_model="T13",focus_model="T13")
