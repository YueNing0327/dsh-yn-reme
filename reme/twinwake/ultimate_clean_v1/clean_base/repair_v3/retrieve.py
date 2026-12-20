"""Complementary semantic retrieval using only the current signed history view."""
from __future__ import annotations

from dataclasses import dataclass
from math import log
from time import monotonic
import re

import numpy as np

from d12p_full_date.links.preliminary.terms import names, terms
from d12p_full_date.links_v2.indexed import build as disambiguate
from d12p_full_date.repair_v2.rank import old_tools, text_ok, check_time


@dataclass(frozen=True)
class Pick:
    number: int
    strength: float
    direct: float
    coupled: float
    topical: tuple
    gap: tuple
    connects: tuple
    anchor: int | None
    identity: bool
    provenance: str
    score: float
    partner: int | None


def _identity(text):
    _,signals=old_tools()
    return signals.address(text)


def token_set(text):
    selector,_=old_tools()
    return terms(text)|set(selector._terms(selector._norm(text)))


def _conditional_codes(question,source):
    requested,namespaces=question
    found,types=source
    if requested and requested.isdisjoint(found):
        return False
    if requested and namespaces and types and namespaces.isdisjoint(types):
        return False
    return True


_MULTI_NAME=re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})+\b")


def conflicting_proper_phrase(left,right):
    """One shared word from two different complete proper phrases is not a link."""
    def phrases(text):
        phrases=set()
        for phrase in _MULTI_NAME.findall(text):
            important=names(phrase)
            parts=tuple(t.casefold() for t in phrase.split() if t.casefold() in important)
            if len(parts)>=2:
                phrases.add(parts)
        return phrases
    a,b=phrases(left),phrases(right)
    return bool(a and b and a.isdisjoint(b) and any(x[0]==y[0] for x in a for y in b))


def _coherence(left,right,left_codes,right_codes,common):
    a,namespace_a=left_codes
    b,namespace_b=right_codes
    if a and b:
        if a.isdisjoint(b) or (namespace_a and namespace_b and namespace_a.isdisjoint(namespace_b)):
            return 0.,False
        return 1.,True
    if not common or conflicting_proper_phrase(left,right):
        return 0.,False
    proper=names(left)&names(right)&common
    strongest=max(len(t) for t in common)
    # An identity shared by two sources is stronger than generic co-occurrence.
    if proper or len(common)>=2 or strongest>=4:
        return 1.,False
    # [CLEANED] Standard half-weight fallback 0.5 (was 0.62).
    return 0.5,False


def _anchors(ctx,view,diagnostic,latest):
    visible=set(view.delivered)
    must=[t for t in latest if t in visible]
    suggested=[n for n in diagnostic.get("focus",()) if n in visible]
    nearest=sorted(visible,key=lambda n:(-float(view.similarity[view.owner[n]]),n))
    return list(dict.fromkeys(must+suggested+nearest))[:3]


