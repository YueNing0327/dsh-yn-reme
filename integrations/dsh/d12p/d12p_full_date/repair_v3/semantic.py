"""Generic native semantic re-query. Accept only the host's verified current snapshot.

All calls operate on the complete visible user utterances of one history.
No data files, database, generator or embedding callbacks are accessed here.
"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np

from d12p_full_date.shared.render import require
from d12p_full_date.repair_v2.rank import signature


def check_scope(ctx):
    """Reject revoked host tickets before using any detector or semantic resource."""
    if (ctx.get("authorized",True) is not True or ctx.get("allowed",True) is not True or
            ctx.get("revoked",False) is not False or ctx.get("deleted",False) is not False):
        raise PermissionError("authorization no longer active")
    for field in ("withdrawn","denied"):
        removed=ctx.get(field,())
        if removed is False or removed is None:
            continue
        if (not isinstance(removed,(set,list,tuple,frozenset)) or
                any(type(i) is not int or i in ctx["turns"] for i in removed)):
            raise PermissionError("revoked source in current snapshot")
    if any(row.get("authorized",True) is not True for row in ctx["turns"].values()):
        raise PermissionError("unauthorized row")


@dataclass(frozen=True)
class View:
    ids: tuple
    owner: dict
    q: np.ndarray
    v: np.ndarray
    similarity: np.ndarray
    delivered: frozenset
    excluded: frozenset
    source_digest: str

    def scores(self, anchors=()):
        """Score every authorized row, including documents absent from all other lanes."""
        chosen=list(dict.fromkeys(anchors))
        require(all(type(t) is int and t in self.owner and t in self.delivered for t in chosen),
                "unconfirmed semantic anchor")
        if not chosen:
            return self.similarity,self.similarity,self.similarity
        # As in the December PEC experiment, preserve the question in every
        # anchored query. Also score the anchor itself to find unnamed follow-ups.
        support=self.v[[self.owner[k] for k in chosen[:3]]]
        mixed=.74*self.q+.26*support
        mixed/=np.maximum(np.linalg.norm(mixed,axis=1,keepdims=True),1e-8)
        anchored=np.max(np.einsum("ij,kj->ik",self.v,mixed,optimize=False),axis=1)
        association=np.max(np.einsum("ij,kj->ik",self.v,support,optimize=False),axis=1)
        return .5*(self.similarity+anchored),anchored,association

    def search(self, anchors=(), exclude=(), limit=12):
        require(type(limit) is int and 0<limit<=96,"invalid semantic shortlist")
        omitted=self.excluded|frozenset(exclude)|self.delivered
        score,anchored,association=self.scores(anchors)
        ids=[i for i,n in enumerate(self.ids) if n not in omitted]
        # Independent proposals from question and association routes. Reciprocal
        # rank suppresses ties between unrelated absolute scales.
        answer=sorted(ids,key=lambda i:(-float(score[i]),self.ids[i]))
        candidates=set(answer[:limit])
        votes={i:1/(rank+1) for rank,i in enumerate(answer[:limit])}
        if anchors:
            neighbours=sorted(ids,key=lambda i:(-float(association[i]),self.ids[i]))
            for rank,i in enumerate(neighbours[:limit]):
                candidates.add(i)
                votes[i]=votes.get(i,0.)+1/(rank+1)
        order=sorted(candidates,key=lambda i:(-votes[i],-float(score[i]),self.ids[i]))
        return [dict(turn=self.ids[i], score=float(score[i]), direct=float(self.similarity[i]),
                     anchored=float(anchored[i]), association=float(association[i]),
                     reciprocal_rank=float(votes[i])) for i in order[:limit]]


def get(ctx):
    """Return a request-local view or None if no approved projection was supplied."""
    check_scope(ctx)
    source=ctx.get("semantic")
    if source is None:
        return None
    require(hasattr(source,"verify") and callable(source.verify),"unbound semantic view")
    source.verify(ctx)
    # verify() binds bytes; these metadata checks also reject revoked or
    # wrong-role rows even if the underlying utterance bytes did not change.
    signature(ctx)
    ids=tuple(source["turns"])
    rows=source["turns"]
    require(all(n in ctx["turns"] and ctx["turns"][n]["user"].strip() for n in ids),
            "non-user source in semantic view")
    if not ids:
        return None
    q=source["query"]
    v=np.stack([rows[n] for n in ids])
    v.setflags(write=False)
    cosine=np.einsum("ij,j->i",v,q,optimize=False)
    cosine.setflags(write=False)
    owner={n:i for i,n in enumerate(ids)}
    excluded=frozenset(ctx.get("denied",()))|frozenset(ctx.get("clock_blocked",()))
    valid=frozenset(n for n in ctx["delivered"] if n in owner and n not in ctx["partial"]
                    and n not in excluded)
    return View(ids,owner,q,v,cosine,valid,excluded,source["source_digest"])


def search(ctx, anchors=(), exclude=(), limit=12):
    """Public shared retrieval API. Adequacy decisions are always the caller's."""
    view=get(ctx)
    return view.search(anchors,exclude,limit) if view is not None else []
