"""Time-scoped whole-history recall and incremental coverage signals, independent of archive labels."""
from __future__ import annotations
import re
import math
from collections import Counter
from datetime import datetime
from heapq import nlargest
from d12p_full_date.evidence import api
from d12p_full_date.evidence.features import normalize,content_terms,DIGIT,QUANTITY,TEMPORAL,TIME,CHANGE,CONNECT,NEGATION,QUESTION
from d12p_full_date.evidence_v2.contrast import STATUS
from d12p_full_date.evidence_v3.semantics import array

def permitted(ctx,n):
    record=ctx["turns"].get(n)
    if type(n) is not int or not record or n>ctx["base"] or record.get("id")!=n:
        return False
    if record.get("domain",ctx["domain"])!=ctx["domain"] or record.get("allowed") is False:
        return False
    if any(record.get(k) for k in ("denied","withdrawn","revoked")):
        return False
    stamp=api._date(record.get("time"))
    now=api._date(ctx["now"])
    return bool(stamp and now and stamp<=now and record["user"].strip())

def tokens(raw):
    return frozenset(t for _,t in content_terms(normalize(raw)))

def profile(text):
    raw=normalize(text)
    return (bool(DIGIT.search(raw)),bool(TIME.search(raw)),bool(CHANGE.search(raw)),
            bool(STATUS.search(raw)),bool(NEGATION.search(raw)),bool(QUESTION.search(raw)))

def query_profile(text):
    raw=normalize(text)
    return (bool(QUANTITY.search(raw) or DIGIT.search(raw)),bool(TEMPORAL.search(raw) or TIME.search(raw)),
            bool(CHANGE.search(raw)),bool(STATUS.search(raw)),bool(NEGATION.search(raw)),bool(CONNECT.search(raw)))

def build_universe(ctx,delivered=None,excluded=()):
    """Enumerate the whole admitted raw vector ranking before any further pruning."""
    sem=ctx.get("semantic")
    if sem is None or not sem.get("turns"):
        return None
    barred=set(ctx.get("denied",()))|set(ctx.get("clock_blocked",()))|set(excluded)
    original=dict.fromkeys(ctx["delivered"] if delivered is None else delivered)
    shown={i for i in original if i not in barred and permitted(ctx,i)}
    if not shown.issubset(sem["turns"]):
        return None
    scores=sem["scores"]
    order=sem["order"]
    # Native lanes are used to locate candidates, not to leak what was selected.
    native=set()
    for route in ("pool","vector","keyword","summary","partial"):
        native.update(ctx.get(route,()))
    linked=set()
    for node in ctx.get("nodes",()):
        if node.get("domain",ctx["domain"])==ctx["domain"] and shown.intersection(node["source_ids"]):
            linked.update(node["source_ids"])
    frontier=set()
    for i in shown:
        frontier.update((i-2,i-1,i+1,i+2))
    ranked=[]
    for i in order:
        if i in barred or i in shown or i not in scores or i not in sem["turns"]:
            continue
        if len(ranked)<40 or i in native or i in frontier or i in linked:
            if permitted(ctx,i):
                ranked.append(i)
    # IDs are never a predictor. Pick by semantic score after checking authorization.
    return sorted(shown),list(dict.fromkeys(ranked)),len(order)