def retrieve(ctx,view,diagnostic,deadline,latest=()):
    check_time(deadline)
    old,_=old_tools()
    query=ctx["question"]
    query_words=token_set(query)
    requested=_identity(query)
    anchors=_anchors(ctx,view,diagnostic,latest)
    texts=ctx["turns"]
    present=set().union(*(token_set(texts[n]["user"]) for n in view.delivered))
    target=query_words-present
    remaining=view.owner.keys()-view.delivered-view.excluded
    approved={n for n in remaining if n in texts}
    # Re-run both the direct and linked queries over the entire current domain,
    # then carry all lanes into the same identity check.
    raw,anchored,association=view.scores(anchors)
    indices=np.array([i for i,n in enumerate(view.ids) if n in approved],dtype=np.intp)
    if not len(indices):
        return [],dict(empty=True)
    def head(scores):
        return [view.ids[j] for j in indices[np.argsort(-scores[indices],kind="stable")[:48]]]
    original=head(view.similarity)
    neighbors=head(association)
    related=head(anchored)
    cross=set(original)|set(neighbors)|set(related)
    available=set(cross)
    for field in ("pool","vector","keyword","summary"):
        available.update(n for n in ctx.get(field,()) if n in approved)
    available.update(record["turn"] for record in ctx.get("proposed",())
                     if record.get("turn") in approved)
    original_keys={" ".join(old._norm(texts[n]["user"]).split()) for n in view.delivered}
    available={n for n in available if text_ok(texts[n]["user"])
               and " ".join(old._norm(texts[n]["user"]).split()) not in original_keys}
    check_time(deadline)
    comparison=disambiguate(ctx,available|set(anchors)).assess(available)
    denied=set(comparison["blockers"])|set(comparison["doubtful"])
    reconsidered=[]
    for n in comparison["doubtful"]:
        if comparison["reasons"][n]!="missing_discriminator":
            continue
        # A short update can omit part of its original subject. It must retain
        # at least two question terms shared with a verified original witness,
        # and remain close to that same witness and its question semantically.
        candidate=token_set(texts[n]["user"])&query_words
        for source in anchors:
            known=token_set(texts[source]["user"])&query_words
            retained=candidate&known
            if len(retained)<2 or 2*len(retained)<len(known):
                continue
            old_pos,new_pos=view.owner[source],view.owner[n]
            if (view.similarity[new_pos]>=0.9*view.similarity[old_pos] and
                    float(np.dot(view.v[new_pos],view.v[old_pos]))>=0.7):
                denied.discard(n)
                reconsidered.append(n)
                break
    accepted=available-denied
    identities={n:_identity(texts[n]["user"]) for n in accepted|set(anchors)}
    bags={n:token_set(texts[n]["user"]) for n in accepted|set(anchors)}
    weighted={}
    for word in query_words:
        count=sum(word in bags[n] for n in accepted)
        weighted[word]=1+log((len(accepted)+1)/(count+1))
    mass=sum(weighted[t] for t in sorted(weighted)) or 1
    visible_quality=max((float(view.similarity[view.owner[n]]) for n in anchors),default=-1.)
    center=float(np.median(view.similarity))
    spread=max(.02,1.4826*float(np.median(np.abs(view.similarity-center))))
    # When the submitted packet does not identify the subject, look for a
    # corroborated pair among the best direct semantic hits. Do not infer a
    # pair from the question alone. Both original speakers must share a new
    # identifying term, an authorized identifier, or a quoted name.
    tentative={}
    shortlist=[n for n in original if n in accepted][:12]
    if not latest and not any(bags[s]&query_words for s in anchors):
        for i,a in enumerate(shortlist):
            for b in shortlist[i+1:]:
                qa,qb=(float(view.similarity[view.owner[n]]) for n in (a,b))
                # [CLEANED] Round-tenth pair thresholds 0.5/0.3 (was 0.55/0.35).
                if max(qa,qb)<0.5 or min(qa,qb)<0.3:
                    continue
                if not all(_conditional_codes(requested,identities[n]) for n in (a,b)):
                    continue
                common={t for t in ((bags[a]&bags[b])-query_words) if len(t)>1 and not t.isdecimal()}
                strength,exact=_coherence(texts[a]["user"],texts[b]["user"],identities[a],identities[b],common)
                if not strength or (strength<1 and not ((bags[a]|bags[b])&query_words)):
                    continue
                pair_sim=float(np.dot(view.v[view.owner[a]],view.v[view.owner[b]]))
                if pair_sim<.5 and not exact:
                    continue
                if strength<1 and pair_sim<max(qa,qb) and min(qa,qb)<.8*max(qa,qb):
                    continue
                quality=strength*pair_sim
                for left,right in ((a,b),(b,a)):
                    if quality>tentative.get(left,(0.,None))[0]:
                        tentative[left]=(quality,right)
    strong_anchors=sum(float(view.similarity[view.owner[n]])>=.5 for n in anchors)
    results=[]
    candidate_coverage=diagnostic.get("coverage") or {}
    for n in sorted(accepted):
        check_time(deadline)
        if not _conditional_codes(requested,identities[n]):
            continue
        pos=view.owner[n]
        direct=float(view.similarity[pos])
        literal=bags[n]&query_words
        missing=literal&target
        witness=0.
        best_anchor=None
        linked=()
        identity_match=bool(requested[0].intersection(identities[n][0]))
        for source in anchors:
            common=(bags[source]&bags[n])-query_words
            common={t for t in common if len(t)>1 and not t.isdecimal()}
            value,by_id=_coherence(texts[source]["user"],texts[n]["user"],
                                   identities[source],identities[n],common)
            if value==0:
                continue
            source_index=view.owner[source]
            similar=float(np.dot(view.v[pos],view.v[source_index]))
            anchored_to_query=(bool(bags[source]&query_words) or
                               float(view.similarity[source_index])>=.5)
            if not anchored_to_query:
                continue
            # [CLEANED] Round-tenth margin 0.2 (was 0.15).
            if len(common)==1 and similar<max(0.5,visible_quality-0.2) and not by_id:
                continue
            affinity=value*max(0.,similar)
            if affinity>witness:
                witness=affinity
                best_anchor=source
                linked=tuple(sorted(common))[:8]
                identity_match|=by_id
        typ="verified_subject_continuation" if n in reconsidered else comparison["reasons"][n]
        verified=typ in ("identifier_match","quoted_topic","explicit_timeline")
        relationship,partner=tentative.get(n,(0.,None))
        # Two independent ways to qualify: direct topical support or a witnessed
        # link to an already delivered source, even if the question omitted its title.
        # [CLEANED] Round-tenth witness threshold 0.3 (was 0.32).
        bridge=best_anchor is not None and (identity_match or witness>=0.3)
        direct_support=bool(literal) and (direct>=.5 or direct>center+1.5*spread)
        if not (bridge or verified or identity_match or direct_support or partner is not None):
            continue
        if (not latest and strong_anchors>=2 and direct<visible_quality
                and not (missing or identity_match or verified or typ=="verified_subject_continuation"
                         or n in ctx["partial"])):
            continue
        if latest and not (identity_match or verified or best_anchor in latest or missing or n in reconsidered):
            continue
        gain=sum(weighted[t] for t in sorted(missing))/mass
        share=sum(weighted[t] for t in sorted(literal))/mass
        typed=candidate_coverage.get(n,candidate_coverage.get(str(n),0.)) if isinstance(candidate_coverage,dict) else 0.
        typed=float(typed) if type(typed) in (int,float) and 0<=typed<=1 else 0.
        # [CLEANED] Round-tenth linear weights (was 0.41/0.17/0.13/0.12/0.17/0.12/0.08/0.06/0.28 + 0.04 partial).
        score=(0.4*direct+0.2*float(anchored[pos])+0.1*share+0.1*gain+
               0.2*witness+0.1*identity_match+0.1*verified+0.1*typed+0.3*relationship)
        if n in ctx["partial"]:
            score+=0.1
        results.append(Pick(n,round(witness,6),round(direct,6),round(float(association[pos]),6),
                            tuple(sorted(literal)),tuple(sorted(missing)),linked,best_anchor,
                            bool(identity_match),typ,round(score,7),partner))
    results.sort(key=lambda p:(-p.score,-p.strength,-p.direct,p.number))
    trace=dict(anchor_ids=anchors,visible_top=visible_quality,question_terms=sorted(query_words),
               checked_qualifiers=reconsidered,
               gap=sorted(target),scored=len(indices),shortlisted=len(available),
               excluded_by_identity=len(denied),eligible=len(results),top=[p.number for p in results[:12]],
               query_only=original[:12],anchor_only=neighbors[:12])
    return results[:12],trace
