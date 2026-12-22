"""Ephemeral, single-scope vectors for an ordinary D12P request.

The raw retrieval projection and the exact-form T11 evidence projection have
different input contracts. Each is populated from admitted text at call time.
There is no evaluation-corpus fallback. The caller owns the local encoder.
"""
from __future__ import annotations
from contextlib import contextmanager
from threading import RLock
from time import perf_counter
import numpy as np

from .engine import prepared
from .semantic import attach, _matrix, ENCODER_SHA256
from .permissions import Grant,restrictions,check_unchanged
from d12p_full_date.shared.render import block, digest, encode, require


def identity(ctx):
    return digest(encode(dict(domain=ctx["domain"],base=ctx["base"],now=ctx["now"],
                denied=sorted(ctx["denied"]),
                history=[(n,row["time"],row.get("known_at"),digest(row["user"]))
                         for n,row in ctx["turns"].items()])))


class VectorSession:
    """An in-memory workspace for one owner/time snapshot at a time, without stored text."""
    def __init__(self, provider, *, warmup=False):
        if provider is not None and not callable(provider):
            raise TypeError("expected a local authorized embedding provider")
        self.provider=provider
        self.cache={}
        self.scope=None
        self._lock=RLock()
        self._in_use=False
        self.warmup=warmup
        self.last_domain=None
        self._preload=[]
        self.counters={}

    def clear(self):
        with self._lock:
            if self._in_use:
                raise RuntimeError("active request")
            self.cache.clear()
            self.scope=None
            self.last_domain=None

    def load_texts(self,texts,lane):
        require(self._in_use,"expired vector scope")
        codes=[digest(text) for text in texts]
        missing={code:text for code,text in zip(codes,texts,strict=True) if code not in self.cache}
        if missing:
            start=perf_counter()
            values=_matrix(self.provider(list(missing.values())),len(missing))
            self.cache.update(zip(missing,values,strict=True))
            self.counters[lane+"_encoded"]+=len(missing)
            self.counters["provider_calls"]+=1
            self.counters["encoder_ms"]+=1000*(perf_counter()-start)
        self.counters[lane+"_reuse"]+=len(texts)-len(missing)
        return np.stack([self.cache[h] for h in codes])

    def _history(self,texts):
        if self._preload:
            initial=set(map(digest,texts))
            extra=dict.fromkeys(t for t in self._preload if digest(t) not in initial)
            fresh=sum(digest(t) not in self.cache for t in extra)
            result=self.load_texts([*texts,*extra],"raw")
            self.counters["raw_encoded"]-=fresh
            self.counters["evidence_encoded"]+=fresh
            self.counters["raw_reuse"]-=len(extra)-fresh
            self.counters["evidence_reuse"]+=len(extra)-fresh
            self.counters["prefetched"]=len(extra)
            return result[:len(texts)]
        return self.load_texts(texts,"raw")

    def _authorized_prefetch(self,ctx):
        """Coalesce short inputs and likely evidence with the mandatory raw projection.

        Every admitted user is still projected for search. On long histories the
        second representation is prefetched only for existing retrieval lanes.
        Uncached additions are checked and scored lazily as before.
        """
        from d12p_full_date.evidence import protocol
        from d12p_full_date.evidence_v2.projection import project
        wanted=set(ctx.get("delivered",()))
        if len(ctx["turns"])<=128:
            wanted.update(ctx["turns"])
        else:
            for lane in ("pool","summary","keyword","vector"):
                wanted.update(ctx.get(lane,()))
        texts=[]
        for number in sorted(wanted):
            row=ctx["turns"].get(number)
            if not row or not row["user"].strip():
                continue
            try:
                texts.append(block(row).partition("\n")[2].rstrip("\n"))
            except ValueError:
                continue
        try:
            projected,_=project(ctx)
            _,_,plan=protocol.prepare(projected)
            texts.extend(plan["texts"])
        except (ValueError,KeyError,IndexError,TypeError):
            pass
        return list(dict.fromkeys(texts))

    def _prepare_evidence(self,ctx):
        from d12p_full_date.evidence import protocol
        from d12p_full_date.evidence_v2.projection import project
        check_unchanged(ctx,ctx["denied"])
        require(self._in_use and self.scope==identity(ctx),"evidence request does not match active history")
        if self.provider is None:
            return
        try:
            view,_=project(ctx)
            _,_,plan=protocol.prepare(view)
        except (KeyError, IndexError, TypeError, ValueError):
            self.counters["unsupported_views"]+=1
            return
        raw=plan["texts"]
        require([digest(text) for text in raw]==plan["sha256"],"evidence input hash mismatch")
        self.load_texts(raw,"evidence")
        check_unchanged(ctx,ctx["denied"])

    @contextmanager
    def bind(self,ctx,*,retrieval=True):
        from d12p_full_date.evidence_v2.vector_bank import supplied
        with self._lock:
            if self._in_use:
                raise RuntimeError("nested semantic requests are not permitted")
            try:
                clean=prepared(dict(ctx,semantic=None,_original_grant=Grant(ctx)))
            except (ValueError,TypeError,KeyError,PermissionError):
                self.clear()
                raise
            owner=identity(clean)
            self._preload=(self._authorized_prefetch(clean)
                           if self.provider is not None and retrieval and self.warmup else [])
            if self.scope!=owner:
                if self.last_domain!=clean["domain"]:
                    self.cache.clear()
                else:
                    # Retain exact vectors only if the *new* permission window
                    # independently admits the corresponding source text.
                    allowed={digest(r["user"]) for r in clean["turns"].values() if r["user"].strip()}
                    allowed.update(digest(t) for t in self._preload)
                    self.cache={key:value for key,value in self.cache.items() if key in allowed}
                self.scope=owner
                self.last_domain=clean["domain"]
            self.counters=dict(raw_encoded=0,raw_reuse=0,evidence_encoded=0,evidence_reuse=0,
                               provider_calls=0,unsupported_views=0,external_calls=0,encoder_ms=0.0)
            self._in_use=True
            try:
                provider=self._history if self.provider is not None and retrieval else None
                encoder_id=getattr(self.provider,"encoder_id",None) or ENCODER_SHA256
                scoped=attach(clean,provider=provider,allow_missing=False,encoder_id=encoder_id)
                active_encoder=(scoped.get("semantic_audit") or {}).get("encoder") or encoder_id
                scoped["ensure_evidence_vectors"]=self._prepare_evidence
                with supplied(self.cache,active_encoder):
                    yield scoped
                clean["_original_grant"].check()
                check_unchanged(ctx,clean["denied"])
            except (PermissionError,ValueError,TypeError,KeyError):
                self.cache.clear()
                self.scope=None
                self.last_domain=None
                raise
            finally:
                self.counters["encoder_ms"]=round(self.counters["encoder_ms"],4)
                self.counters["scope_vectors"]=len(self.cache)
                self._preload=[]
                self._in_use=False
