"""C only changes the final expansion of an independently authenticated recent excerpt.

A trusted host provides recent_exclusive after verifying the native selection,
L4 section provenance, update flags and other user supplements against A.
This renderer never infers provenance from the text, date, or query. Additional
checks can remove a proposal, never create eligibility.
"""
from __future__ import annotations
from datetime import datetime
from hashlib import sha256
import re

HEAD="【相关记忆】\n"
CONTRACT="5a4859853bc5a3fcc5913ef41e592692de463ce9a40aaf28a9ce5ad3637bdd1e"
LABEL={"user":"用户：","assistant":"助手："}
_CHANGE=re.compile(r"\b(?:correction|corrected|revised|replaced|postponed|rescheduled|cancelled|canceled|"
                   r"no longer|disregard (?:my|the) (?:earlier|previous)|updated? (?:plan|date|schedule|time)|"
                   r"i (?:was wrong|made a mistake))\b|更正|纠正|改期|纠错|作废|延期|撤回|以此为准|"
                   r"之前(?:有误|错了|说错)|不再有效|后续更新|改成|改为|已取消",re.I)


def _ok(value):
    if not value:
        raise ValueError("inconsistent coordinate authority")


def _clock(raw):
    _ok(type(raw)is str and raw and not any(c in raw for c in "\n\r[]"))
    d=datetime.fromisoformat(raw)
    _ok(d.utcoffset() is not None)
    return d


def _safe(row):
    return (row.get("allowed",True) is True and row.get("authorized",True) is True
        and not any(row.get(k) for k in ("revoked","withdrawn","deleted","private","ban")))


def _one(text,ranges):
    """Only overlap and exact adjacency are continuous. Never bridge a gap."""
    spans=[]
    for start,end in sorted(ranges):
        _ok(type(start)is type(end)is int and 0<=start<end<=len(text))
        if not spans or start>spans[-1][1]:
            spans.append((start,end))
        else:
            spans[-1]=(spans[-1][0],max(end,spans[-1][1]))
    if len(spans)!=1:
        return None
    a,b=spans[0]
    if not text[a:b].strip():
        return None
    if any(0<i<len(text) and text[i-1:i+1]=="\r\n" for i in (a,b)):
        return None
    return a,b


def _proof(ctx,pack):
    selected=tuple(pack["selected"])
    _ok(_safe(ctx) and type(ctx["base"])is int and selected and len(set(selected))==len(selected)
        and selected==tuple(pack["complete"]))
    visible=set(ctx["visible"])
    _ok(visible<=(chosen:=set(selected)) and visible=={k for k,r in ctx["spans"].items() if r})
    _ok(all(role=="user" for n,role in chosen-visible))
    blocked=set(ctx.get("blocked",()))
    for label in ("clock_blocked","denied","hard_veto"):
        blocked.update(ctx.get(label,()))
    now=_clock(ctx["now"])
    rows=ctx["turns"]
    previous=None
    originals=[]
    labels=ctx.get("role_labels",LABEL)
    for n,role in selected:
        row=rows[n]
        _ok(type(n)is type(row["id"])is int and row["id"]==n and 0<n<=ctx["base"]
            and role in labels and n not in blocked and (n,role) not in blocked
            and row.get("domain",ctx.get("domain"))==ctx.get("domain") and _safe(row)
            and row.get(role+"_allowed",True) is True and row.get(role+"_authorized",True) is True
            and not row.get("denied") and not row.get(role+"_withdrawn"))
        stamp=row["time"]
        dt=_clock(stamp)
        _ok(dt<=_clock(row.get("known_at",stamp))<=_clock(row.get(role+"_known_at",row.get("known_at",stamp)))<=now)
        pos,index=row["position"],row[role+"_index"]
        _ok(type(pos)is type(index)is int and min(pos,index)>=0 and row["session"])
        order=(dt,pos,index,n)
        _ok(previous is None or previous<order)
        previous=order
        raw=row[role]
        _ok(type(raw)is str and raw.strip())
        originals.append((n,role,"["+stamp+"] "+labels[role],raw))
    prior=HEAD+"\n\n".join(header+text for n,role,header,text in originals)+"\n\n"
    _ok(pack["memory"].startswith(prior))
    tail=pack["memory"][len(prior):]
    _ok(sha256(tail.encode("utf-8")).hexdigest()==CONTRACT)
    return originals,tail,visible,chosen


