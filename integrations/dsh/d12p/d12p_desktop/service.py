"""Attach a local reader to a single, authenticated ReMe application's search job."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
import os
from pathlib import Path
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from d12p_full_date import count_tokens, open_reader
from .history import capture, project
from .packet import read_packet

_ACTIVE = ContextVar("authorized_desktop_retrieval", default=None)
_INSTALL = Lock()
_LIMIT = 4500
_ENV_STENO_V3 = "REME_STENO_V3"
_SCOPED = ("search_filter","tags","start_date","end_date","_search_scope",
           "tool_context_id","strict_date_filter","min_score","max_search_calls")


def _steno_v3_enabled() -> bool:
    """Return True iff REME_STENO_V3 is explicitly set to '1' (default OFF / '0')."""
    return os.getenv(_ENV_STENO_V3, "0").strip() == "1"


def _capture_native(search):
    """Read the actual approved rankings once. Leave the native call and outputs untouched."""
    core=search._scoped_retrieval
    if getattr(core,"_desktop_reader_capture",False):
        return

    @wraps(core)
    async def scoped(step,query,search_filter,settings,now):
        result=await core(step,query,search_filter,settings,now)
        slot=_ACTIVE.get()
        if (slot is not None and slot["context"] is step.context and
                not search_filter and settings.visibility is None):
            try:
                evidence,vector,keyword,_,_=result
                if slot["query"]!=query or Path(step.workspace_path).resolve()!=slot["root"]:
                    return result
                native_slot = dict(paths={k:row.source["path"] for k,row in evidence.items()},
                                   vector=[r.id for r in vector],keyword=[r.id for r in keyword])
                if _steno_v3_enabled():
                    native_slot["evidence"] = dict(evidence)
                slot["native"] = native_slot
            except (KeyError,TypeError,AttributeError,OSError,ValueError):
                slot.pop("native",None)
        return result

    scoped._desktop_reader_capture=True
    search._scoped_retrieval=scoped


def _render(native, turns, result):
    """Replace internal positions with traceable local citations. Preserve every native byte."""
    by_id={r["id"]:r for r in turns}
    selected=sorted(set(result["accepted"])|set(result["added"]))
    fragments=[]
    included=[]
    for n in selected:
        row=by_id[n]
        if row["user"] in native:
            continue
        if result["source_map"][n]!=row["source"]:
            raise PermissionError("Source binding changed")
        fragments.append(f'[{row["time"]} | 第{n}轮 | {row["path"]}#L{row["line"]}]\n用户：{row["user"]}')
        included.append(n)
    parts=[]
    if fragments:
        parts.append("【相关用户原话】\n"+"\n\n".join(fragments))
    display=result["audit"].get("display",{})
    for edit in display.get("edits",[]):
        if not edit["text"].startswith("【今日事项线索】") or len(display["edits"])!=1:
            raise ValueError("Unexpected presentation")
        for source in display["audit"]["sources"]:
            if source["source"] not in selected:
                raise PermissionError("No eligible source for this date")
            if source.get("detail") and source["detail"]["source"] not in selected:
                raise PermissionError("Unverified date relation")
        parts.append(edit["text"].rstrip("\n"))
    if not parts:
        return native,[],False
    marker="\n\n【作答契约】"
    boundary=native.rfind(marker)
    if boundary<0:
        boundary=len(native)
    addition=("\n\n" if boundary else "")+"\n\n".join(parts)
    candidate=native[:boundary]+addition+native[boundary:]
    if count_tokens(candidate)>_LIMIT:
        return native,[],False
    return candidate,included,bool(display.get("edits"))


class DesktopReader:
    """One instance owns one domain, one authorized embedding cache and one search job."""

    def __init__(self, *, domain, root, authorize, provider, timeout, timezone):
        self.domain=domain
        self.root=root
        self.authorize=authorize
        self.timeout=timeout
        self.timezone=timezone
        self._lock=Lock()
        self._last=None
        self._closed=False
        self._owns=provider is None
        if provider is None:
            from d12p_vectors import LocalEmbeddings
            # One background cold batch may finish after the HTTP deadline. A
            # simultaneous request uses native search and never queues behind it.
            provider=LocalEmbeddings(scope=domain,timeout=max(45,timeout),max_cache=4096)
        self.provider=provider
        self._manager=None
        self._read=None
        self._detach=None
        self.last_status={"status":"ready"}
        self.calls=0

    def _status(self,receipt):
        self.calls+=1
        self.last_status=dict(receipt)
        return receipt

    def _clear(self):
        if self._manager is not None:
            self._manager.__exit__(None,None,None)
        clear=getattr(self.provider,"clear",None)
        if callable(clear):
            clear()
        self._manager=None
        self._read=None
        self._last=None

    def close(self):
        with _INSTALL:
            if self._detach is not None:
                self._detach()
                self._detach=None
        with self._lock:
            if self._closed:
                return
            self._closed=True
            self._clear()
            if self._owns:
                self.provider.close()

    def _enrich_steno_v3(self, slot, native, meta, view, trace, deadline):
        """Thin Steno v3.2.1 path: single <=4,500-tok packet over evidence + Five4 turns with L4 live revocation."""
        from reme.twinwake.steno_v3 import PipelineProfile
        from reme.twinwake.steno_v3.l4_renderer import count_tokens as steno_count_tokens
        from reme.twinwake.steno_v3.reme_adapter import (
            run_reme_multi_with_steno_v3,
            run_reme_with_steno_v3,
        )

        before = steno_count_tokens(native)
        evidence_map = trace.get("evidence") or {}
        ext_scores: dict[str, float] = {}
        rank_pool = list(
            dict.fromkeys(
                [
                    *(meta.get("selected_source_ids") or ()),
                    *(meta.get("candidate_source_ids") or ()),
                    *(trace.get("vector") or ()),
                    *(trace.get("keyword") or ()),
                ]
            )
        )
        n_pool = len(rank_pool)
        for idx, cid in enumerate(rank_pool):
            if cid in evidence_map:
                ext_scores[cid] = float(n_pool - idx)

        def _live_auth(_root_id: str, _path: str, _source_version: str) -> bool:
            try:
                view.check(self.authorize)
                return True
            except Exception:
                return False

        profile = PipelineProfile(total_budget=_LIMIT)
        raw_queries = slot.get("queries")
        active_queries = (
            [q.strip() for q in raw_queries if isinstance(q, str) and q.strip()]
            if isinstance(raw_queries, (list, tuple))
            else []
        )
        view.check(self.authorize)
        if len(active_queries) >= 2:
            n_q = len(active_queries)
            res = run_reme_multi_with_steno_v3(
                queries=active_queries,
                evidence_map=evidence_map,
                original_query=slot["query"],
                five4_turns=view.turns,
                now=slot["now"],
                domain=self.domain,
                live_auth_checker=_live_auth,
                profile=profile,
                external_rank_scores_list=[ext_scores] * n_q if ext_scores else None,
            )
        else:
            res = run_reme_with_steno_v3(
                query=active_queries[0] if len(active_queries) == 1 else slot["query"],
                evidence_map=evidence_map,
                five4_turns=view.turns,
                now=slot["now"],
                domain=self.domain,
                live_auth_checker=_live_auth,
                profile=profile,
                external_rank_scores=ext_scores or None,
            )

        view.check(self.authorize)
        if monotonic() >= deadline:
            return native, {"status": "deadline", "engine": "steno_v3"}
        if not res.commit_ok or steno_count_tokens(res.text) > _LIMIT:
            return native, {
                "status": "original_retained",
                "engine": "steno_v3",
                "commit_ok": False,
                "fallback": res.commit_reject_reason or "commit_rejected",
            }
        receipt = dict(
            status="applied" if res.text != native else "unchanged",
            engine="steno_v3",
            arm="steno_v3",
            multi_query=len(active_queries) >= 2,
            commit_ok=True,
            sources=len(view.turns),
            l0_admitted=res.trace.l0_admitted,
            l0_rejected=len(res.trace.l0_rejected),
            delivered_spans=len(res.trace.delivered_spans),
            tokens_before=before,
            tokens_after=res.final_tokens,
        )
        return res.text, receipt

    def enrich(self, slot, native, meta, deadline):
        if not self._lock.acquire(blocking=False):
            return native,{"status":"busy"}
        try:
            if self._closed or monotonic()>=deadline:
                return native,{"status":"disabled"}
            trace=slot["native"]
            view=capture(self.root,self.domain,trace["paths"].values(),
                         slot["now"],self.authorize)
            key=view.fingerprint()
            if self._last and any(key.get(k)!=v for k,v in self._last.items()):
                self._clear()
            self._last=key
            if not view.turns:
                return native,{"status":"no_authorized_originals"}
            if _steno_v3_enabled():
                return self._enrich_steno_v3(slot, native, meta, view, trace, deadline)
            before=count_tokens(native)
            budget=_LIMIT-before
            if budget<100:
                return native,{"status":"budget_full"}
            ranks=project(view,slot["query"],trace["paths"],meta["candidate_source_ids"],
                          meta["selected_source_ids"],trace["vector"],trace["keyword"])
            packet=dict(domain=self.domain,authorized=True,denied=[],
                        turns=view.turns,base=len(view.turns),now=slot["now"].isoformat(),
                        question=slot["query"],limit=budget,baseline_limit=budget,**ranks)
            if self._read is None:
                self._manager=open_reader(vector_mode="provided",provider=self.provider)
                self._read=self._manager.__enter__()
            view.check(self.authorize)
            result=read_packet(packet,self._read)
            if result["arm"]!="full_date":
                view.check(self.authorize)
                return native,{"status":"original_retained","arm":result["arm"],
                               "fallback":result["audit"].get("reason","unavailable")}
            result_text,included,date=_render(native,view.turns,result)
            view.check(self.authorize)
            if monotonic()>=deadline:
                return native,{"status":"deadline"}
            receipt=dict(status="applied" if result_text!=native else "unchanged",arm=result["arm"],
                         sources=len(view.turns),native_pool=len(ranks["pool"]),
                         vector=len(ranks["vector"]),keyword=len(ranks["keyword"]),
                         summaries=result["upstream_audit"]["records"],
                         ancestral=len(result["upstream_audit"]["added_turns"]),
                         added=len(result["added"]),presented=len(included),calendar=date,
                         semantic=result["audit"].get("semantic",{}).get("status","off"),
                         risk_model=result["audit"].get("requested_model",""),
                         evidence=bool(result["audit"].get("evidence")),
                         tokens_before=before,tokens_after=count_tokens(result_text))
            return result_text,receipt
        except Exception:
            self._clear()
            raise
        finally:
            self._lock.release()


def install_reader(app, *, domain, memory_root, authorize, provider, timeout):
    """Install after app construction and before starting its request loop."""
    if not isinstance(domain,str) or not domain.strip() or not callable(authorize):
        raise ValueError("Specify a trusted host domain and message authorization callback")
    if type(timeout) not in (int,float) or not 0<timeout<=60:
        raise ValueError("Invalid reader timeout")
    from reme.twinwake import search
    root=Path(memory_root)
    config=app.context.app_config
    if (not root.is_absolute() or root.resolve(strict=True)!=root or
            Path(config.workspace_dir).resolve()!=root):
        raise PermissionError("Host workspace mismatch")
    tz=ZoneInfo(config.timezone)
    job=app.context.jobs["search"]
    with _INSTALL:
        native=job._run_steps
        if getattr(native,"_d12p_owner",None) is not None:
            raise RuntimeError("Search job already has an attached reader")
        reader=DesktopReader(domain=domain,root=root,authorize=authorize,provider=provider,
                             timeout=timeout,timezone=tz)
        _capture_native(search)

        @wraps(native)
        async def run(context):
            question=context.get("query")
            if (type(question) is not str or not question.strip() or
                    any(context.get(key) for key in _SCOPED)):
                return await native(context)
            started=monotonic()
            slot=dict(context=context,query=question.strip(),now=datetime.now(tz),root=root)
            if _steno_v3_enabled():
                raw_queries=context.get("queries")
                if isinstance(raw_queries,(list,tuple)):
                    slot["queries"]=list(raw_queries)
            token=_ACTIVE.set(slot)
            try:
                response=await native(context)
            finally:
                _ACTIVE.reset(token)
            if not response.success or not isinstance(response.answer,str):
                return response
            meta=response.metadata.get("twinwake")
            if "native" not in slot or not meta:
                response.metadata["d12p"]=reader._status({"status":"no_scoped_snapshot"})
                return response
            # Respect the existing native context first. Add only a verified, reversible suffix.
            available=min(timeout,9.0-(monotonic()-started))
            if available<=0:
                response.metadata["d12p"]=reader._status({"status":"deadline"})
                return response
            deadline=monotonic()+available
            try:
                answer,receipt=await asyncio.wait_for(
                    asyncio.to_thread(reader.enrich,slot,response.answer,meta,deadline),timeout=available)
                if context.stop_event is not None and context.stop_event.is_set():
                    return response
                response.answer=answer
                if receipt["status"]=="applied":
                    response.metadata.pop("empty_result",None)
                    response.metadata.setdefault("assembly",{})["tokens"]=receipt["tokens_after"]
            except asyncio.TimeoutError:
                receipt={"status":"deadline"}
            except Exception as exc:
                receipt={"status":"original_retained","error":type(exc).__name__}
            response.metadata["d12p"]=reader._status(receipt)
            return response

        run._d12p_owner=reader
        def detach():
            if job._run_steps is run:
                job._run_steps=native
        reader._detach=detach
        job._run_steps=run
        return reader
