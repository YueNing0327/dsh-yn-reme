"""Fresh-authorized-history vector transport for D12P. The embedder is supplied by the host.

No user content is sent to another process. Reuse keys are exact UTF-8 text SHA-256.
The entire view is additionally sealed to the question, time, visible IDs and domain.
"""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from time import perf_counter
import json

import numpy as np

from d12p_full_date.shared.render import encode, digest, require, pinned, timestamp
from .permissions import Grant,restrictions,check_unchanged

ENCODER_SHA256 = "2b0cf8f17b4c723c27303015383c27ec4bf2d8314bb677d05e920dd70bb0f16b"
WIDTH = 1024


def _inputs(ctx, *, encoder=ENCODER_SHA256):
    excluded=restrictions(ctx)
    question = ctx["question"]
    require(type(question) is str and question.strip(), "empty semantic query")
    admitted = [(number, row) for number, row in sorted(ctx["turns"].items()) if row["user"].strip()]
    now=timestamp(ctx["now"])
    require(all(type(n) is int and type(r["id"]) is int and n==r["id"] and 0<n<=ctx["base"]
                and n not in excluded and r.get("role","user")=="user"
                and r.get("domain",ctx["domain"])==ctx["domain"] and r.get("scope",ctx["domain"])==ctx["domain"]
                and r.get("allowed",True) is True and r.get("authorized",True) is True
                and r.get("user_index",0) is not None
                and not any(r.get(k) for k in ("revoked","denied","withdrawn","private","ban","deleted"))
                and timestamp(r["time"])<=timestamp(r.get("known_at") or r["time"])<=now
                for n,r in admitted),"inadmissible role, time, or authority")
    clauses = [question, *(row["user"] for _,row in admitted)]
    distinct = list(dict.fromkeys(clauses))
    positions = {text: i for i, text in enumerate(distinct)}
    turn_index = [(number,positions[row["user"]]) for number,row in admitted]
    binding = digest(encode(dict(model=encoder, domain=ctx["domain"], now=ctx["now"],
                         base=ctx["base"], denied=sorted(ctx["denied"]), question=digest(question),
                         users=[(number, row["time"], row.get("known_at"), digest(row["user"]))
                                for number,row in admitted])))
    return distinct, turn_index, binding


def _matrix(value, count, width=None):
    matrix = np.asarray(value)
    require(matrix.ndim==2 and matrix.shape[0]==count and matrix.shape[1]>0
            and (width is None or matrix.shape[1]==width)
            and matrix.dtype.kind=="f" and matrix.dtype.itemsize in (4,8),
            "incorrect embedding shape or type")
    eff_width = int(matrix.shape[1])
    require(np.isfinite(matrix).all(),"nonfinite embeddings")
    normalized = np.array(matrix,dtype="<f4",order="C",copy=True)
    sizes = np.linalg.norm(normalized,axis=1,keepdims=True)
    require(np.max(np.abs(sizes-1))<0.005,"nonunit embeddings")
    normalized /= sizes
    return np.frombuffer(normalized.tobytes(),dtype="<f4").reshape((count,eff_width))


class BoundView(dict):
    """One read-only projection with no project-wide search cache."""
    def __init__(self, matrix, turn_index, binding, *, encoder=ENCODER_SHA256):
        self.matrix = matrix
        self.width = int(matrix.shape[1])
        self.encoder = encoder
        self.lookup = tuple(turn_index)
        query=matrix[0]
        similarities=np.einsum("ij,j->i",matrix,query,optimize=False)
        vectors={n:matrix[index] for n,index in turn_index}
        scores={n: max(-1.,min(1.,float(similarities[index]))) for n,index in turn_index}
        order=sorted(vectors,key=lambda n:(-scores[n],n))
        self.digest=digest(matrix.tobytes())
        self.reference=(binding,tuple(order),tuple(scores.items()),self.digest)
        super().__init__(query=query, turns=vectors, scores=scores, order=order,
                         source_digest=binding, encoder=encoder, vectors_digest=self.digest)

    def verify(self,ctx):
        texts,indices,binding=_inputs(ctx, encoder=self.encoder)
        require(binding==self["source_digest"] and tuple(indices)==self.lookup
                and self["encoder"]==self.encoder, "semantic scope changed")
        require(len(texts)==len(self.matrix) and not self.matrix.flags.writeable
                and self["query"].shape==(self.width,) and self["query"].ctypes.data==self.matrix[0].ctypes.data
                and self["query"].strides==self.matrix[0].strides
                and tuple(self["turns"])==tuple(n for n,_ in indices), "semantic source changed")
        require(all(self["turns"][n].shape==(self.width,) and
                    self["turns"][n].ctypes.data==self.matrix[index].ctypes.data
                    and self["turns"][n].strides==self.matrix[index].strides for n,index in indices),
                "semantic row substitution")
        require((binding,tuple(self["order"]),tuple(self["scores"].items()),self["vectors_digest"])
                == self.reference and self.digest==digest(self.matrix.tobytes()),"semantic projection changed")


def check(ctx):
    view=ctx.get("semantic")
    if view is not None:
        require(type(view) is BoundView,"use semantic.attach with a verified provider")
        view.verify(ctx)
        audit=ctx.get("semantic_audit",{})
        require(audit.get("status")=="ready" and audit.get("source_digest")==view["source_digest"]
                and audit.get("vectors_digest")==view["vectors_digest"],"unbound semantic audit")


def attach(ctx, provider=None, *, allow_missing=True, encoder_id=None):
    """Return an authenticated semantic view, or a clearly recorded no-vector fallback.

    Provider consumes exact original question and speaker-separated user texts in
    first-occurrence order. It must be a trusted local embedder for this scope.
    No provider implicitly opens a task-specific database.
    """
    from .engine import prepared
    started=perf_counter()
    clean=prepared(dict(ctx,semantic=None,_original_grant=Grant(ctx)))
    encoder=encoder_id or getattr(provider,"encoder_id",None) or ENCODER_SHA256
    texts,indices,binding=_inputs(clean, encoder=encoder)
    view=None
    state={"source_digest":binding,"encoder":encoder,"turns":len(indices),
           "distinct_texts":len(texts),"external_calls":0}
    if provider is None:
        state["status"]="disabled"
    elif not indices:
        state["status"]="empty"
    else:
        require(callable(provider),"embedding provider must be callable")
        try:
            values=provider(texts)
            clean["_original_grant"].check()
        except LookupError:
            if not allow_missing:
                raise
            state["status"]="missing_text"
        else:
            resolved_encoder=encoder_id or getattr(provider,"encoder_id",None) or encoder
            if resolved_encoder!=encoder:
                encoder=resolved_encoder
                texts,indices,binding=_inputs(clean, encoder=encoder)
                state["source_digest"]=binding
                state["encoder"]=encoder
            vectors=_matrix(values,len(texts))
            view=BoundView(vectors,indices,binding,encoder=encoder)
            state.update(status="ready",vectors_digest=view.digest)
    state["elapsed_ms"]=round((perf_counter()-started)*1000,4)
    clean["_original_grant"].check()
    check_unchanged(ctx,clean["denied"])
    return dict(clean,semantic=view,semantic_audit=state)
