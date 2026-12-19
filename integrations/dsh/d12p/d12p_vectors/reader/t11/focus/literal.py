"""Portable V2 visible-row ranking. No I/O except explicitly requested model loading."""
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path, PureWindowsPath
from typing import NamedTuple

FORMAT = 'visible-pairwise-1'
VERSION = 'visible-features-1'
_SCORE = r'-?\d+\.\d{4}'
_HEADER = re.compile(r'========== (.+):([1-9]\d{0,8})-([1-9]\d{0,8}) \[(?:original|score=('+
                     _SCORE+r')(?: vector=('+_SCORE+r'|-) keyword=('+_SCORE+
                     r'|-))?)\]( \[后续更新·以此为准\])? ==========')
_JSON_ROLE = re.compile(r'^\[(user|assistant|system)(?: @ ([^\]\n]{10,48}))?\] (.+)')
_MARKDOWN_USER = re.compile(r'^\[([^\]\n]{10,48})\] 用户：(.+)')
_DIALOG_ID = re.compile(r'session/dialog/(D[1-9]\d*)\.jsonl')
_TURN_ID = re.compile(r'daily/\d{4}-\d\d-\d\d/ornn-(\d+)\.md')
_SPEAKER = re.compile(r"^([^:\n]{1,40}):\s+(.+)",re.S)
_HEAD, _RECENT, _CARD, _CONTRACT = ('【相关记忆】','【最近对话】','【作答核对】','【作答契约】')


class Visible(NamedTuple):
    line: int
    owner: str
    content: str
    image: str
    clock: int | None
    block: int
    updated: bool
    recent: bool
    fused: float | None
    vector: float | None
    keyword: float | None


def _check(condition, msg):
    if not condition:
        raise ValueError(msg)


def _clock(raw):
    if raw is None:
        return None
    value = datetime.fromisoformat(raw)
    _check(value.utcoffset() is not None, "undetermined local time")
    return int(value.timestamp())


def parse(body):
    """Yield only visible user starts and independent location metadata; never infer a source from content."""
    _check(isinstance(body,str) and '\r' not in body and '\x00' not in body,'expected a complete LF-delimited packet')
    lines=body.split('\n')
    _check(lines[0]==_HEAD and lines.count(_HEAD)==1 and lines.count(_CONTRACT)==1 and
           lines.count(_CARD)<=1 and lines.count(_RECENT)<=1,'ambiguous V2 layout')
    contract=lines.index(_CONTRACT)
    card=lines.index(_CARD)if _CARD in lines else contract
    recent=lines.index(_RECENT)if _RECENT in lines else card
    _check(0<recent<=card<=contract<len(lines)-1 and not lines[card-1] and not lines[contract-1],'invalid V2 order')
    notes=[v.partition('：')[2]for v in lines[card:contract] if v.startswith(('·眼下话头对应：','·须一并说到：'))]
    heads=[]
    for n in range(1,card):
        if lines[n].startswith('=========='):
            m=_HEADER.fullmatch(lines[n])
            _check(m is not None and int(m[2])<=int(m[3]),'invalid block header')
            path=m[1]
            _check(not PureWindowsPath(path).anchor and '\\' not in path and ':' not in path and
                   not path.startswith('~') and not any(z in ('','.','..')for z in path.split('/')),'invalid path')
            heads.append((n,m))
    _check(heads and heads[0][0]==1 and (recent==card or any(n==recent+1 for n,m in heads)), 'missing memory headers')
    records=[];locations=[]
    for k,(n,m) in enumerate(heads):
        start,stop=n+1,(heads[k+1][0] if k+1<len(heads) else card)
        if n<recent<stop:
            stop=recent
        _check(start<stop and not lines[stop-1], 'invalid record boundary')
        scores=tuple(None if v in (None,'-')else float(v) for v in (m[4],m[5],m[6]))
        _check(all(x is None or math.isfinite(x)for x in scores),'invalid scores')
        path=m[1]
        def add(pos,raw,stamp,location,can_name):
            named=_SPEAKER.fullmatch(raw)if can_name else None
            who,text=(named[1],named[2])if named else ('',raw)
            text,sep,image=text.partition(' [Image: ')
            records.append(Visible(pos,who,text,image.rstrip(']') if sep else '',_clock(stamp),
                                   k,bool(m[7]),n>recent,*scores))
            locations.append(location)
        if path.endswith('.jsonl'):
            tagged=[(j,_JSON_ROLE.fullmatch(lines[j]))for j in range(start,stop)]
            tagged=[(j,a)for j,a in tagged if a]
            _check(len(tagged)==int(m[3])-int(m[2])+1 and tagged[0][0]==start,'ambiguous transcript or truncated role')
            for offset,(j,match) in enumerate(tagged):
                if match[1]=='user':
                    # Transcript text can span several physical lines. The header
                    # range authenticated the number of roles before this join.
                    until=tagged[offset+1][0] if offset+1<len(tagged) else stop-1
                    content='\n'.join([match[3]]+lines[j+1:until])
                    add(j,content,match[2],(path,int(m[2])+offset),True)
        elif path.endswith('.md'):
            pos=start
            if lines[pos].startswith('#'):
                pos+=1
            while pos<stop and not lines[pos]:
                pos+=1
            match=_MARKDOWN_USER.fullmatch(lines[pos])if pos<stop else None
            if match:
                add(pos,match[2],match[1],(path,int(m[2])),False)
    _check(len(locations)==len(set(locations)),'ambiguous repeated user source')
    return records,locations,' '.join(notes)


