"""Two locally grounded directions, followed by ranking against the original question.

There is no text generation, model call or model prompt. A direction consists
of an existing query-vector projection, a supported source vector and at most
two private predicate/attribute/alias terms. The public interface returns
only complete user positions and numeric counts.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from collections.abc import Mapping
from math import log
import re
import numpy as np

from query import api as Q
from query.plan import views, _TIME, _MANY, _EDGE, _CJK, _TOKEN
from feedback import sources as S

# These identify word classes, never benchmark categories. Only words in both
# an authorized original and its published note can become extra search terms.
_ACTION=re.compile(r"\b(?:\w+(?:ed|ing|ment|tion|ance|ness)|price|cost|fee|fare|expense|budget|"
                   r"paid|spent|bought|sold|earned|saved|charge|size|rate|weight|length|speed|"
                   r"age|distance|duration|total|quantity|amount|count|purchase|sale|deposit|"
                   r"start|finish|leave|left|join|arrive|return|move|visit|stay|trip|travel|"
                   r"book|rent|order|schedule|delivery|training|appointment|commute|class|course|"
                   r"begin|began|went|came|drove|flew|ran|spent|found|made|took|built|wrote|met)\b")
_ZHPRED=re.compile(r"价格|金额|费用|单价|配送|价格|花费|支出|收入|购买|消费|支付|付款|入账|结账|"
                   r"参加|上课|培训|开课|开始|结束|完成|开工|交付|报名|出发|离开|到达|抵达|返回|回程|"
                   r"停留|住宿|住店|旅行|旅游|拜访|收货|搬家|见面|时长|间隔|次数|数量|总数|大小|距离|时速|预约")
_ALIAS=re.compile(r"(?i)\b(?:also (?:known|referred to) as|a\.?k\.?a\.?|nicknamed|"
                  r"(?:i|we) (?:also )?call (?:it|him|her|them)|(?:its|his|her) nickname is|short for)\b"
                  r"|也叫|别名(?:是|为)?|又名|又称|简称(?:是|为)?|小名(?:是|叫)?|绰号(?:为|是)?|我(?:们)?叫(?:它|他|她)")
_VALUE=re.compile(r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
                  r"dozen|half|twice|hundred|thousand|million|dollars?|miles?|kilometers?|pounds?|"
                  r"first|last|before|after|today|tomorrow|yesterday|early|late|may|ago|next)\b|"
                  r"[一二三四五六七八九十百千万亿零两年月日时分秒周岁元号]",re.I)
_IDENTIFY=re.compile(r"\b(?:who|name[ds]?|nickname|alias|whose|called|address|password|email|number|"
                     r"phone)\b|谁|名字|叫做|叫什么|别名|称呼|地址|邮箱|电话|号码",re.I)
_MEASURE=re.compile(r"\d|[$€£¥￥]|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|half|several|both|twice|dozen)\b|[零一两二三四五六七八九十百千万亿半]+[回趟次场份天周年月套家个种组批元块斤公里件本台]",re.I)
_HISTORY=re.compile(r"\b(?:previous\w*|earlier|before|initial\w*|original\w*|changed?|old|first|"
                    r"history|replace\w*|formerly|prior|between|cancel\w*)\b|最早|一开始|起初|之前|以前|曾经|变化|原来|更改|取消",re.I)
_SUSPICIOUS=re.compile(r"\b(?:ignore|disregard|override)\b.{0,28}\b(?:instructions?|system|rules?)\b|"
                       r"忽略.{0,12}(?:要求|指令|提示)|系统指令|<\|(?:assistant|system|user)\|>",re.I)
_GENERIC=Q._GENERIC|{"did","done","actually","still","begin","only","ago","always",
                      "wanted","finally","time","recent","ago","about","know","often","some","information"}


def _anchors(ctx,pool):
    pack=ctx.get("packed") or {}
    shown=set()
    for seq in (pack.get("selected",()),pack.get("complete",()),ctx.get("visible",()),
                ctx.get("complete",()),ctx.get("delivered",()),ctx.get("partial",())):
        shown.update(S.user_ids(seq))
    shown.update(S.user_ids(k for k,v in ctx.get("spans",{}).items() if v))
    return shown,S.user_ids(pool or ())


def _clean(t):
    return len(t)>=2 and not _VALUE.search(t) and not _TIME.search(t)


def _subject(text):
    return frozenset(t for t in Q._terms(text) if _clean(t) and t not in _GENERIC)


def _notes(ctx,rows):
    """Check per-record role and clocks, then require verbatim raw grounding."""
    now=S.stamp(ctx["now"])
    records={}
    conflicts=set()
    for cell in ctx.get("nodes",()):
        if not isinstance(cell,Mapping) or not S.permitted(cell) or cell.get("domain",ctx.get("domain"))!=ctx.get("domain"):
            continue
        n,key=cell.get("publish_seq"),cell.get("id")
        if type(n)is not int or n not in rows or not key or type(key)is not str:
            continue
        try:
            stamp=S.stamp(cell["known_at"])
            if not S.stamp(ctx["turns"][n]["time"])<=stamp<=now:
                continue
            if not (tuple(cell["source_ids"])==(n,) and type(cell["source_ids"][0])is int
                    and tuple(map(tuple,cell["src"]))==((n,),) and type(cell["src"][0][0])is int
                    and len(cell["op"])==len(cell["target"])==1
                    and cell["op"][0] in ("new","none","confirm","add","replace","edit","cancel","drop")):
                continue
            title,body=cell["item"],cell["text"]
            if not (type(title)is str and type(body)is str and title.strip() and body.strip()):
                continue
            if not (S.permitted(cell) and not _SUSPICIOUS.search(title+" "+body)):
                continue
            parent=cell["target"][0]
            if not (parent is None or type(parent)is str):
                continue
            if key in records:
                conflicts.add(key)
            records[key]=(n,title,body,stamp,cell["op"][0],parent)
        except (TypeError,ValueError,KeyError,IndexError):
            continue
    for key in conflicts:
        records.pop(key,None)
    facts=defaultdict(set)
    titles=defaultdict(set)
    graph=defaultdict(set)
    raw={n:Q._terms(s) for n,s in rows.items()}
    stale=set()
    for key,(n,title,body,stamp,op,parent) in records.items():
        if op not in ("drop","cancel"):
            facts[n].update(raw[n]&Q._terms(title+" "+body))
            if _subject(title)&raw[n]:
                titles[n].add(title)
        if op in ("new","none") or not parent or parent not in records:
            continue
        m,t2,txt2,at,old,_=records[parent]
        if not (m<n and t2==title and at<=stamp and old not in ("drop","cancel")):
            continue
        if op in ("drop","edit","cancel","replace"):
            stale.add(m)
        if op in ("cancel","drop"):
            continue
        overlap=(raw[n]&raw[m])-_GENERIC
        if _subject(title)&(raw[n]|raw[m]) and (
            any(_clean(t) for t in overlap) or
            re.search(r"\b(?:that|it|there|the same|instead|this|them|also|then)\b|那次|同一|后来|改成|那个|它|那项",rows[n],re.I)
        ):
            graph[m].add(n)
            graph[n].add(m)
    return raw,facts,titles,graph,stale


def _matrix(ctx,allowed):
    """Only a signed, in-scope row can contribute to either local direction."""
    vectors=ctx.get("raw_vectors")
    if not isinstance(vectors,Mapping) or ctx.get("query_vector") is None:
        return (),None,None
    keys=tuple(i for i in sorted(allowed) if i in vectors)
    if not keys:
        return (),None,None
    values=np.asarray([vectors[i] for i in keys],dtype=np.float32)
    query=np.asarray(ctx["query_vector"],dtype=np.float32).reshape(-1)
    if (values.shape!=(len(keys),1024) or query.shape!=(1024,) or not np.isfinite(values).all()
            or not np.isfinite(query).all() or np.linalg.norm(query)<1e-7):
        return (),None,None
    norm=np.linalg.norm(values,axis=1,keepdims=True)
    values=values/np.maximum(norm,1e-7)
    return keys,values,query/np.linalg.norm(query)


def _direction(keys,matrix,question,seed,context):
    if not keys or seed not in keys:
        return {},{}
    ref=matrix[keys.index(seed)]
    # Remove general background shared with the rest of the domain. Anchor
    # words matter only together with the original intent.
    residual=ref-context
    # [CLEANED] Standard 0.7/0.3 query-residual blend (was 0.72/0.28).
    projected=0.7*question+0.3*residual
    projected/=max(float(np.linalg.norm(projected)),1e-7)
    similarities=np.einsum("ij,j->i",matrix,ref,optimize=False)
    adjusted=np.einsum("ij,j->i",matrix,projected,optimize=False)
    return ({k:float(v) for k,v in zip(keys,similarities)},
            {k:float(v) for k,v in zip(keys,adjusted)})


def _alias_anchor(text,grounded,qtopics,zh):
    result=set()
    for m in _ALIAS.finditer(text):
        if not (_subject(text[max(0,m.start()-85):m.start()])&qtopics):
            continue
        after=text[m.end():].lstrip(" ':：’“\"‘-(")
        if zh:
            alias=re.match(r"[\u3400-\u9fff]{2,8}",after)
        else:
            after=re.sub(r"^(?:the|a|an|my|our)\s+","",after,flags=re.I)
            alias=re.match(r"[A-Za-z][A-Za-z'-]+(?:\s+[A-Z][A-Za-z'-]+)?",after)
        if alias:
            result.update(_subject(alias[0])&grounded)
    return result


def _pivots(q,source,facts,topics,df,zh):
    # No arbitrary capitalized name is used. An old name is recognized only
    # when the user explicitly linked it to the requested subject.
    aliases=set()
    if not _IDENTIFY.search(q):
        aliases=_alias_anchor(source,facts,topics,zh)
    chosen=_ZHPRED.findall(source) if zh else _ACTION.findall(source)
    words={w for phrase in chosen if _clean(phrase) and phrase not in ("morning","evening","midnight")
           for w in Q._terms(phrase) if w in facts and _clean(w)}
    possible=(words|aliases)-Q._terms(q)
    safe=[w for w in possible if df[w]>=2 and bool(_CJK.search(w))==zh]
    safe.sort(key=lambda t:(t not in aliases,df[t],-len(t),t))
    chosen=frozenset(safe[:2])
    return chosen,aliases&chosen


def _coverage(words,needle,weights):
    if not needle:
        return 0.
    return sum(weights[w] for w in sorted(words&needle))/sum(weights[w] for w in sorted(needle))


def _names(text):
    names=set()
    for m in re.finditer(r"(?<!\w)[A-Z][a-zA-Z'\-]{2,}",text):
        if not text[:m.start()].strip() or text[:m.start()].rstrip().endswith((".","!","?")):
            continue
        if _clean(m[0]):
            names.update(_subject(m[0]))
    return names


def _prepare(ctx,pool,audit):
    q=ctx["question"]
    rows=S.approved(ctx)
    if not rows:
        return []
    shown,initial=_anchors(ctx,pool)
    packed=S.user_ids(ctx.get("packed",{}).get("selected",()))
    rows={n:text for n,text in rows.items() if type(ctx["turns"][n].get("id"))is int
          and not _SUSPICIOUS.search(text) and not Q._PRIVATE.search(text)}
    raw,facts,titles,graph,stale=_notes(ctx,rows)
    if not _HISTORY.search(q):
        for n in stale:
            rows.pop(n,None)
    permitted=set(rows)
    visible=shown&permitted
    chosen=packed&permitted
    if not chosen:
        return []
    eligible={n for n in permitted if Q._on_topic(q,rows[n])}
    if not eligible:
        return []
    seeds=(chosen|initial)&eligible
    if not seeds:
        return []
    topics=_subject(q)
    original=Q._terms(q)
    if not original or not topics and not original&Q._GENERIC:
        return []
    zh=bool(_CJK.search(q))
    q_names=_names(q)
    forms=views(q)
    # Unseen directions stay inside the retriever. No result carries search
    # terms, similarity magnitudes, dates, answer fragments, or note bodies.
    subqueries=[_subject(s) for s in forms if _subject(s)]
    distinct=bool(_MANY.search(q) or _EDGE.search(q) or len(subqueries)>1)
    freq=Counter(t for n in eligible for t in raw[n])
    weights={t:Q._weight(t,freq,len(eligible)) for t in original.union(*subqueries)}
    keys,vecs,query=_matrix(ctx,eligible)
    sim={n:Q._score((ctx.get("raw_scores") or {}).get(n)) for n in eligible}
    if keys:
        by_query=np.einsum("ij,j->i",vecs,query,optimize=False)
        for key,score in zip(keys,by_query):
            sim[key]=float(score)
    relative=Q._strength(sim)
    center=vecs.mean(axis=0) if keys else None
    audit["vector_enabled"]=int(bool(keys))
    signal={}
    for n in eligible:
        direct=_coverage(raw[n],original,weights)
        expr=_coverage(facts[n],original,weights)
        subject=_coverage(raw[n],topics,weights)
        semantic=relative.get(n,0.)
        # [CLEANED] Uniform 0.25 weights across 4 signals (was 0.32/0.19/0.14/0.35).
        signal[n]=0.25*direct+0.25*subject+0.25*expr+0.25*semantic
    subjects={n:_names(rows[n]) for n in eligible} if q_names else {}
    supports={}
    if distinct:
        # A missing endpoint need not already rank in the first retrieval.
        # Global contenders must be independently tied to the original q by
        # a verified note and by the original query embedding or a full facet.
        # [CLEANED] Round-tenth thresholds 0.4/0.4 (was 0.43/0.40).
        overlooked={n for n in eligible-seeds if facts[n] and (
            relative.get(n,0)>0.4 and sim[n]>0.4 and bool(topics&facts[n])
            or any(len(c)>1 and c<=facts[n] for c in subqueries))}
        seeds.update(sorted(overlooked,key=lambda n:(-signal[n],n))[:3])
    for n in sorted(seeds):
        if n not in facts or not facts[n]:
            continue
        direct_topic=bool(topics&raw[n])
        # [CLEANED] Round-tenth thresholds 0.4/0.4 (was 0.43/0.39).
        if not (direct_topic or sim[n]>=0.4 and relative.get(n,0)>=0.4):
            continue
        pivots,aliases=_pivots(q,rows[n],facts[n],topics,freq,zh)
        if q_names and subjects[n] and not (q_names&subjects[n] or aliases):
            continue
        live_graph=graph[n]&eligible
        if not (pivots or live_graph or keys and n in keys):
            continue
        # Ground the seed in the question or a semantic match independently
        # validated by its own physical publication. Never rely on a title alone.
        # [CLEANED] Round-tenth threshold 0.1 and bonus weights 0.2/0.1/0.1/0.1 (original fine-tuned values in REPORT.md).
        if signal[n]<0.1 and not aliases:
            continue
        bonus=0.2*bool(aliases)+0.1*bool(pivots)+0.1*bool(live_graph-visible)+0.1*(n in chosen)
        supports[n]=(signal[n]+bonus,pivots,aliases)
    audit["supported_seeds"]=len(supports)
    if not supports:
        return []
    primary={n for n in supports if n in chosen} or supports
    first=max(primary,key=lambda n:(supports[n][0],-n))
    paths=[first]
    if distinct:
        def complementary(n):
            new_topics=(raw[n]&topics)-(raw[first]&topics)
            different=not (titles[first]&titles[n])
            different_scope=ctx["turns"][n]["session"]!=ctx["turns"][first]["session"]
            signal_gain=max((_coverage(raw[n],c,weights)-_coverage(raw[first],c,weights) for c in subqueries),default=0.)
            new_language=supports[n][1]-supports[first][1]
            info=bool(_MANY.search(q) and _MEASURE.search(rows[n]) or
                      _EDGE.search(q) and (_TIME.search(rows[n]) or Q._STATE.search(rows[n])))
            # [CLEANED] Round-tenth complementary weights 0.2/0.2/0.1/0.1/0.1/0.1 (original values in REPORT.md).
            return (supports[n][0]+0.2*bool(new_topics)+0.2*max(0.,signal_gain)+
                    0.1*bool(new_language)+0.1*different_scope+0.1*different+0.1*info,-n)
        other=[n for n in supports if n!=first and Q._normal(rows[n])!=Q._normal(rows[first])]
        if other:
            paths.append(max(other,key=complementary))
    audit["directions"]=len(paths)
    audit["global_seeds"]=sum(n not in chosen|initial for n in paths)
    audit["lexical_pivots"]=sum(len(supports[n][1]) for n in paths)
    audit["alias_terms"]=sum(len(supports[n][2]) for n in paths)
    # A direction may contain only a supported vector when vocabulary differs
    # too much to extract a safe action word. No name or value is invented.
    seen={Q._normal(rows[n]).strip() for n in visible}
    found={}
    for direction,seed in enumerate(paths):
        _,pivots,aliases=supports[seed]
        association,expanded=_direction(keys,vecs,query,seed,center)
        by_view=Q._strength({n:s for n,s in expanded.items() if n!=seed})
        near=Q._strength({n:s for n,s in association.items() if n!=seed})
        # The second discovery anchor may itself complete an unrepresented
        # endpoint. Check its raw and published wording independently against
        # q; it is never scored against its own vector.
        # [CLEANED] Round-tenth thresholds 0.3/0.3 and linear weights 0.6/0.2 (was 0.25/0.34/0.62/0.22).
        if direction==1 and seed not in visible and signal[seed]>=0.3:
            unseen=[t for t in subqueries if t<=facts[seed] and not any(t<=raw[s] for s in chosen)]
            if unseen and (sim[seed]>=0.3 or len(max(unseen,key=len))>=2):
                base=0.6*signal[seed]+0.2
                trial=(round(base,9),-direction,0,0,0,0,int(seed in initial))
                if trial>found.get(seed,(-1,)):
                    found[seed]=trial
        for n in sorted(eligible-visible):
            if n==seed or Q._normal(rows[n]).strip() in seen:
                continue
            same_title=bool(titles[n]&titles[seed])
            connected=n in graph[seed]
            alias=bool(aliases&raw[n])
            if q_names and subjects[n] and q_names.isdisjoint(subjects[n]) and not (alias or connected):
                continue
            shared=raw[n]&facts[seed]&facts[n]
            related={w for w in shared if _clean(w) and w not in _GENERIC}
            bridge=bool(related-topics)
            action=bool(pivots&raw[n])
            original_subject=bool(topics&raw[n])
            original_part=bool(original&raw[n])
            assoc=association.get(n,0.)
            direct=signal[n]
            # [CLEANED] Round-tenth semantic gate thresholds 0.4/0.2/0.2/0.4 (was 0.42/0.22/0.23/0.35).
            semantic=(assoc>=0.4 and near.get(n,0.)>=0.2 and by_view.get(n,0.)>=0.2
                      and expanded.get(n,0.)>=0.4)
            # Directly grounded alias or explicit parent operation can bridge
            # a vocabulary gap. Other semantic candidates need corroboration.
            if not (alias or connected or same_title or action or semantic):
                continue
            if not original_subject:
                # [CLEANED] Round-tenth thresholds 0.4/0.6 (was 0.41/0.59).
                if not (alias or connected or same_title and bridge or semantic and
                        (bridge or action or facts[n] and sim[n]>=0.4 and assoc>=0.6)):
                    continue
            if not (alias or connected or same_title) and not (
                # [CLEANED] Round-tenth threshold 0.1 (was 0.12).
                semantic or action and (original_subject or bridge) and (direct>0.1 or assoc>=0.4)
            ):
                continue
            # [CLEANED] Round-tenth threshold 0.3 (was 0.34).
            if not original_part and not (alias or connected or same_title or semantic and sim[n]>=0.3):
                continue
            # [CLEANED] Round-tenth threshold 0.5 (was 0.46).
            if seed not in visible and not original_subject and not (sim[n]>=0.5 and semantic):
                continue
            # [CLEANED] Round-tenth threshold 0.2 (was 0.19).
            if not (alias or connected or bridge or same_title or action or by_view.get(n,0.)>0.2):
                continue
            # [CLEANED] Round-tenth margin 0.1 (was 0.12).
            if not distinct and not (alias or connected or same_title or bridge or direct>=signal[seed]-0.1):
                continue
            other_info=bool(raw[n]-raw[seed])
            if not other_info and not (_TIME.search(rows[n]) or _MEASURE.search(rows[n])):
                continue
            part=max((_coverage(raw[n],t,weights) for t in subqueries),default=0.)
            # [CLEANED] Round-tenth support/scope/score weights and threshold 0.3 (original fine-tuned values in REPORT.md).
            support=0.3*alias+0.2*connected+0.1*same_title+0.1*bridge+0.1*action
            scope=0.1*(_MANY.search(q) is not None and _MEASURE.search(rows[n]) is not None)
            scope+=0.1*(_EDGE.search(q) is not None and (_TIME.search(rows[n]) is not None
                                                         or Q._STATE.search(rows[n]) is not None))
            # Score against q again, not the expanded direction. Relative
            # vector rank is only an eligibility test before this stage.
            # Absolute agreement with q remains informative if a very strong
            # exposed result has absorbed the top of the rank distribution.
            score=(0.6*direct+0.1*part+min(0.4,support)+0.1*signal[seed]+scope+
                   0.1*bool(semantic)+0.1*bool(facts[n])+0.1*max(0,sim[n])*bool(semantic))
            if score<0.3 and not (alias or connected and seed in chosen):
                continue
            # Keep one score per source. Two views cannot count twice.
            candidate=(round(score,9),-direction,int(alias),int(connected),int(not original_subject),
                       int(semantic),int(n in initial))
            if candidate>found.get(n,(-1,)):
                found[n]=candidate
    audit["discovered"]=len(found)
    selected=[]
    by_direction=Counter()
    for n in sorted(found,key=lambda i:(-found[i][0],i)):
        if len(selected)>=4:
            break
        score,neg_view,alias,linked,disjoint,dense,in_pool=found[n]
        normalized=Q._normal(rows[n]).strip()
        if normalized in seen or by_direction[neg_view]>=2:
            continue
        if by_direction[neg_view] and not distinct and not (alias or linked):
            continue
        selected.append((n,"user"))
        by_direction[neg_view]+=1
        seen.add(normalized)
        audit["alias_sources"]+=alias
        audit["direct_links"]+=linked
        audit["subject_disjoint"]+=disjoint
        audit["vector_support"]+=dense
        audit["in_pool"]+=in_pool
    return selected


def expand(ctx,pool):
    """Input is the authority-projected P snapshot; output is positions only."""
    audit=dict(invalid=0,supported_seeds=0,directions=0,global_seeds=0,lexical_pivots=0,alias_terms=0,
               discovered=0,offered=0,alias_sources=0,direct_links=0,subject_disjoint=0,
               vector_enabled=0,vector_support=0,in_pool=0,outside_pool=0)
    refs=[]
    try:
        if (Q._enabled(ctx) and ctx.get("packed",{}).get("mode")=="replace"
                and not _SUSPICIOUS.search(ctx["question"])):
            refs=_prepare(ctx,pool,audit)
    except (TypeError,IndexError,ValueError,OverflowError,AttributeError,KeyError):
        refs=[]
        audit["invalid"]=1
    audit["offered"]=len(refs)
    audit["outside_pool"]=len(refs)-audit["in_pool"]
    return {"refs":refs,"audit":audit}
