"""Public D12P host. No I/O outside caller-approved model files or input packets."""
from contextlib import contextmanager
from threading import RLock

from .shared.render import (MAX_TOKENS,block,count_tokens,coverage,digest,encode,original,
                            require,restore,timestamp)
from .pipeline.permissions import Grant,check_unchanged,restrictions

RELATED="【相关记忆】\n"
CONTRACT="【作答契约】"
DEFAULT="full_date"
ARMS=("D12P","full","full_date")


def _rows(payload):
    excluded=restrictions(payload,explicit=True)
    if "_original_grant" in payload:
        raise PermissionError("grant objects may not be supplied by the caller")
    grant=Grant(payload)
    domain=payload["domain"]
    now=timestamp(payload["now"])
    base=payload["base"]
    if (type(base) is not int or base<0 or not isinstance(payload.get("question"),str)
            or not payload["question"].strip() or type(payload.get("turns")) is not list):
        raise ValueError("invalid history, cutoff or query")
    turns={}
    last,previous=0,None
    for row in payload["turns"]:
        n=row["id"]
        event=timestamp(row["time"])
        known=timestamp(row.get("known_at",row["time"]))
        require(type(n) is int and last<n<=base and n not in excluded,"invalid or revoked turn")
        require(row.get("domain")==domain and row.get("scope",domain)==domain
                and row.get("allowed") is True and row.get("authorized",True) is True
                and row.get("role","user")=="user" and not any(row.get(key) for key in
                    ("withdrawn","revoked","private","denied","ban","deleted")),
                "unauthorized row")
        require(type(row.get("user")) is str and type(row.get("assistant","")) is str,
                "separate user and assistant content is required")
        require(event<=known<=now and (previous is None or previous<=event),"unavailable timestamp")
        turns[n]=dict(row,assistant=row.get("assistant",""))
        last,previous=n,event
    grant.check()
    return turns,grant,excluded


def _contract(packet):
    contract=packet.get("contract","")
    require(type(contract) is str,"missing contract")
    if contract==CONTRACT:
        contract=""
    elif contract.startswith(CONTRACT+"\n"):
        contract=contract[len(CONTRACT)+1:]
    require(CONTRACT not in contract and "========== daily/" not in contract,"ambiguous contract")
    return "\n\n"+CONTRACT+"\n"+contract


def _budget(packet):
    value=packet.get("limit",MAX_TOKENS)
    require(type(value) is int and 0<=value<=MAX_TOKENS,"host budget out of range")
    return value


def _source_binding(packet,turns):
    rows=[(n,row["source"],row["time"],row.get("known_at"),row.get("session"),digest(row["user"]))
          for n,row in turns.items()]
    return digest(encode([packet["domain"],packet["base"],rows,_contract(packet)]))


def render_baseline(packet):
    """Render the host's selected complete user turns without changing their order."""
    turns,grant,_=_rows(packet)
    selected=packet.get("selected",[])
    require(type(selected) in (tuple,list) and all(type(n) is int and n in turns for n in selected),
            "selection outside the authorized snapshot")
    require(len(selected)==len(set(selected)),"duplicate source selection")
    limit=_budget(packet)
    cap=packet.get("baseline_limit",limit)
    require(type(cap) is int and 0<=cap<=limit,"invalid baseline budget")
    mapping={n:row.get("source") for n,row in turns.items()}
    require(all(type(value) is str and value.strip() for value in mapping.values()),
            "a stable source identifier is required for every visible turn")
    after=_contract(packet)
    require(count_tokens(RELATED+after)<=cap,"contract exceeds the baseline budget")
    accepted,omitted,quotes=[],[],[]
    for n in selected:
        row=turns[n]
        if not row["user"].strip():
            omitted.append(n)
            continue
        rendered=block(row)
        trial=RELATED+"\n\n".join([*quotes,rendered])+after
        if count_tokens(trial)>cap:
            omitted.append(n)
            continue
        accepted.append(n)
        quotes.append(rendered)
    memory=RELATED+"\n\n".join(quotes)+after
    delivered,partial=coverage(memory,turns,packet["base"])
    require(set(delivered)==set(accepted) and not partial,"unverifiable host quotation")
    grant.check()
    return dict(packet,memory=memory,source_map=mapping,accepted=accepted,omitted=omitted,
                delivered=delivered,partial=partial,tokens=count_tokens(memory),
                source_binding=_source_binding(packet,turns))


def _request(packet):
    turns,grant,denied=_rows(packet)
    memory=packet["memory"]
    require(type(memory) is str,"expected original D12P memory")
    require(all(int(m[2]) in turns for m in original()._HEADER.finditer(memory)),
            "unavailable quotation in original memory")
    delivered,partial=coverage(memory,turns,packet["base"])
    if any(field in packet for field in ("source_map","accepted","source_binding")):
        mapping=packet.get("source_map")
        require(isinstance(mapping,dict) and len(mapping)==len(turns) and
                all(mapping.get(n,mapping.get(str(n)))==row.get("source") and row.get("source")
                    for n,row in turns.items()),"mismatched source map")
        accepted=packet.get("accepted")
        require(type(accepted) in (tuple,list) and all(type(n) is int and n in turns for n in accepted)
                and len(accepted)==len(set(accepted)),"invalid host evidence")
        require(packet.get("source_binding")==_source_binding(packet,turns),
                "host scope or source changed")
        rebuilt=RELATED+"\n\n".join(block(turns[n]) for n in accepted)+_contract(packet)
        require(rebuilt==memory and set(accepted)==set(delivered) and not partial,
                "stale host material")
    ctx=dict(key="local",domain=packet["domain"],now=packet["now"],base=packet["base"],
             denied=sorted(denied),turns=turns,memory=memory,question=packet["question"],
             limit=_budget(packet),delivered=delivered,partial=partial,_original_grant=grant)
    for field in ("pool","vector","keyword","summary","summary_groups","nodes","shown",
                  "shown_today","clock_zone","closed_turns"):
        if field in packet:
            ctx[field]=packet[field]
    return ctx