def historical_ids(locations):
    ids=[]
    for path,n in locations:
        if (m:=_DIALOG_ID.fullmatch(path)):
            ids.append(f'{m[1]}:{n}')
        elif (m:=_TURN_ID.fullmatch(path)):
            ids.append(int(m[1]))
        else:
            raise ValueError('no verified ID convention; use rank_lines or rank_authorized')
    _check(len(set(ids))==len(ids),'ambiguous source identity')
    return ids


_WORD=re.compile(r"[a-z\u00c0-\u024f]+(?:'[a-z]+)?|[0-9]+|[\u3400-\u9fff]+")
_IGNORE=frozenset("a an the and at after before me of my has had have her his their their our in as an was were would could should to which do did i it she he we they is are was this that said been does from for on how what when where who why you your with if or be she its so tell about can".split())
_CSTOP=frozenset("什么 怎么 请问 多少 之前 那个 这个 一下 还是 我的 你的 那个 时候 现在 到底 就是 之前 有没有 还有 这是 那是 然后 那些 这次 什么 能不 不能 记得 我要 我们 你们 可以 帮我".split())
_DATE=re.compile(r'\b(?:today|yesterday|tomorrow|tonight|next|last|ago|(?:mon|tues|wednes|thurs|fri|satur|sun)day|january|february|march|april|may|june|july|august|september|october|november|december|(?:19|20)\d\d)\b|[今昨明后前]天|[去明今]年|[昨今明]晚|[这下上本]个?[月周]|[周月][一二三四五六日天末]|[一二三四五六七八九十\d][年日号月点]|\d+:\d+')
_QTIME=re.compile(r'\b(?:when|date|month|year|day|time|ago|long|week)\b|时间|多久|哪天|哪年|几号|几点|几月|哪一[天年月]|什么时候|星期几|周几|何时')
_NUM=re.compile(r'\d+|[一二三四五六七八九十百千万零两]+(?=[个本元块人名张份次套笔年月天只条])|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand)\b')
_QNUM=re.compile(r'\b(?:number|price|cost|how much|how many|amount|total|age)\b|多少|几[人次份张条个名块元套]|一共|总共|总数|合计|价格|费用|算算')
_PLANS=re.compile(r"\b(?:plan\w*|going to|hope\w*|will|might|maybe|want\w*|intend\w*|would)\b|打算|计划|准备|想要|可能|预计|回头|下次|考虑|等到|打算|以后")
_DONE=re.compile(r"\b(?:already|finished|completed|received|bought|paid|actually|did|went|done|got)\b|已经|完了|好了|收到了|有过|买了|去了|收到|确定|成功|交了|过了")
_NEG=re.compile(r"\b(?:never|not|no|cancel\w*|instead|without|\w+n't)\b|没|别再|取消|不再|不要|并非|还未|改了|换了|改成|换成|更正|原来")
_ME=re.compile(r"\b(?:i|we|our|my|i'm|i've|us|mine)\b|我|咱")
_YOU=re.compile(r"\b(?:you|your|yours|you're)\b|你|您")
_QMARK=re.compile(r"[?？]|^(?:which|what|do you|how|when|why|where|would you|did you)\b|吗[！。]?$")
_LOC=re.compile(r"\b(?:at|in|near|moved|inside|from|visited|to|by|into)\b|在|放到|搬去|地址|位置|旁边|附近|路口|地方")
_QLOC=re.compile(r"\b(?:where|place|location)\b|哪里|哪儿|在哪|什么地方|地点|地址")