def _preserve(ctx,visible,chosen):
    # Distinct or multi-role support on the same physical turn always wins.
    protected={n for n,role in chosen-visible}
    for positions in (ctx.get("added",()),ctx.get("evidence",{}).get("added",()),
                      ctx.get("updated_turns",()),ctx.get("protected_turns",())):
        protected.update(positions)
    notes=ctx.get("nodes",())
    by_id={note["id"]:note for note in notes if note.get("id")}
    for note in notes:
        for op,target in zip(note.get("op",()),note.get("target",()),strict=True):
            if op not in ("edit","cancel","drop","replace"):
                continue
            protected.update(note.get("source_ids",()))
            if target in by_id:
                protected.update(by_id[target].get("source_ids",()))
    return protected


def _render(originals,tail,clips):
    parts=[HEAD]
    pos=len(HEAD)
    spans=[]
    for i,(n,role,header,text) in enumerate(originals):
        label=("\n\n" if i else "")+header
        a,b=clips.get((n,role),(0,len(text)))
        _ok(0<=a<b<=len(text) and (role=="assistant" or (a,b)==(0,len(text))))
        parts.extend((label,text[a:b]))
        pos+=len(label)
        spans.append(dict(turn=n,role=role,start=pos,end=pos+b-a,source_start=a,source_end=b))
        pos+=b-a
    parts.extend(("\n\n",tail))
    return "".join(parts),spans


def present(ctx):
    """Render only verified, source-contiguous, recent-only assistant excerpts."""
    pack=ctx["packed"]
    memory=pack["memory"]
    audit=dict(fallback=1,invalid=0,ineligible=0,protected=0,ambiguous=0,over_limit=0,
              certified=0,extra_protected=0,already_whole=0,changed_positions=0,delta_tokens=0,
              changed_bytes=0,users=0,assistants=0)
    unchanged=dict(memory_text=memory,spans=[],audit=audit)
    if not _safe(ctx) or ctx.get("protected") or ctx.get("held") or ctx.get("eligible",True) is not True:
        audit["protected"]=1
        return unchanged
    if pack.get("mode")!="replace" or not ctx.get("recent_exclusive"):
        audit["ineligible"]=1
        return unchanged
    try:
        count=ctx["count_tokens"]
        _ok(ctx["limit"]==4500 and type(pack["tokens"])is int and count(memory)==pack["tokens"]<=4500)
        originals,tail,visible,chosen=_proof(ctx,pack)
        protected=_preserve(ctx,visible,chosen)
        refs=tuple(ctx["recent_exclusive"])
        _ok(len(refs)==len(set(refs)) and set(refs)<=visible and len(refs)<=2)
        audit["certified"]=len(refs)
        audit["users"]=sum(r=="user" for n,r in chosen)
        audit["assistants"]=len(chosen)-audit["users"]
        clips={}
        delta=0
        for key in refs:
            n,role=key
            _ok(type(n)is int and role=="assistant")
            raw=ctx["turns"][n][role]
            if (n in protected or _CHANGE.search(raw)
                    or (n,"user") in visible and _CHANGE.search(ctx["turns"][n]["user"])):
                audit["extra_protected"]+=1
                continue
            interval=_one(raw,ctx["spans"][key])
            if interval is None:
                audit["ambiguous"]=1
                return unchanged
            a,b=interval
            if not (raw[:a].strip() or raw[b:].strip()):
                audit["already_whole"]+=1
                continue
            clips[key]=interval
            delta+=len(raw.encode("utf-8"))-len(raw[a:b].encode("utf-8"))
        if not clips:
            return unchanged
        material,spans=_render(originals,tail,clips)
        tokens=count(material)
        if tokens>4500:
            audit["over_limit"]=1
            return unchanged
        _ok(_render(originals,tail,{})[0]==memory)
        _ok(material!=memory and len(memory.encode("utf-8"))-len(material.encode("utf-8"))==delta)
        for s in spans:
            raw=ctx["turns"][s["turn"]][s["role"]][s["source_start"]:s["source_end"]]
            _ok(material[s["start"]:s["end"]].encode("utf-8")==raw.encode("utf-8"))
        audit.update(fallback=0,changed_positions=len(clips),changed_bytes=delta,delta_tokens=tokens-pack["tokens"])
        return dict(memory_text=material,spans=spans,audit=audit)
    except (KeyError,TypeError,AttributeError,IndexError,ValueError,OverflowError,UnicodeError):
        audit["invalid"]=1
        return unchanged
