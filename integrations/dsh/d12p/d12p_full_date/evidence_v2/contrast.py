"""Candidate-vs-delivery features. No learned content dictionary, API or answer text."""
from __future__ import annotations
from collections import Counter
import math
import re
from d12p_full_date.evidence import api
from d12p_full_date.evidence.features import (content_terms,normalize,DIGIT,TIME,QUANTITY,TEMPORAL,
                               CHANGE,NEGATION,QUESTION,CONNECT)

STATUS = re.compile(r"完成|未办|结束|暂停|取消|已经|待定|确认|生效|安排|计划|改[成到为]|(?:\b(?:done|finish\w*|delay\w*|postpone\w*|confirm\w*|cancel\w*|schedul\w*|complet\w*|update\w*|start\w*|planned|no longer|instead)\b)")
NUMBER = re.compile(r"\d+(?:[.:]\d+)?")
PUNCT = re.compile(r"[^\w]+")
NAMES=("query","distinctive","strong","lexical_density","specific","quantity","time","state",
       "revision","statement","balance","term_pair","repeated","numeric_mention","needed_action",
       "noted_negation")

def _weight(term):
    return .28 if len(term)==1 and not term.isdigit() else 1.

def _keyset(text):
    return [term for _,term in content_terms(text)]

def context(ctx):
    """Never consult route scores, domain names, reference keys, answer text or other packets."""
    visible,visible_texts=api._read(ctx)
    delivered=set(visible)
    # A complete user row in an authorized candidate is comparable even if it was only partly sent.
    candidates=dict.fromkeys(turn for name in ("pool","vector","keyword","summary","partial")
                             for turn in ctx.get(name,()) if turn not in delivered)
    scope=dict(ctx,delivered=list(candidates),partial=[])
    ids,texts=api._read(scope)
    seen=set(normalize(text).strip() for text in visible_texts)
    external={}
    for key,text in zip(ids,texts,strict=True):
        normalized=normalize(text).strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            external[key]=text
    return dict(zip(visible,visible_texts,strict=True)),external

def analyze(question,documents):
    """Derive item scores in the joint packet; reranking does not depend on which row is hidden."""
    q=normalize(question)
    qtokens=tuple(dict.fromkeys(_keyset(q)))
    query=set(qtokens)
    is_quantity=bool(QUANTITY.search(q))
    is_time=bool(TEMPORAL.search(q))
    is_change=bool(CHANGE.search(q))
    is_status=bool(STATUS.search(q))
    sets=[]
    terms=[]
    df=Counter()
    cue_numbers=set(NUMBER.findall(q))
    for key,text in documents.items():
        raw=normalize(text)
        toks=_keyset(raw)
        overlap=query.intersection(toks)
        df.update(overlap)
        terms.append((key,raw,toks,overlap))
    base={t:_weight(t) for t in qtokens}
    idf={t:_weight(t)*(1.+math.log((1+len(terms))/(1+df[t]))) for t in qtokens}
    active={t:weight for t,weight in idf.items() if df[t]>0}
    total=math.fsum(base.values()) or 1.
    total_idf=math.fsum(idf.values()) or 1.
    total_active=math.fsum(active.values()) or 1.
    selected=[]
    for key,raw,toks,hits in terms:
        coverage=math.fsum(base[t] for t in hits)/total
        distinctive=math.fsum(idf[t] for t in hits)/total_idf
        reachable=math.fsum(active[t] for t in hits)/total_active
        density=len(hits)/math.sqrt(max(1,len(query))*max(1,len(toks)))
        repeated=math.log1p(sum(t in query for t in toks))/max(1.,math.log1p(len(toks)))
        named=sum(1 for t in hits if len(t)>1)/max(1,sum(1 for t in query if len(t)>1))
        mention=len(cue_numbers.intersection(NUMBER.findall(raw)))/max(1,len(cue_numbers))
        pair=math.fsum(idf[a]+idf[b] for a,b in zip(qtokens,qtokens[1:]) if a in hits and b in hits)/(2*total_idf)
        strong=.4*coverage+.45*distinctive+.15*density
        number=bool(DIGIT.search(raw))
        dated=bool(TIME.search(raw))
        change=bool(CHANGE.search(raw))
        status=bool(STATUS.search(raw))
        relevant=[number for _ in (1,) if is_quantity]+[dated for _ in (1,) if is_time]+[change for _ in (1,) if is_change]+[status for _ in (1,) if is_status]
        coverage_flags=sum(relevant)/len(relevant) if relevant else 1.
        values=(coverage,distinctive,reachable,density,named,
                strong*number,strong*dated,strong*status,strong*change,strong*(not QUESTION.search(raw)),
                strong*coverage_flags,pair,repeated,mention,strong*any(relevant),strong*bool(NEGATION.search(raw)))
        selected.append((key,hits,values))
    return selected,idf,total_idf,total_active,(is_quantity,is_time,is_change,is_status,bool(CONNECT.search(q)))

def statistics(prepared,visible):
    rows,idf,total_idf,total_active,flags=prepared
    inside=[row for row in rows if row[0] in visible]
    outside=[row for row in rows if row[0] not in visible]
    union=set().union(*(r[1] for r in inside))
    extra=set().union(*(r[1] for r in outside))
    inputs={}
    def weight(tokens):
        return math.fsum(idf[t] for t in tokens)
    def order(group):
        return sorted(group,key=lambda item:item[2][1]+item[2][0],reverse=True)
    for i,name in enumerate(NAMES):
        d1,d2=(sorted((r[2][i] for r in inside),reverse=True)+[0.,0.])[:2]
        e1,e2=(sorted((r[2][i] for r in outside),reverse=True)+[0.,0.])[:2]
        inputs["best_"+name]=d1
        inputs["contrast_"+name]=e1-d1
        inputs["share_"+name]=e1/(e1+d1) if d1+e1 else .5
        inputs["second_"+name]=e1-d2
        inputs["peak_"+name]=e1-e2
    first=order(inside)
    second=order(outside)
    remaining=extra-union
    inputs["present_mass"]=weight(union)/total_idf
    inputs["accessible_unmet"]=weight(remaining)/total_active
    inputs["outside_mass"]=weight(remaining)/total_idf
    inputs["shared_mass"]=weight(union & extra)/total_active
    inputs["inside_only"]=weight(union-extra)/total_active
    inputs["independent_evidence"]=weight(set().union(*(r[1] for r in first[1:])) - (first[0][1] if first else set()))/total_active
    inputs["unseen_max"]=max((weight(r[1]-union)/total_active for r in outside),default=0.)
    inputs["unseen_plus_anchor"]=max((math.sqrt(weight(r[1]-union)*weight(r[1]&union))/total_active for r in outside),default=0.)
    inputs["unseen_top_pair"]=weight(set().union(*(r[1] for r in second[:2]))-union)/total_active
    for name,value in zip(("quantity_request","date_request","change_request","state_request","conjunction"),flags,strict=True):
        inputs[name]=float(value)
    hints=sorted(((weight(r[1]-union)/total_active+.25*r[2][1],r[0]) for r in outside if r[1]),key=lambda pair:-pair[0])
    return inputs,dict(candidate_count=len(outside),visible_count=len(inside),unseen_mass=inputs["accessible_unmet"],
                       supported_query_mass=total_active/total_idf if union or extra else 0.,
                       best_reserve=[key for _,key in hints[:4]])

def features(question,visible,reserve):
    return statistics(analyze(question,{**visible,**reserve}),visible)