def _norm(s):
    return unicodedata.normalize('NFKC',s).casefold().replace('’',"'")
def _stem(w):
    w=w.removesuffix("'s")
    if len(w)>4 and w.endswith('ies'):return w[:-3]+'y'
    for suffix in ('ing','ed','s'):
        if w.endswith(suffix) and len(w)>len(suffix)+3 and not w.endswith(('ss','us')):
            core=w[:-len(suffix)]
            return core[:-1]if len(core)>3 and core[-1]==core[-2] else core
    return w
def _terms(s):
    terms=[]
    for w in _WORD.findall(s):
        if '\u3400'<=w[0]<='\u9fff':
            terms.extend(w[i:i+2]for i in range(max(1,len(w)-1)) if w[i:i+2]not in _CSTOP)
        elif w not in _IGNORE:
            terms.append(_stem(w))
    return terms
def _grams(s):
    result=set()
    for w in _WORD.findall(s):
        if w in _IGNORE:continue
        k=2 if '\u3400'<=w[0]<='\u9fff' else 3
        result.update(w[i:i+k]for i in range(max(1,len(w)-k+1)))
    return result
def _pairs(t):return set(zip(t,t[1:]))
def _ratio(a,b):return a/b if b else 0.
def _cover(target,doc):return _ratio(len(target & doc),len(target))
def _orders(values):return sorted(range(len(values)),key=values.__getitem__,reverse=True)
def _relative(values):
    # Equal values share a rank. Stable order breaks only final ties.
    maximum=max(values)
    positions={}
    for pos,i in enumerate(_orders(values),1):positions.setdefault(values[i],pos)
    return [1/positions[v]for v in values],[maximum-v for v in values]
def _bm25(terms,documents):
    n=len(documents);tf=list(map(Counter,documents));df=Counter()
    for c in tf:df.update(c.keys())
    idf={t:math.log(1+(n-df[t]+.5)/(df[t]+.5))for t in sorted(terms)}
    avg=sum(map(len,documents))/n or 1.
    scores=[];cov=[]
    for words,c in zip(documents,tf):
        adjust=1.2*(.25+.75*len(words)/avg)
        scores.append(sum(v*2.2*c[t]/(c[t]+adjust) for t,v in idf.items()if t in c))
        cov.append(_ratio(sum(v for t,v in idf.items()if t in c),sum(idf.values())))
    return scores,cov
def _signals(s):
    return [int(bool(p.search(s))) for p in (_DATE,_NUM,_PLANS,_DONE,_NEG,_ME,_YOU,_QMARK,_LOC)]


FEATURES=(
    'fused','vector','keyword','scored','has_vector','has_keyword','updated','recent',
    'fused_rr','vector_rr','keyword_rr','fused_gap','vector_gap',
    'query_cover','query_idf_cover','query_bm25','bm25_rr','bm25_gap','paired_words','char_cover',
    'chars_rr','matched_terms','jaccard','length_log','words_log','question_length_log',
    'speaker_named','other_speaker_named','first_person_named','addressee_named','speech_name_mention',
    'positive_card_cover','positive_card_idf','positive_card_bm25','card_rr','new_card_terms','card_char_cover',
    'voice_time','voice_number','future','past','negation','first_person','second_person','question','place',
    'time_match','quantity_match','place_match','plan_match','negative_match','shared_numbers',
    'block_size','position_in_block','block_idf','block_best_idf','relative_in_block',
    'prior_query','next_query','prior_named','next_named','prior_question','context_gain',
    'display_fraction','clock_fraction','distance_to_latest','image_overlap','within_block_neighbors',
)


