# SPDX-License-Identifier: Apache-2.0
"""Append only live, attributable W11 excerpts; never send the generated packet itself."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
from typing import Callable

MAX_CHARS = 8192
MAX_TOKENS = 4500
MAX_ROWS = 3
ZONE = timezone(timedelta(hours=8))


@dataclass(frozen=True, repr=False)
class Caller:
    """Construct only inside the trusted DSH adapter, never from tool arguments.

    The host callback attests agent/session identity, original workspace and live
    registration. It must still be valid when the result is put on the wire.
    """
    session: str
    cutoff_ms: int
    domain: str
    bound_domain: str
    main: bool
    channel: str
    active: Callable[[str], bool]

    def check(self):
        if (self.main is not True or self.channel != "dsh" or not isinstance(self.session, str)
                or not self.session.strip() or len(self.session) >= 240
                or type(self.cutoff_ms) is not int or self.cutoff_ms <= 0
                or not isinstance(self.domain, str) or not self.domain.strip()
                or self.domain != self.bound_domain or self.active(self.session) is not True):
            raise PermissionError("no authorized archive caller")


def _arguments(request):
    if type(request) is not dict or set(request) - {"query", "limit", "min_score"}:
        raise ValueError("unexpected request fields")
    query, limit, floor = request.get("query"), request.get("limit", 3), request.get("min_score", 0.)
    if (not isinstance(query, str) or not query.strip() or len(query) > 1000
            or type(limit) is not int or not 1 <= limit <= 50
            or type(floor) not in (int,float) or not math.isfinite(floor) or floor < 0):
        raise ValueError("invalid search request")
    return dict(query=query.strip(), limit=min(MAX_ROWS,limit), min_score=floor)


def _stamp(value):
    return datetime.fromtimestamp(value/1000,ZONE).isoformat(timespec="milliseconds")


def _origin(row):
    return row["source"], row["id"]


def _matches(row, caller, lease, *, complete=False):
    if type(row) is not dict:
        return False
    for field in ("source","id","session","text"):
        value = row.get(field)
        if not isinstance(value,str) or not value.strip():
            return False
        if field!="text" and any(ord(char)<32 or ord(char)==127 for char in value):
            return False
    return (row.get("domain",caller.domain)==caller.domain
            and row.get("scope",caller.domain)==caller.domain
            and row.get("allowed",True) is True and row.get("authorized",True) is True
            and all(row.get(flag,False) is False for flag in
                    ("denied","revoked","withdrawn","private","deleted","ban"))
            and row.get("session")!=caller.session
            and type(row.get("version")) is int and row["version"]>0
            and row.get("role") in ("user","assistant")
            and 0<len(row["text"])<=420
            and type(row.get("time")) is int
            and type(row.get("known_at",row["time"])) is int
            and 0<row["time"]<=row.get("known_at",row["time"])<=caller.cutoff_ms
            and type(row.get("start")) is int and row["start"]>=0
            and type(row.get("end")) is int and row["end"]-row["start"]==len(row["text"])
            and (not complete or (row.get("complete") is True and not row["start"] and row["role"]=="user"))
            and lease.valid(row) is True)


def _seen(text, base, rows):
    compact=lambda s:" ".join(s.split())
    value=compact(text)
    if value in compact(base) or compact(json.dumps(text,ensure_ascii=False)) in compact(base):
        return True
    return any(compact(item["text"])==value for item in rows)


def _packet(caller, query, confirmed, materials):
    labels={}
    sources={}
    ordered=sorted(materials,key=lambda row:(row["time"],row["source"],row["id"]))
    turns=[]
    selected=[]
    for number,row in enumerate(ordered,1):
        handle=labels.setdefault(row["session"],"s"+str(len(labels)+1))
        # Local references have no account names, live SIDs or filesystem paths.
        turns.append(dict(id=number,domain=caller.domain,session=handle,source="u"+str(number),
                          time=_stamp(row["time"]),known_at=_stamp(row.get("known_at",row["time"])),
                          role="user",user=row["text"],assistant="",allowed=True))
        sources[number]=row
        if _origin(row) in confirmed:
            selected.append(number)
    return dict(domain=caller.domain,authorized=True,question=query,now=_stamp(caller.cutoff_ms),
                base=len(turns),turns=turns,denied=[],selected=selected,pool=list(sources),
                keyword=list(sources),vector=[]),sources


class Pending:
    """A single-use operation. No content is returned to the host before final scope checks."""
    def __init__(self, caller=None, request=None, lease=None, enable=False):
        self.caller=caller
        self.request=request
        self.lease=lease
        self.enable=enable
        self.used=False

    def _check(self):
        self.caller.check()
        if self.lease.active() is not True:
            raise PermissionError("archive snapshot expired")

    def finish(self, base, *, count_tokens, enhance=None, provider=None):
        """Return a suffix and content-free status. The caller retains the unchanged base."""
        blank={"suffix":"","audit":{"state":"unavailable","retained":0,"added":0}}
        if self.used or self.lease is None or type(base) is not str:
            return blank
        self.used=True
        try:
            return self._merge(base,count_tokens,enhance,provider)
        except Exception:
            # Never reflect exceptions, private source identifiers or paths to the host.
            return blank

    def _merge(self,base,count,enhance,provider):
        self._check()
        lease,caller=self.lease,self.caller
        query=self.request["query"]
        limit=self.request["limit"]
        def fits(items):
            if len(items)>limit or any(sum(row["source"]==r["source"] for r in items)>2 for row in items):
                return False
            text=lease.render(items)
            return (isinstance(text,str) and len(text.encode("utf-16-le"))<=2*MAX_CHARS and
                    count(base+("\n\n" if base and text else "")+text)<=MAX_TOKENS)
        if count(base)>MAX_TOKENS:
            return {"suffix":"","audit":{"state":"base_over_budget","retained":0,"added":0}}
        rows=[]
        linked=set()
        discarded=0
        originals={}
        for record in lease.baseline:
            if not _matches(record,caller,lease):
                continue
            origin=_origin(record)
            originals[origin]=record
            if origin in linked or _seen(record["text"],base,rows):
                discarded+=1
                continue
            if fits(rows+[record]):
                rows.append(record)
                linked.add(origin)
        before=len(rows)
        state="legacy"
        if self.enable and enhance is not None and len(rows)<limit and originals:
            try:
                self._check()
                approvals={}
                confirmed=set()
                for row in lease.full_users():
                    if not _matches(row,caller,lease,complete=True):
                        continue
                    key=_origin(row)
                    if key in approvals:
                        continue
                    if key in originals:
                        original=originals[key]
                        if (original["role"]!="user" or row["time"]!=original["time"]
                                or row["version"]!=original["version"]
                                or row["text"]!=original["text"] or original["start"]!=0):
                            continue
                        if key in linked or _seen(row["text"],base,[]):
                            confirmed.add(key)
                    approvals[key]=row
                # A snippet can never impersonate a fully delivered utterance.
                if confirmed and len(approvals)>len(confirmed):
                    packet,sources=_packet(caller,query,confirmed,approvals.values())
                    self._check()
                    if not all(lease.valid(row) is True for row in sources.values()):
                        raise PermissionError("changed sources")
                    verdict=enhance(deepcopy(packet),provider=provider)
                    self._check()
                    if not all(lease.valid(row) is True for row in sources.values()):
                        raise PermissionError("changed sources")
                    expected_map={row["id"]:row["source"] for row in packet["turns"]}
                    if (verdict.get("source_map")!=expected_map or
                            any(type(n) is not int for n in verdict["source_map"])):
                        raise ValueError("unbound archive response")
                    proposed=verdict["added"]
                    upstream=verdict.get("upstream_audit",{})
                    predecessors=upstream.get("added_turns",[])
                    original=upstream.get("original_accepted",None if predecessors else packet["selected"])
                    accepted=verdict.get("accepted")
                    if any(type(seq) not in (list,tuple) or any(type(n) is not int or n not in sources
                           for n in seq) or len(set(seq))!=len(seq)
                           for seq in (original,accepted,proposed,predecessors)):
                        raise ValueError("invalid archive response")
                    if (list(original)!=packet["selected"] or
                            set(accepted)!=set(original).union(predecessors)):
                        raise ValueError("unbound original selection or ancestry")
                    added=[*predecessors,*proposed]
                    if any(type(i) is not int or i not in sources
                            or i in packet["selected"] for i in added) or len(added)!=len(set(added)):
                        raise ValueError("invalid proposal")
                    # Do not trust generated text. Resolve IDs back to held user originals.
                    new=[]
                    for key in added:
                        row=sources[key]
                        if not _seen(row["text"],base,rows+new):
                            new.append(row)
                    if new and fits(rows+new):
                        rows+=new
                        state="enhanced"
                    else:
                        state="kept"
                else:
                    state="no_verified_gap"
            except Exception:
                rows=rows[:before]
                state="enhancement_unavailable"
        self._check()
        if not all(_matches(row,caller,lease) for row in rows):
            raise PermissionError("source revoked")
        result=lease.render(rows) if rows else ""
        if not fits(rows):
            raise ValueError("over budget")
        self._check()
        if not all(lease.valid(row) is True for row in rows):
            raise PermissionError("source removed during final rendering")
        caller.check()
        return {"suffix":result,"audit":dict(state=state,retained=before,added=len(rows)-before,
                                              deduplicated=discarded)}


def begin(*, request, authority, backend, enabled=False):
    """First phase, while the normal scoped search is in flight. Disabled by default."""
    if type(authority) is not Caller or type(enabled) is not bool:
        return Pending()
    try:
        authority.check()
        args=_arguments(request)
        lease=backend.open(authority,args,augmented=enabled)
        authority.check()
        return Pending(authority,args,lease,enabled)
    except Exception:
        return Pending()


def enhance_archive(*, request, authority, backend, base, count_tokens,
                    enhance=None, provider=None, enabled=False):
    return begin(request=request,authority=authority,backend=backend,enabled=enabled).finish(
        base,count_tokens=count_tokens,enhance=enhance,provider=provider)
