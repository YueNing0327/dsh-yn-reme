"""T13 partial-support diagnostic. NumPy, the original T10 runtime, and one local model.
No query text, identities, or annotations are stored in either learned model.
"""
from pathlib import Path
from hashlib import sha256
from hmac import compare_digest
from collections import Counter
import importlib.util,math,json,re,unicodedata
import numpy as np

PROTOCOL='partial-support-1'
ENGINE_SHA='3b54ffb52f6b21e625ca3f3997e38ac049d8c85e0989c301683004a696270a9b'
def check(ok,reason):
    if not ok:raise ValueError(reason)
def _engine():
    path=Path(__file__).resolve().with_name('t10.py')
    check(sha256(path.read_bytes()).hexdigest()==ENGINE_SHA,'unexpected binding protocol')
    spec=importlib.util.spec_from_file_location('_t13_frozen_v2',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module
T10=_engine()
R=T10._scorer.R

# No identity list, phrase from a benchmark, automatic answer, or language flag.
_HEADER=re.compile(r'^(?:\[user(?: @ [^\]\n]+)?\] |\[[^\]\n]+\] 用户：)')
_OPAQUE=re.compile(r'^\[[^\[\]\n]{0,10}?[0-9A-Fa-f]{8,64}\]\s+')
_QUOTED=re.compile(r'["“‘«《「『](.{1,56}?)["”’»》」』]')
_CAPITAL=re.compile(r"(?<![\w])(?:[A-Z][a-zÀ-ž]+|[A-Z]{2,})(?![\w])")
_ABBR=re.compile(r'(?i)\b(?=[a-z0-9_-]*[a-z])(?=[a-z0-9_-]*[0-9])[a-z0-9_-]{2,32}\b')
_SPLIT=re.compile(r'(?:[。？！!?，,、；;：:\n]+|\b(?:and|but|or|also|whereas|versus|along with|as well as|then)\b|以及|还有|同时|并且|分别|或者|后来|然后|但是|而且|另外)')
_LINK=re.compile(r'\b(?:and|every|each|both|all|list|compare|between|total|different|together)\b|以及|还有|并且|分别|哪些|全部|各自|同时|两者|一起|一共|先后|多久|对比|都')
_REVISION=re.compile(r'\b(?:instead|rather|change\w*|correct\w*|update\w*|finally|actual\w*|latest|still|currently|now)\b|目前|现在|更正|改为|改成|更新|其实|取消|最后|最终|到底|后来|已经|仍然|不再')
_STATUS=re.compile(r'\b(?:status|whether|already|finish\w*|complete\w*|still|yet|result)\b|情况|状态|是否|有没有|已经|完成|结果|落实|进度|之后')
_PERSON=re.compile(r'\b(?:who|whose|whom)\b|谁|哪位|哪个人')
_USER=re.compile(r'(?i)^([^:\n]{1,40}):\s+(.+)',re.S)
_NUMBER=re.compile(r'(?<!\d)\d+(?:\.\d+)?%?|[零〇一二两三四五六七八九十百千万]+(?=[年月日点元次个只人本张项件天周份套公里块])|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand)\b')
_EMPTY=frozenset(('can','could','tell','please','really','remind','remember','say','mention','anything','also','about','exactly','which','would','where','who','what','when','why','how','does','much','many','any','whose','whom','did','was','were','let','you','your','i','这个','那个','一下','什么','知道','能否','之前','现在','还是','的话','没有','记得','告诉','可以','请问','到底','我们','还有','后来','是不是','什么','说过','哪些','一下','怎么','哪里','为何','哪个','时候','问题','你还','我想'))
NAMES=(
'log_query_terms','log_clauses','multi_signal','unmatched_share','best_row_cover','spread_beyond_best',
'adjacent_terms_missing','longest_missing_run','unmatched_idf','partial_word_mass','minimum_clause_peak',
'clause_peak_range','weak_clause_share','split_across_rows','joint_clause_cover','partial_clause_gap',
'anchor_count','anchor_absent','anchor_far_from_topic','asked_user_away','speaker_diversity',
'numeric_requirement','number_missing','number_disagreement','time_requirement','time_unanswered',
'quantity_unanswered','place_unanswered','person_requirement','change_requirement','stage_requirement',
'attribute_miss','attribute_off_topic','revision_near','negation_divides_topic','plan_and_done',
'competing_values','competing_times','question_shaped_reply','first_person_share',
'semantic_peak','semantic_gap','semantic_spread','relative_concentration','closest_word_gap',
'closest_clause_miss','closest_three_miss','complement_outside_three','ambiguous_closeness',
'semantic_pair_cohesion','log_rows','log_row_length','words_outside_focal')
def _norm(text):return unicodedata.normalize('NFKC',text).casefold().replace('’',"'")
def _terms(text):return [t for t in R._terms(text)if t not in _EMPTY]
def _ratio(a,b):return a/b if b>0 else 0.
def _cover(w,d):return _ratio(len(w&d),len(w))
def _missing(w,d):return _ratio(len(w-d),len(w))
def _maxrun(ts,present):
    longest=current=0
    for token in ts:
        current=0 if token in present else current+1
        longest=max(longest,current)
    return _ratio(longest,len(ts))
def _anchor_names(s):
    raw=unicodedata.normalize('NFKC',s)
    names={_norm(t.strip())for t in _QUOTED.findall(raw)if t.strip()}
    names.update(_norm(t)for t in _CAPITAL.findall(raw)if _norm(t)not in _EMPTY|R._IGNORE and len(t)>1)
    names.update(_norm(t)for t in _ABBR.findall(raw))
    return names
def _content(raw):
    # Use display text only, never mutable pre-parsed fields. Exclude header
    # clocks and leading opaque metadata from answer-attribute matching.
    s=_HEADER.sub('',raw,count=1)
    raw_text=_OPAQUE.sub('',s,count=1)
    m=_USER.fullmatch(raw_text)if raw.startswith('[user')else None
    return (_norm(m[1].strip())if m else '',_norm(raw_text))
def _raw_features(question,display_texts,q,u):
    text=_norm(question);seq=_terms(text);vocabulary=set(seq)
    clauses=[set(_terms(clause)) for clause in _SPLIT.split(text)]
    clauses=[v for v in clauses if v]or[vocabulary]
    names=_anchor_names(question)
    entries=[_content(t)for t in display_texts]
    contents=[s for _,s in entries]
    owners=[v for v,s in entries]
    docs=[_terms(s)for s in contents]
    words=[set(z)for z in docs]
    union=set().union(*words);n=len(words)
    cover=[_cover(vocabulary,z)for z in words]
    single=max(cover);total=_cover(vocabulary,union)
    pairs=set(zip(seq,seq[1:]))
    seen_pairs=set().union(*(set(zip(v,v[1:]))for v in docs))
    df=Counter(t for w in words for t in vocabulary&w)
    importances={t:1+math.log((n+1)/(df[t]+1))for t in sorted(vocabulary)}
    unmet=_ratio(sum(a for t,a in importances.items()if t not in union),sum(importances.values()))
    parts=np.asarray([[_cover(section,w)for w in words]for section in clauses])
    peaks=parts.max(axis=1)
    weakest=float(peaks.min());strongest=float(peaks.max())
    all_in_one=float(parts.min(axis=0).max())
    mixed=len({int(j)for j,m in zip(parts.argmax(axis=1),peaks)if m>0})
    cosine=(u.astype(float)@q.astype(float))
    order=np.argsort(-cosine,kind='stable');top=int(order[0]);second=int(order[min(n-1,1)])
    top3=set(order[:3].tolist());best3=set().union(*(words[j]for j in top3))
    alpha=np.exp(10*(cosine-cosine[top]));alpha/=alpha.sum()
    local=set(order[:2].tolist())|{i for i,c in enumerate(cover)if c>=max(.25,.7*single)}
    # Aggregate multiple close mentions; such a flag is a cue, never a finding of conflict.
    focal=[contents[i]for i in sorted(local)]
    present={z for z in names if any(z in s for s in contents)}
    in_focus={z for z in present if any(z in s for s in focal)}
    mentioned={owner for owner in owners if owner and owner in text}
    speaker_away=bool(mentioned)and owners[top]not in mentioned
    quantities=[set(_NUMBER.findall(s))for s in contents];query_num=set(_NUMBER.findall(text))
    near_num=set().union(*(quantities[i]for i in local))
    near_date=set().union(*(set(R._DATE.findall(s))for s in focal))
    wants_time=bool(R._QTIME.search(text)or R._DATE.search(text));wants_num=bool(R._QNUM.search(text))
    wants_place=bool(R._QLOC.search(text));status=bool(_STATUS.search(text));change=bool(_REVISION.search(text))
    answers=[(wants_time,R._DATE),(wants_num,_NUMBER),(wants_place,R._LOC),
             (bool(R._PLANS.search(text)),R._PLANS),(status,R._DONE),(change,_REVISION)]
    needs=[pat for required,pat in answers if required]
    matches=[any(p.search(s)for s in contents)for p in needs]
    nearby=[any(p.search(s)for s in focal)for p in needs]
    missing=lambda p:not any(p.search(s)for s in focal)
    both_neg=len({bool(R._NEG.search(s))for s in focal})>1
    stages=any(R._PLANS.search(s)for s in focal)and any(R._DONE.search(s)for s in focal)
    distinct_num={tuple(sorted(quantities[i]))for i in local if quantities[i]}
    close_terms=set().union(*(words[j]for j in local))
    gap=float(cosine[top]-cosine[second])
    values=[
       math.log1p(len(vocabulary)),math.log1p(len(clauses)),bool(_LINK.search(text)),_missing(vocabulary,union),single,total-single,
       _missing(pairs,seen_pairs),_maxrun(seq,union),unmet,total*(1-total)*4,weakest,strongest-weakest,
       float(np.mean(peaks<.3)),_ratio(max(0,mixed-1),len(clauses)),all_in_one,weakest-all_in_one,
       math.log1p(len(names)),_missing(names,present),_missing(present,in_focus),speaker_away,math.log1p(len(set(owners)-{''})),
       bool(query_num)or wants_num,_missing(query_num,set().union(*quantities)),bool(query_num and near_num and not query_num&near_num),
       wants_time,wants_time and missing(R._DATE),wants_num and missing(_NUMBER),wants_place and missing(R._LOC),
       bool(_PERSON.search(text)),change,status,_ratio(len(needs)-sum(matches),len(needs)),_ratio(sum(matches)-sum(nearby),len(needs)),
       any(_REVISION.search(s)for s in focal),both_neg,stages,len(distinct_num)>1,len(near_date)>1,
       _ratio(sum(bool(R._QMARK.search(s))for s in focal),len(focal)),_ratio(sum(bool(R._ME.search(s))for s in focal),len(focal)),
       float(cosine[top]),gap,float(cosine.std()),float(alpha@alpha),single-cover[top],float(np.max(peaks-parts[:,top])),
       _missing(vocabulary,best3),total-_cover(vocabulary,best3),n>1 and gap<.03 and bool(words[top]^words[second]),
       float(u[top].astype(float)@u[second].astype(float))if n>1 else 0.,math.log1p(n),
       math.log1p(sum(len(s)for s in contents)/n),_ratio(len((union-close_terms)&vocabulary),len(vocabulary))]
    check(len(values)==len(NAMES)and np.isfinite(values).all(),'new head features')
    return np.asarray(values,float)
def _trusted(question,body,units,question_vector,row_vectors,approved_digest):
    # Copy the fields used below before validating the digest so later mutation
    # of a caller's list or dictionaries cannot change the features in this call.
    check(type(units)in (list,tuple)and all(type(t)is dict for t in units),'expected authorized visible rows')
    items=[{k:r.get(k)for k in ('id','line','text')}for r in units]
    signature,positions,q,u=T10._snapshot(question,body,items,question_vector,row_vectors)
    check(type(approved_digest)is str and re.fullmatch('[a-f0-9]{64}',approved_digest)and
          compare_digest(signature,approved_digest),'approval or row binding changed')
    return positions,q,u,[v['text']for v in items]
def features(question,body,units,question_vector,row_vectors,*,approved_digest):
    _,q,u,texts=_trusted(question,body,units,question_vector,row_vectors,approved_digest)
    return _raw_features(question,texts,q,u)
def base_id(model):
    T10._validate(model)
    return sha256(json.dumps(model,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def validate(model):
    check(model['version']==PROTOCOL and model['features']==list(NAMES)and model['gate']==.5 and
          model['penalty']==25 and re.fullmatch('[0-9a-f]{64}',model['base_id']),'incompatible T13')
    for k in ('coef','mean','scale'):
        a=np.asarray(model[k],float)
        check(a.shape==(len(NAMES),)and np.isfinite(a).all(),'invalid '+k)
        if k=='scale':check(np.min(a)>=.1,'unsafe normalization')
    check(math.isfinite(model['bias']),'invalid intercept')
    return model
def load_model(path,expected_sha256=None):
    raw=Path(path).read_bytes()
    if expected_sha256 is not None:check(sha256(raw).hexdigest()==expected_sha256,'T13 checksum')
    return validate(json.loads(raw))
def combine(b,s):
    check(0<=b<=1 and 0<=s<=1,'invalid risks')
    return float(b+.5*(1-b)*(s-b))
def apply(model,x,base_risk):
    m=validate(model);z=np.asarray(x,float)
    check(z.shape==(len(NAMES),)and np.isfinite(z).all(),'partial feature vector')
    terms=np.clip((z-m['mean'])/m['scale'],-5,5)*m['coef']
    linear=float(m['bias']+terms.sum())
    check(math.isfinite(linear),'invalid score')
    estimate=math.exp(-float(np.logaddexp(0.,-linear)))
    risk=combine(base_risk,estimate)
    return dict(risk=risk,prob=1.-risk,base_risk=float(base_risk),partial=estimate,
                components=dict(zip(NAMES,terms.tolist())),bias=float(m['bias']))
def predict(model,question,body,units,question_vector,row_vectors,*,approved_digest,base_model):
    m=validate(model)
    check(compare_digest(m['base_id'],base_id(base_model)),'unexpected T11.both weights')
    positions,q,u,texts=_trusted(question,body,units,question_vector,row_vectors,approved_digest)
    original=T10._scorer.features(question,body,q,u,positions)
    b=T10._scorer.apply(base_model,original)['risk']
    return apply(m,_raw_features(question,texts,q,u),b)