def matrix(question,records,card):
    _check(isinstance(question,str) and question.strip(),'missing question')
    if not records:return [],[],[],[]
    n=len(records);q=_norm(question);ct=_norm(card)
    speakers=[_norm(r.owner).strip()for r in records]
    name_set={s for s in speakers if s and re.search(r'(?<!\w)'+re.escape(s)+r'(?!\w)',q)}
    named=[int(w in name_set)for w in speakers]
    without_names=q
    for w in sorted(name_set,key=lambda s:(-len(s),s)):
        without_names=re.sub(r'(?<!\w)'+re.escape(w)+r"(?:'s)?(?!\w)",' ',without_names)
    qt=_terms(without_names);qset=set(qt);qp=_pairs(qt);qg=_grams(without_names)
    qnums=set(_NUM.findall(q))
    cardset=set(_terms(ct));cg=_grams(ct)
    raw=[_norm(v.content)for v in records]
    docs=[_terms(s)for s in raw];sets=list(map(set,docs))
    grams=[_grams(s)for s in raw]
    signals=list(map(_signals,raw))
    scores,cov=_bm25(qset,docs)
    positive,ccov=_bm25(cardset,docs)
    gramcov=[_cover(qg,g)for g in grams]
    br,bg=_relative(scores);pr,_=_relative(positive);charrr,_=_relative(gramcov)
    num=lambda x: x if x is not None else 0.
    vals=lambda k:[getattr(v,k) if getattr(v,k)is not None else -1e4 for v in records]
    fv=vals("fused");vv=vals("vector");kv=vals("keyword")
    fr,fg=_relative(fv);vr,vg=_relative(vv);kr,_=_relative(kv)
    keys=sorted({z.clock for z in records if z.clock is not None})
    timerank={t:k/max(1,len(keys)-1)for k,t in enumerate(keys)}
    grp={}
    for i,v in enumerate(records):grp.setdefault(v.block,[]).append(i)
    block_docs={k:[t for i in g for t in docs[i]]for k,g in grp.items()}
    block_idf=dict(zip(grp,_bm25(qset,list(block_docs.values()))[1]))
    x=[];rule=[]
    for i,r in enumerate(records):
        d=sets[i];text=raw[i];sig=signals[i]
        matched=d&qset
        group=grp[r.block];maxc=max(cov[j]for j in group)
        j0=i-1 if i>0 and records[i-1].block==r.block else None
        j1=i+1 if i<n-1 and records[i+1].block==r.block else None
        neighbors=[j for j in (j0,j1) if j is not None]
        extra=set().union(*(sets[j]for j in neighbors))
        v0=lambda items,k:items[k] if k is not None else 0
        row=[
            num(r.fused),num(r.vector),num(r.keyword),r.fused is not None,r.vector is not None,r.keyword is not None,r.updated,r.recent,
            fr[i] if r.fused is not None else 0,vr[i] if r.vector is not None else 0,kr[i] if r.keyword is not None else 0,
            fg[i] if r.fused is not None else 0,vg[i] if r.vector is not None else 0,
            _cover(qset,d),cov[i],scores[i],br[i] if scores[i]>0 else 0,bg[i],_cover(qp,_pairs(docs[i])),gramcov[i],
            charrr[i]if gramcov[i]else 0,len(matched),_ratio(len(matched),len(qset|d)),math.log1p(len(text)),math.log1p(len(docs[i])),math.log1p(len(qt)),
            named[i],bool(name_set)and not named[i],named[i]*sig[5],bool(name_set)and not named[i]and sig[6],any(s in text for s in name_set),
            _cover(cardset,d),ccov[i],positive[i],pr[i]if positive[i]else 0,_cover(cardset-qset,d),_cover(cg,grams[i]),
            *sig,bool(_QTIME.search(q))and sig[0],bool(_QNUM.search(q))and sig[1],bool(_QLOC.search(q))and sig[8],
            bool(_PLANS.search(q))and sig[2],bool(_NEG.search(q))and sig[4],_cover(qnums,set(_NUM.findall(text))),
            len(group),group.index(i)/max(1,len(group)-1),block_idf[r.block],maxc,cov[i]-maxc,
            v0(cov,j0),v0(cov,j1),v0(named,j0),v0(named,j1),signals[j0][7]if j0 is not None else 0,_cover(qset,extra-d),
            i/max(1,n-1),timerank.get(r.clock,.5),math.log1p((keys[-1]-r.clock)/86400)if r.clock is not None else 0,
            _cover(qset,set(_terms(_norm(r.image)))),len(neighbors)]
        _check(len(row)==len(FEATURES),'feature count')
        x.append([round(float(a),7)for a in row])
        # Reciprocal-rank fusion over independent, available signals. k=4 gives
        # weaker secondary ranks a voice in both short and long packets.
        rrf=lambda reciprocal,active: 1/(4+1/reciprocal) if active else 0
        rule.append(2*rrf(br[i],scores[i]>0)+rrf(charrr[i],gramcov[i]>0)+rrf(fr[i],r.fused is not None)
                    +rrf(pr[i],positive[i]>0)+named[i]/5)
    return x,rule,scores,vv