def _original(ctx,requested,reason):
    """An already-authorized packet can be passed back without any model invocation."""
    memory=ctx["memory"]
    try:
        tokens=count_tokens(memory)
    except (FileNotFoundError,ModuleNotFoundError):
        tokens=None
    if tokens is not None:
        require(tokens<=ctx["limit"],"oversize baseline")
    h=digest(memory)
    ctx["_original_grant"].check()
    return dict(release="five4",arm="D12P",memory=memory,added=[],
                audit=dict(reason=reason,requested_arm=requested,enabled=[],modules={},study="",
                           orig_sha=h,new_sha=h,tokens_before=tokens,tokens_after=tokens,edits=[],
                           added_turns=[],selected=[],focus_spans=[],semantic={"status":"disabled"},
                           evidence={},final_evidence={},error="",vector_cost={"provider_calls":0,
                           "raw_encoded":0,"evidence_encoded":0,"external_calls":0}))


def _dependencies():
    try:
        from d12p_vectors.weights import verify_weights
        verify_weights()
    except (ImportError,FileNotFoundError,OSError,PermissionError,RuntimeError,ValueError):
        return "weights_unavailable"
    try:
        import numpy
        count_tokens("")
    except (ImportError,FileNotFoundError,OSError,ValueError):
        return "tokenizer_or_runtime_unavailable"
    return None


def _evaluate(ctx,choice,session):
    from .pipeline.engine import evaluate,FEATURES
    from .calendar_display import full_date
    require(count_tokens(ctx["memory"])<=ctx["limit"],"oversize baseline")
    with session.bind(ctx,retrieval=True) as bound:
        result=evaluate(bound,FEATURES)
        if choice=="full_date":
            result=full_date(bound,result)
    audit=result["audit"]
    audit["vector_cost"]=dict(session.counters)
    ctx["_original_grant"].check()
    text=restore(result["memory"],audit.get("display",{}).get("edits",[]))
    require(restore(text,audit["edits"])==ctx["memory"] and
            audit["orig_sha"]==digest(ctx["memory"]) and
            count_tokens(result["memory"])<=ctx["limit"],"invalid output")
    return dict(release="five4",arm=choice,**result)


@contextmanager
def open_reader(*,provider=None,vector_mode=None,enabled=True):
    """Provide a local per-user encoder, or explicitly select off for the no-vector route."""
    if vector_mode is None:
        vector_mode="provided" if provider is not None else "local"
    require(type(enabled) is bool and vector_mode in ("provided","local","off"),"invalid reader configuration")
    require(provider is None or (vector_mode=="provided" and callable(provider)),"invalid provider")
    active=True
    session=None
    error_type=()
    last_domain=None
    active_sources={}
    lock=RLock()
    def clear():
        nonlocal active_sources,last_domain
        if session is not None:
            session.clear()
        if callable(getattr(provider,"clear",None)):
            provider.clear()
        active_sources={}
        last_domain=None
    def read(packet,arm=DEFAULT):
        nonlocal session,provider,error_type,last_domain,active_sources
        with lock:
            if not active:
                raise RuntimeError("closed session")
            if arm not in ARMS:
                raise ValueError("expected D12P, full, or full_date")
            try:
                ctx=_request(packet)
                if not enabled or arm=="D12P":
                    if session is not None:
                        clear()
                    return _original(ctx,arm,"disabled")
                if session is None:
                    missing=_dependencies()
                    if missing:
                        return _original(ctx,arm,missing)
                    from d12p_vectors import EmbeddingUnavailable,LocalEmbeddings
                    error_type=(EmbeddingUnavailable,)
                    if vector_mode=="local" and provider is None:
                        provider=LocalEmbeddings(scope=ctx["domain"])
                    if vector_mode=="provided" and provider is None:
                        return _original(ctx,arm,"provider_unavailable")
                    from .pipeline.host import VectorSession
                    session=VectorSession(provider,warmup=False)
                sources={n:(row["time"],row.get("source"),digest(row["user"])) for n,row in ctx["turns"].items()}
                if (last_domain is not None and (last_domain!=ctx["domain"] or
                        any(sources.get(n)!=source for n,source in active_sources.items()))):
                    clear()
                if callable(getattr(provider,"bind_scope",None)):
                    provider.bind_scope(ctx["domain"])
                last_domain=ctx["domain"]
                active_sources=sources
                result=_evaluate(ctx,arm,session)
                check_unchanged(packet,ctx["denied"])
                require(packet["memory"]==ctx["memory"],"host memory changed")
                return result
            except error_type:
                clear()
                ctx["_original_grant"].check()
                return _original(ctx,arm,"provider_unavailable")
            except Exception:
                clear()
                raise
    try:
        yield read
    finally:
        with lock:
            active=False
            clear()
            if vector_mode=="local" and provider is not None:
                provider.close()
