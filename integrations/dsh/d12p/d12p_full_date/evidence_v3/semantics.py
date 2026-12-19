"""Packet-level marginal evidence features. No item IDs, domain IDs or dates in the predictor."""
from __future__ import annotations
from collections import Counter
import math
import re
from d12p_full_date.evidence import api
from d12p_full_date.evidence.features import normalize,content_terms

def _tokens(text):
    return frozenset(term for _,term in content_terms(normalize(text)))

def _weights(items,freq,prior):
    return {t:(.22 if len(t)==1 and not t.isnumeric() else 1.)*(1+math.log((prior+1)/(1+freq[t]))) for t in items}

def qualified(ctx):
    """Collect only approved user rows; a partial reference may be compared but cannot count as complete."""
    semantic=ctx.get("semantic")
    if not semantic or semantic.get("query") is None or not semantic.get("turns"):
        return None
    allowed=semantic["turns"]
    denied=set(ctx.get("denied",())) | set(ctx.get("clock_blocked",()))
    ids,texts=api._read(ctx)
    delivered={k:text for k,text in zip(ids,texts,strict=True) if k not in denied}
    if not set(delivered).issubset(allowed):
        return None
    candidates={}
    seen={normalize(t).strip() for t in delivered.values()}
    def add(keys):
        keys=[n for n in keys if n not in delivered and n in allowed and n not in denied and n not in candidates]
        selected,documents=api._read(dict(ctx,partial=[],delivered=keys))
        for n,text in zip(selected,documents,strict=True):
            clean=normalize(text).strip()
            if clean in seen or not clean:
                continue
            candidates[n]=text
            seen.add(clean)
    add(dict.fromkeys(i for lane in ("pool","vector","keyword","summary","partial") for i in ctx.get(lane,())))
    # Independent semantic frontier. An unselected row need not originate in the native pool.
    order=semantic.get("order") or sorted(semantic.get("scores",{}),key=semantic["scores"].get,reverse=True)
    add(order[:32])
    return delivered,candidates

def array(x,n=None):
    import numpy as np
    result=np.asarray(x,dtype=np.float32)
    if result.shape!=((1024,) if n is None else (n,1024)) or not np.isfinite(result).all():
        raise ValueError("invalid embedding")
    if np.max(np.abs(np.linalg.norm(result,axis=-1)-1))>.01:
        raise ValueError("unnormalized embedding")
    return result

def row_features(question,visible,remaining,query,vectors):
    """Each row represents an actual, unselected candidate, relative to the same visible packet."""
    import numpy as np
    assert visible and remaining
    rows={**visible,**remaining}
    q=array(query)
    embedding=array([vectors[k] for k in rows],len(rows))
    # A ridge projection discounts semantic directions already represented by delivered utterances.
    split=len(visible)
    scores=np.einsum("ij,j->i",embedding,q)
    shown=embedding[:split]
    unseen=embedding[split:]
    gram=np.einsum("ij,kj->ik",shown,shown)
    affinity=np.einsum("ij,kj->ik",unseen,shown)
    importance=np.linalg.solve(gram+.16*np.eye(split),scores[:split])
    projected=affinity@importance
    residual=scores[split:]-projected
    query_fit=float(scores[:split]@importance)
    ordered=np.sort(scores[:split])[::-1]
    max_visible=float(ordered[0])
    second_visible=float(ordered[1] if split>1 else 0)
    baseline=float(np.median(scores))
    spread=max(.04,float(np.quantile(scores,.90))-baseline)
    active=np.maximum(.0,scores[:split]-baseline)
    active=active/max(.04,float(active.max()))
    distribution=np.sort(scores)
    query_terms=_tokens(question)
    token_sets=[_tokens(value) for value in rows.values()]
    frequency=Counter(t for words in token_sets for t in words)
    weights=_weights(query_terms,frequency,len(rows))
    total=math.fsum(weights.values()) or 1.
    def fraction(items):
        return math.fsum(weights[t] for t in items if t in weights)/total
    groups=token_sets[:split]
    union=set().union(*groups)
    covered=fraction(union)
    strongest=max(fraction(words) for words in groups)
    output=[]
    for i,(n,text) in enumerate(remaining.items()):
        words=token_sets[i+split]
        direct=float(scores[split+i])
        missing=fraction(words-union)
        terms=fraction(words)
        bridge=0.
        interaction=0.
        shared_novel=0.
        for j,anchor in enumerate(groups):
            overlap=(words&anchor)-query_terms
            # Common connectors and repeated names carry less information than a rare shared phrase.
            confidence=math.fsum((.16 if len(t)==1 and not t.isdigit() else 1.)/(1+frequency[t]) for t in overlap)
            confidence=confidence/(1.+confidence)
            anchor_r=max(float(active[j]),fraction(anchor))
            shared_novel=max(shared_novel,confidence)
            bridge=max(bridge,confidence*anchor_r)
            interaction=max(interaction,fraction(words|anchor)-max(fraction(anchor),terms))
        nearest=float(np.max(affinity[i]))
        linked=float(np.max(affinity[i]*active))
        gain=float(residual[i])
        features=dict(
            similarity=direct,best_visible=max_visible,margin=direct-max_visible,second_margin=direct-second_visible,
            relative=(direct-baseline)/spread,pool_percentile=float(np.searchsorted(distribution,direct,"left"))/len(rows),
            residual=gain,represented=float(projected[i]),fit=query_fit,novelty=1.-nearest,
            contribution=gain*max(0.,direct),anchor_affinity=linked,bridge=bridge,shared_novel=shared_novel,
            shared_coverage=terms-missing,coverage_increase=missing,covered=covered,
            existing_complement=covered-strongest,synergy=interaction,improvement=terms-strongest,
            weighted_new=missing*max(0.,direct),relative_new=missing/max(.1,1-covered),
            linked_gain=linked*max(0.,gain),bridge_gain=bridge*max(0.,gain),
            bridge_similarity=bridge*max(0.,direct),answer_margin=terms,
            chain_gap=bridge*max(.0,1.-covered),joint_supported=terms+covered-(terms-missing),
            overlap_similarity=nearest*terms,conditional_new=math.sqrt(max(0.,gain)*missing))
        output.append((n,features))
    return output