def validate_model(model):
    _check(isinstance(model,dict)and model.get('format')==FORMAT and model.get('version')==VERSION and
           model.get('features')==list(FEATURES),'incompatible model')
    trees=model.get('trees')
    _check(isinstance(trees,list) and 0<len(trees)<=256 and model['rate']==.1,'unsupported tree count/rate')
    for nodes in trees:
        _check(type(nodes)is list and 0<len(nodes)<=127, 'invalid tree')
        seen=set()
        for index,node in enumerate(nodes):
            _check(type(node)is list and len(node)in(1,4) and all(type(v)in(int,float) and math.isfinite(v)for v in node),'invalid node')
            if len(node)==4:
                _check(type(node[0])is int and 0<=node[0]<len(FEATURES),'invalid feature')
                for child in node[2:]:
                    _check(type(child)is int and index<child<len(nodes) and child not in seen,'invalid tree topology')
                    seen.add(child)
        _check(seen==set(range(1,len(nodes))),'unreachable node')
    return model


def load_model(path,expected_sha256=None):
    raw=Path(path).read_bytes()
    if expected_sha256 is not None:
        _check(hashlib.sha256(raw).hexdigest()==expected_sha256,'model digest')
    return validate_model(json.loads(raw))


def predict(model,x):
    _check(model['format']==FORMAT and model['version']==VERSION and model['features']==list(FEATURES),'incompatible model')
    out=[]
    for features in x:
        _check(len(features)==len(FEATURES) and all(math.isfinite(v) for v in features),'feature schema')
        score=0.
        for tree in model['trees']:
            ptr=0
            while len(tree[ptr])==4:
                f,b,l,r=tree[ptr]
                nxt=l if features[f]<=b else r
                _check(nxt>ptr and nxt<len(tree),'invalid model path')
                ptr=nxt
            score+=tree[ptr][0]*model['rate']
        _check(math.isfinite(score),'invalid score')
        out.append(score)
    return out


def _output(question,data,ids,model):
    records,_,card=data
    _check(all(type(i) in (int,str)and (i>=0 if type(i)is int else i.strip())for i in ids)
           and len(ids)==len(set(ids))==len(records),'invalid or duplicate identity')
    x,rule,bm25,vec=matrix(question,records,card)
    scores=predict(model,x) if model is not None else rule
    ordered=lambda vals:[ids[k]for k in _orders(vals)]
    return dict(ids=ids,lines=[u.line for u in records],order=ordered(scores),rule=ordered(rule),
                bm25=ordered(bm25),vector_block=ordered(vec),scores=scores)


def rank_lines(question,body,model=None):
    """IDs are physical 0-based line numbers in this body, never persistent source IDs."""
    data=parse(body)
    return _output(question,data,[r.line for r in data[0]],model)


def rank_authorized(question,body,source_by_line,model=None):
    """Caller supplies a complete, already authorized one-to-one line-to-ID map."""
    data=parse(body);physical=[r.line for r in data[0]]
    _check(type(source_by_line)is dict and all(type(v)is int for v in source_by_line)
           and set(physical)==set(source_by_line),'unverified or unexpected source line')
    return _output(question,data,[source_by_line[i]for i in physical],model)


def rank(question,body,model=None):
    """Frozen research adapters only. For other paths use rank_lines or rank_authorized."""
    data=parse(body)
    return _output(question,data,historical_ids(data[1]),model)