def extract(ctx,visible=None,excluded=(),memo=None):
    universe=build_universe(ctx,visible,excluded)
    if not universe:
        return None
    present,candidates,scanned=universe
    if not present or not candidates:
        return None
    sem=ctx["semantic"]
    rows=ctx["turns"]
    scores=sem["scores"]
    query=ctx["question"]
    memo={} if memo is None else memo
    def description(i):
        if i not in memo:
            text=rows[i]["user"]
            memo[i]=(tokens(text),profile(text),datetime.fromisoformat(rows[i]["time"]).timestamp())
        return memo[i]
    import numpy as np
    all_ids=present+candidates
    descriptions=[description(i) for i in all_ids]
    qset=tokens(query)
    classes=query_profile(query)
    overlapping=[words&qset for words,_,_ in descriptions]
    df=Counter(t for hit in overlapping for t in hit)
    weights={term:(.23 if len(term)==1 and not term.isdigit() else 1.)*
             (1.+math.log((len(all_ids)+1)/(df[term]+1))) for term in qset}
    mass=math.fsum(weights.values()) or 1.
    def fraction(words):
        return math.fsum(weights[token] for token in words)/mass
    k=len(present)
    exposed=set().union(*overlapping[:k])
    exposed_mass=fraction(exposed)
    query_overlap=[fraction(terms) for terms in overlapping]
    lexical_max=max(query_overlap[:k])
    disjoint=[]
    for j in range(k):
        ss=overlapping[j]
        disjoint.append(fraction({t for t in ss if sum(t in h for h in overlapping[:k])==1}))
    # Query support is measured both before and after accounting for visible directions.
    q=array(sem["query"])
    matrix=array([sem["turns"][i] for i in all_ids],len(all_ids))
    shown=matrix[:k]
    hidden=matrix[k:]
    cos=np.einsum("ij,j->i",matrix,q)
    head=np.sort(cos[:k])[::-1]
    strong=float(head[0])
    second=float(head[1] if k>=2 else head[0])
    midpoint=float(np.median(cos))
    scale=max(.06,float(np.quantile(cos,.85))-midpoint)
    nearest=np.einsum("ij,kj->ik",hidden,shown)
    gram=np.einsum("ij,kj->ik",shown,shown)
    # Use a small ridge term to stabilize repeated paraphrases.
    multipliers=np.linalg.solve(gram+.2*np.eye(k),cos[:k])
    residual=cos[k:]-nearest@multipliers
    supported=float(cos[:k]@multipliers)
    # Visible sources with a high query affinity support bridges between related utterances.
    priority=np.asarray([max(query_overlap[j],min(1.,max(.0,(float(cos[j])-midpoint)/scale))) for j in range(k)])
    nucleus=sorted(range(k),key=lambda j:-(query_overlap[j]+float(cos[j])))[:4]
    recognized=set().union(*(overlapping[j] for j in nucleus))
    anchor_support=[any(descriptions[j][1][field] for j in nucleus) for field in range(5)]
    dates=[descriptions[j][2] for j in nucleus]
    strongest_date=dates[0]
    lexical_bound=max(query_overlap)
    semantic_bound=float(max(cos))
    values=[]
    fields=("quantity","time","change","state","polarity","multi")
    for i,n in enumerate(candidates):
        slot=k+i
        text=rows[n]["user"]
        terms,flags,stamp=descriptions[slot]
        similarity=float(cos[slot])
        lexical=query_overlap[slot]
        new=fraction(overlapping[slot]-exposed)
        marginal=fraction(overlapping[slot]-recognized)
        adjacent=float(max(nearest[i]))
        bridge=float(max(nearest[i]*priority))
        span=min(abs(stamp-t) for t in dates)/86400.
        new_signed=math.copysign(math.log1p(abs(stamp-strongest_date)/86400.),stamp-strongest_date)
        term_bridge=0.
        opposed=0.
        fresh=0.
        complement=0.
        for anchor in nucleus:
            known,polarity,when=descriptions[anchor]
            additional=(terms&known)-qset
            weighted=sum(1. if len(t)>1 else .15 for t in additional)
            term_bridge=max(term_bridge,(weighted/(2.+weighted))*max(.05,float(priority[anchor])))
            opposed=max(opposed,float(nearest[i,anchor])*(flags[4]!=polarity[4]))
            complement=max(complement,new*query_overlap[anchor])
            fresh=max(fresh,float(nearest[i,anchor])*(stamp>when)*(flags[2] or flags[3]))
        row=dict(known_mass=exposed_mass,known_peak=lexical_max,known_focus=fraction(recognized),
                 known_composite=exposed_mass-lexical_max,known_independent=max(disjoint),
                 visible_sem=strong,visible_second=second,known_separation=strong-second,known_fit=supported,
                 known_semantic_deficit=semantic_bound-strong,known_lexical_deficit=lexical_bound-lexical_max,
                 direct=similarity,overlap=lexical,relative_semantic=similarity-strong,relative_lexical=lexical-lexical_max,
                 residual=float(residual[i]),semantic_rank_gap=semantic_bound-similarity,
                 gain=new,focus_gain=marginal,relative_gain=new/max(.1,1-exposed_mass),new_fact=new*max(.0,similarity),
                 complement=complement,near=adjacent,near_priority=bridge,query_bridge=term_bridge,
                 affinity=bridge*similarity,unique_relation=term_bridge*max(0.,1.-lexical),
                 conflict=opposed,evolution=fresh,days=math.log1p(span),time_direction=new_signed,
                 unseen_tag_overlap=(len(overlapping[slot])/max(1,len(qset))),primary_new=lexical*new,
                 excess_overlap=lexical-new,source_density=len(overlapping[slot])/math.sqrt(max(1,len(terms))*max(1,len(qset))),
                 continuity=1./(1.+span),dispersion=math.log1p((max(dates)-min(dates))/86400.))
        for j,field in enumerate(fields):
            if j<5:
                row["has_"+field]=float(flags[j])
                row["missing_"+field]=float(classes[j] and not anchor_support[j])
                row["gained_"+field]=float(classes[j] and flags[j] and not anchor_support[j])
                row["reinforce_"+field]=float(classes[j] and flags[j])*max(.0,similarity)
            else:
                row["statement"]=float(not flags[5])
                row["compound_query"]=float(classes[5])
        values.append((n,row))
    return values,dict(scanned=scanned,present=k,shortlisted=len(candidates),matched_terms=exposed_mass)
