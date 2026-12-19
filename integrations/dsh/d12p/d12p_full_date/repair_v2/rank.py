"""Bounded PEC/Bala over approved user sources, with an optional exact vector view."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from math import log
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import numpy as np

from d12p_full_date.shared.render import require

@lru_cache(maxsize=1)
def old_tools():
    from . import selector, signals
    return selector, signals


def clock(text):
    date = datetime.fromisoformat(text)
    require(date.utcoffset() is not None, "naive clock")
    return date


def signature(ctx):
    scope, now = ctx["domain"], clock(ctx["now"])
    denied = set(ctx.get("denied",()))
    require(isinstance(scope,str) and scope and not denied.intersection(ctx["turns"]),"bad scope")
    mark = sha256()
    for text in (scope, ctx["question"], ctx["now"], str(ctx["base"]), str(sorted(denied))):
        mark.update(sha256(text.encode("utf8")).digest())
    for i,row in ctx["turns"].items():
        require(type(i) is int and type(row.get("id")) is int and 0<i<=ctx["base"] and row["id"]==i,
                "source id")
        require(row.get("domain",scope)==scope and row.get("scope",scope)==scope and
                row.get("role","user")=="user" and row.get("allowed",True) is True and
                all(row.get(k,False) is False for k in ("withdrawn","revoked","private","denied","ban","deleted")),
                "source scope")
        require(clock(row["time"]) <= now and clock(row.get("known_at",row["time"])) <= now,
                "future source")
        mark.update(i.to_bytes(8,"big"))
        mark.update(row["time"].encode("ascii"))
        mark.update(sha256(row["user"].encode("utf8")).digest())
    return mark.digest()


def text_ok(text):
    old,_ = old_tools()
    return (isinstance(text,str) and bool(text.strip()) and len(text.encode("utf8"))<=8192
            and not old._CONTROL.search(text) and not old._INJECT.search(old._norm(text)))


def check_time(deadline):
    if monotonic() >= deadline:
        raise TimeoutError("repair deadline")


class NativeIndex:
    """A host-bound matrix. Only exact matches to this scoped request may use it."""
    def __init__(self, ctx, ids, matrix, query):
        self.signature = signature(ctx)
        self.ids = tuple(ids)
        self.owner = {n:i for i,n in enumerate(ids)}
        require(len(self.owner)==len(ids) and all(i in ctx["turns"] for i in ids), "bad vector source")
        self.v = np.asarray(matrix,dtype=np.float32).copy()
        self.q = np.asarray(query,dtype=np.float32).copy()
        require(self.q.ndim==1 and self.v.shape==(len(ids),len(query)) and np.isfinite(self.v).all()
                and np.isfinite(self.q).all() and np.all(abs(np.linalg.norm(self.v,axis=1)-1)<.001)
                and abs(np.linalg.norm(self.q)-1)<.001,"invalid embeddings")
        self.v.setflags(write=False)
        self.q.setflags(write=False)

    def check(self,ctx):
        require(self.signature==signature(ctx),"stale repair index")


@dataclass(frozen=True)
class Option:
    number: int
    score: float
    matched: tuple
    gap: tuple
    clues: tuple
    same_code: bool
    reason: str


def _scan(ctx, index, focus, query_terms, excluded, deadline):
    """Shortlist against the whole visible history. No pool bonus, no target list."""
    old,signals = old_tools()
    direct = set(query_terms)
    shortlist = set()
    if index is not None and index.ids:
        dense = signals._dot(index.v, index.q, lambda:check_time(deadline))
        shortlist.update(index.ids[i] for i in np.argsort(-dense,kind="stable")[:48])
        seeds = [index.owner[n] for n in focus if n in index.owner]
        if seeds:
            # Same anchor mixture as the historical PEC implementation.
            mixed = .74*index.q + .26*index.v[seeds]
            mixed /= np.maximum(np.linalg.norm(mixed,axis=1,keepdims=True),1e-8)
            combined = mixed.mean(axis=0)
            scores = signals._dot(index.v, combined, lambda:check_time(deadline))
            shortlist.update(index.ids[i] for i in np.argsort(-scores,kind="stable")[:48])
    else:
        # No embedding calls in the fallback path. Reuse the frozen tokenizer.
        seed_terms = set().union(*(old._terms(old._norm(ctx["turns"][n]["user"])) for n in focus))
        original, linked = [], []
        for number, row in ctx["turns"].items():
            check_time(deadline)
            if number in excluded:
                continue
            words = old._terms(old._norm(row["user"]))
            direct_overlap=len(direct.intersection(words))
            linked_overlap=len(seed_terms.intersection(words))
            if direct_overlap:
                original.append((direct_overlap,linked_overlap,number))
            if linked_overlap>=2:
                linked.append((linked_overlap,direct_overlap,number))
        shortlist.update(row[2] for row in sorted(original,reverse=True)[:48])
        shortlist.update(row[2] for row in sorted(linked,reverse=True)[:48])
    shortlist.update(n for k in ("pool","vector","keyword","summary") for n in ctx.get(k,()))
    shortlist.difference_update(excluded)
    shortlist.update(focus)
    ids = [n for n in sorted(shortlist) if n in ctx["turns"] and text_ok(ctx["turns"][n]["user"])]
    if index is not None:
        ids = [n for n in ids if n in index.owner]
    return ids


def rank(ctx, diagnostic, make_guard, excluded, index, deadline):
    """Produce scored pool and out-of-pool choices, never deliver them directly."""
    old,sig = old_tools()
    q = ctx["question"]
    q_terms = old._terms(old._norm(q))
    if not q_terms or not text_ok(q):
        return [],{"reason":"no_query_terms"}
    shown = set(ctx["delivered"])
    focus = [n for n in diagnostic.get("focus",()) if n in shown and n in ctx["turns"]][:3]
    ids = _scan(ctx,index,focus,q_terms,excluded|shown,deadline)
    if not ids:
        return [],{"reason":"empty_scan"}
    where = {n:i for i,n in enumerate(ids)}
    seeds = [where[n] for n in focus if n in where]
    words = [ctx["turns"][n]["user"] for n in ids]
    doc = sig.Features(words,old._terms)
    witness = set().union(*(old._terms(old._norm(ctx["turns"][n]["user"])) for n in shown))
    missing = q_terms - witness
    check = lambda:check_time(deadline)
    direct = sig.literals(q)
    expansion = doc.expand(seeds,direct,q_terms,check)
    extended = set().union(*(old._terms(old._norm(span)) for _,span in expansion))
    # No session identifier is assumed. Only a contiguous pair that also
    # shares a host-provided session is allowed to contribute context.
    pair = np.arange(len(ids))
    follow = pair.copy()
    for i,(x,y) in enumerate(zip(ids,ids[1:])):
        group = ctx["turns"][x].get("session")
        if y==x+1 and group is not None and group==ctx["turns"][y].get("session"):
            pair[i+1],follow[i]=i,i+1
    ref = SimpleNamespace(features=doc, pair=pair, follow=follow)
    mask = sig.exact(ref,q,seeds,q_terms,check)
    if mask is None:
        return [],{"reason":"ambiguous_identifier"}
    permitted, exact_code = mask
    # Historical exact() suppresses all code-bearing rows when no identifier
    # is present. A focused task pointing to one unique ID can license it.
    shown_text = {" ".join(old._norm(ctx["turns"][n]["user"]).split()) for n in shown}
    decisions = make_guard(ctx,ids).assess(ids)
    blocked = set(decisions["blockers"]) | set(decisions["doubtful"])
    supported = set(decisions["supported"])
    for i,n in enumerate(ids):
        if n in blocked or n in shown or " ".join(old._norm(words[i]).split()) in shown_text:
            permitted[i] = False
    audit = dict(scanned=len(ids), blocked=len(blocked), blocked_ids=sorted(blocked),
                 query_terms=sorted(q_terms), unmet_terms=sorted(missing), expansion=sorted(extended),
                 vector=index is not None, exact_identifier=bool(exact_code))
    if not permitted.any():
        return [],audit
    lexical = doc.lexical(q_terms,check)
    residual = doc.lexical(missing,check)
    if index is not None:
        ref.v = index.v[[index.owner[n] for n in ids]]
        ref.cv = ref.v + .40*ref.v[pair] + .20*ref.v[follow]
        ref.cv /= np.maximum(np.linalg.norm(ref.cv,axis=1,keepdims=True),1e-8)
        primary = sig.original(ref,index.q,q_terms,check)
        secondary = sig.pec(ref,index.q,direct,expansion,seeds,old._terms,check)
        score,_ = sig.bala(ref,primary,secondary,q_terms,permitted)
    else:
        score = lexical + doc.lexical(extended,check)*.25
    result = []
    for pos in np.flatnonzero(permitted):
        check()
        n = ids[pos]
        shared = q_terms.intersection(doc.words[pos])
        gap = shared.intersection(missing)
        clues = extended.intersection(doc.words[pos])
        if not shared and not exact_code and not (clues and n in supported):
            continue
        # Similarity alone cannot overturn unresolved topic identity.
        if n not in supported and not exact_code and len(shared)<2 and not clues:
            continue
        rank_score = (float(score[pos]) + .25*float(residual[pos]) +
                      .10*float(n in supported) + .08*float(n in ctx["partial"]))
        result.append(Option(n,rank_score,tuple(sorted(shared)),tuple(sorted(gap)),tuple(sorted(clues)),
                             bool(exact_code),decisions["reasons"][n]))
    result.sort(key=lambda r:(-r.score,-len(r.gap),-r.number))
    return result[:12],audit
