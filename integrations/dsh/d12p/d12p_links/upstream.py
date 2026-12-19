"""Source-only D12P predecessor insertion before the full-date reader."""
from __future__ import annotations

from hashlib import sha256
import re

from .ranking import ranked
from .records import Snapshot, normalize, require, validated
from .relations import extract

_HEADER = re.compile(r"^========== daily/[\d-]+/ornn-(\d{6})\.md:", re.MULTILINE)


def _hash(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _ancestors(group, complete, needed):
    if len(group)<2 or max(needed)>=max(complete):
        return False
    by_key={row["id"]:row for row in group}
    pending=[row["id"] for row in group if set(row["source_ids"])<=complete]
    visited=set()
    followed=False
    while pending:
        identity=pending.pop()
        if identity in visited:
            continue
        visited.add(identity)
        for parent in by_key[identity]["target"]:
            if parent is not None:
                followed=True
                pending.append(parent)
    return followed and visited==by_key.keys()


def _supplement(snapshot, memory, route, complete, partial, render, limit):
    if not memory or not complete:
        return memory, [], [], None, "no_complete_anchor"
    nodes={row["id"]:row for row in route["nodes"]}
    context=dict(memory=memory,domain=snapshot.domain,base=snapshot.base,turns=snapshot.turns,
                 now=snapshot.now.isoformat(),delivered=sorted(complete),
                 denied=sorted(snapshot.denied),limit=limit)
    for rank, keys in enumerate(route["summary_groups"],1):
        group=[nodes[k] for k in keys]
        references={n for row in group for n in row["source_ids"]}
        present=references&complete
        missing=references-complete
        if not present or not missing or partial.intersection(references):
            continue
        # All original sources are mandatory. Do not evict existing evidence.
        try:
            body,edits=render(context,sorted(missing))
        except ValueError as error:
            if str(error)=="memory cap exceeded":
                continue
            raise
        # Preserve D12P's first-fitting-group rule. A later or disconnected
        # candidate does not get another pass under a different rank.
        if not _ancestors(group,present,missing):
            return memory,[],[],rank,"not_ancestor"
        return body,edits,sorted(missing),rank,"added"
    return memory,[],[],None,"no_fitting_group"


def enrich(packet, records=None):
    """Validate a native packet, add the transaction route, and keep all base bytes.

    With no supplied records, use conservative literal extraction. A caller may
    instead supply approved current-packet records or a source-bound envelope.
    The return value is a new dict. Full original user turns never appear in
    audit fields and generated titles or summaries never enter the memory body.
    """
    from d12p_full_date import count_tokens,coverage,render

    snapshot=Snapshot(packet)
    require("upstream_audit" not in packet,"already enriched")
    memory=packet.get("memory")
    question=packet.get("question")
    require(type(memory) is str,"missing native memory")
    limit=packet.get("limit",4500)
    before=count_tokens(memory)
    require(type(limit) is int and before<=limit<=4500,"native memory overflow")
    initial_limit=packet.get("baseline_limit",4500)
    require(type(initial_limit) is int and before<=initial_limit<=4500,"baseline memory overflow")
    limit=min(limit,initial_limit)
    headers = _HEADER.findall(memory)
    require(len(headers)==memory.count("========== daily/") and
            all(int(n) in snapshot.turns for n in headers),"unapproved baseline source")
    if "accepted" in packet:
        require(list(packet["accepted"])==list(map(int,headers)),"inconsistent original order")
    delivered,fragments=coverage(memory,snapshot.turns,snapshot.base)
    present=set(delivered)
    partial=set(fragments)
    require((present|partial)<=snapshot.turns.keys(),"invalid original source")
    if "source_map" in packet:
        sources=packet["source_map"]
        require(type(sources) is dict and len(sources)==len(snapshot.turns),"invalid source map")
        for number in snapshot.turns:
            require(sources.get(number,sources.get(str(number)))==snapshot.turns[number]["source"],
                    "source map mismatch")
    if "delivered" in packet:
        require(present==set(packet["delivered"]),"unverified original content")
    if "partial" in packet:
        require(partial==set(packet["partial"]),"unverified original fragments")
    rows=(normalize(snapshot,extract(snapshot)) if records is None else validated(snapshot,records))
    route=ranked(question,rows)
    body,edits,added,rank,reason=_supplement(snapshot,memory,route,present,partial,render,limit)
    complete,remainder=coverage(body,snapshot.turns,snapshot.base)
    require(set(complete)==present|set(added) and set(remainder)==partial,
            "candidate source coverage changed")
    receipt=[]
    recovered=body
    for edit in edits:
        start,extra=edit["offset"],edit["text"]
        require(0<=start<=len(recovered) and recovered.startswith(extra,start),
                "invalid predecessor placement")
        recovered=recovered[:start]+recovered[start+len(extra):]
        receipt.append(dict(offset=start,length=len(extra),sha256=_hash(extra)))
    require(recovered==memory,"original memory changed")
    total=count_tokens(body)
    require(total<=limit,"memory budget exceeded")
    snapshot.check_live(packet)
    require(packet.get("memory")==memory and packet.get("question")==question,
            "original changed during lookup")
    audit=dict(method="literal" if records is None else "supplied",
               records=len(rows),edges=sum(key is not None for row in rows for key in row["target"]),
               groups=len(route["summary_groups"]),rank=rank,reason=reason,
               added_turns=added,original_accepted=list(map(int,headers)),edits=receipt,
               tokens_before=before,tokens_after=total,
               original_sha256=_hash(memory),memory_sha256=_hash(body))
    result=dict(packet,**route,memory=body,tokens=total,delivered=complete,partial=remainder,
                upstream_audit=audit)
    if "accepted" in packet:
        result["accepted"]=list(map(int,_HEADER.findall(body)))
    if "omitted" in packet:
        result["omitted"]=[n for n in packet["omitted"] if n not in added]
    return result
