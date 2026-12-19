"""Deterministic, packet-local lexical features with no learned text vocabulary."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

FUNCTION_WORDS = frozenset("""
a an the is am were are was be being been did do does have that this these those in at by to from of
and or if on for with into about than as an any me myself us my i we mine our you yours your his her
she he them they their it its there what why which who whose whom when where how had has can could
should will would might may please tell remember very some ever give can just actually
的 了 这 那 一 是 有 着 在 想 我 你 他 她 它 还 该 和 啊 吗 呢 呀 么 什 怎么 怎样 什么 如何 为什么
哪个 哪些 之前 多少 时候 到底 是不 是不是 可以 对于 帮我
""".split())
TOKEN = re.compile(r"[\u3400-\u9fff]+|[a-z]+|\d+(?:[.:]\d+)?|[^\W\d_\u3400-\u9fffa-z]+",re.UNICODE)
DIGIT = re.compile(r"\d|[零一二三四五六七八九十百千万两]|(?:\b(?:one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand)\b)")
TIME = re.compile(r"\d[:/.年月日时点分]|年|周|下午|早上|晚上|(?:\b(?:day|week|year|month|morning|night|yesterday|today|tomorrow|last|next|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b)")
CHANGE = re.compile(r"改|取消|之前|以前|后来|现在|上次|换|再次|最新|(?:\b(?:change\w*|cancel\w*|previous\w*|before|after|first|now|last|latest|again|current\w*|instead|still|used)\b)")
QUANTITY = re.compile(r"多少|几[个次天周年月号时点]|价|数量|金额|(?:\b(?:many|much|number|cost|price|total|amount|count|long)\b)")
TEMPORAL = re.compile(r"什么时候|何时|时间|日期|哪[年月天]|几[月号时点]|(?:\b(?:when|date|time|year|day|month)\b)")
CONNECT = re.compile(r"与|和|还[有是]|以及|分别|各|(?:\b(?:and|both|also|between|or|each|all|difference)\b)")
QUESTION = re.compile(r"[?？]")
NEGATION = re.compile(r"没|不|否|无|别|撤|取消|(?:\b(?:no|not|never|without|except|cannot|none|stopped|declined)\b)")

def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()

def parse(text):
    """Surface form plus compact term. English suffix handling is deliberately narrow."""
    output = []
    for word in TOKEN.findall(text):
        if "\u3400" <= word[0] <= "\u9fff":
            output.extend((word[i:i+2],word[i:i+2]) for i in range(len(word)-1))
            output.extend((char,char) for char in word)
        else:
            root = word
            if len(word) > 4 and word.endswith("s") and not word.endswith(("ss","us","is")):
                root = word[:-1]
            output.append((word,root))
    return output

def content_terms(text):
    return [(form,term) for form,term in parse(text) if form not in FUNCTION_WORDS and term not in FUNCTION_WORDS]

def make_features(question, documents):
    """No IDs, labels, histories, clocks or metadata are passed into the model."""
    query = normalize(question)
    terms = content_terms(query)
    tokens = tuple(dict.fromkeys(term for _,term in terms))
    query_set = set(tokens)
    weight = {term: (.35 if len(term)==1 and not term[0].isdigit() else 1.) for term in tokens}
    numbers = {term for term in query_set if term[0].isdigit()}
    count = len(documents)
    frequency = Counter()
    analyzed = []
    for document in documents:
        raw = normalize(document)
        document_terms = [term for _,term in content_terms(raw)]
        hits = set(document_terms) & query_set
        frequency.update(hits)
        analyzed.append((raw,document_terms,hits))
    # IDF uses only the text already delivered. A missing query term has the maximum weight.
    rarity = {term: weight[term] * (1 + math.log((count+1)/(frequency[term]+1))) for term in tokens}
    total = sum(weight.values()) or 1.
    rare_total = sum(rarity.values()) or 1.
    quantity, temporal, change, conjunction = (float(bool(regex.search(query))) for regex in (QUANTITY,TEMPORAL,CHANGE,CONNECT))
    rows = []
    coverages, rare_coverages, densities, hits_quantity, hits_temporal, changes, negations = [],[],[],[],[],[],[]
    overlap_rank = []
    for position,(raw, document_terms, hits) in enumerate(analyzed):
        cover = math.fsum(weight[t] for t in hits) / total
        rare = math.fsum(rarity[t] for t in hits) / rare_total
        density = len(hits) / math.sqrt(max(len(document_terms),1)*max(len(tokens),1))
        repeated = sum(t in query_set for t in document_terms)
        quantity_present,temporal_present,change_present,negative = (float(bool(regex.search(raw))) for regex in (DIGIT,TIME,CHANGE,NEGATION))
        matched_big = sum(len(t)>1 for t in hits)
        number_hit = len(numbers & hits) / max(1,len(numbers))
        coverages.append(cover)
        rare_coverages.append(rare)
        densities.append(density)
        hits_quantity.append(quantity_present * cover)
        hits_temporal.append(temporal_present * cover)
        changes.append(change_present * cover)
        negations.append(negative * cover)
        overlap_rank.append(cover)
        rows.append([
            cover, rare, density, math.log1p(len(hits)), math.log1p(matched_big),
            math.log1p(repeated), number_hit, math.log1p(len(document_terms)),
            math.log1p(len(raw)), float(not document_terms), float(bool(QUESTION.search(raw))),
            quantity_present, temporal_present, change_present, negative,
            quantity * quantity_present, temporal * temporal_present, change * change_present,
            quantity * quantity_present * cover, temporal * temporal_present * cover,
            change * change_present * cover, negative * cover, cover * cover,
            1 / (position + 1), position / max(1,count-1),
            sum(1 for t in hits if frequency[t]==1) / max(1,len(tokens)),
            math.log1p(repeated) / max(1,math.log1p(len(document_terms))),
        ])
    best = max(coverages,default=0.)
    for row in rows:
        row.extend([float(row[0]==best),best-row[0],float(row[0]>0)])
    union = math.fsum(weight[t] for t in tokens if frequency[t]) / total
    rare_union = math.fsum(rarity[t] for t in tokens if frequency[t]) / rare_total
    risk = [math.log1p(count), math.log1p(len(query)), math.log1p(len(tokens)),
            math.log1p(len(numbers)),math.log1p(sum(len(raw) for raw,_,_ in analyzed)/max(1,count)),
            float(len(tokens)==0),quantity,temporal,change,conjunction,
            union,rare_union,union-best, sum(frequency[t]>0 for t in numbers)/max(1,len(numbers)),
            sum(frequency[t]==1 for t in tokens)/max(1,len(tokens)),
            sum(frequency[t]>=2 for t in tokens)/max(1,len(tokens)),
            quantity * (1-max(hits_quantity,default=0.)),
            temporal * (1-max(hits_temporal,default=0.)),
            change * (1-max(changes,default=0.)),
            conjunction * (1-union)]
    for values in (coverages, rare_coverages, densities, hits_quantity, hits_temporal, changes, negations):
        first,second,third = (sorted(values, reverse=True)+[0.,0.,0.])[:3]
        risk.extend([first,second,third,first-second,sum(values)/max(1,count),
                     sum(v>0 for v in values)/max(1,count)])
    # Surface forms only. Avoid breaking up a Chinese bigram into multiple hints.
    missing = []
    for form,term in terms:
        if (not frequency[term] and len(form)>=2 and form not in missing and len(form)<=40):
            missing.append(form)
    diagnostics = dict(coverage=union,best_overlap=best,query_terms=len(tokens),hint=missing[:8],
                       number_missing=bool(quantity and not max(hits_quantity,default=0)),
                       time_missing=bool(temporal and not max(hits_temporal,default=0)),
                       change_missing=bool(change and not max(changes,default=0)))
    return risk,rows,overlap_rank,diagnostics

def logistic(value):
    return 1./(1.+math.exp(-max(-35.,min(35.,value))))

def linear(model,x):
    if len(model["coefficients"]) != len(x):
        raise ValueError("evidence feature shape mismatch")
    return model["intercept"] + math.fsum(a*b for a,b in zip(model["coefficients"],x,strict=True))
