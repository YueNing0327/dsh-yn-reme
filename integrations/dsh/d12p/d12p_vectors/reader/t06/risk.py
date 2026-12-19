"""Stateless Desktop V2 risk ranking. Inputs are the current question and authorized body only."""
from collections import Counter
import json,math,re,unicodedata
from pathlib import Path
VERSION='T06-v1'
# Closed language lists, no corpus dictionary, raw word indicators or benchmark categories.
STOP=set('a an the of to on in at for or and but this that is are were was do does did be would could can about have has had their his her him he she it they you your my i we what when who how why where which as from with as by'.split())
WEAK=set('我你他她它的在是中到于了有和就都也着去来个这那要呢吗啊么啥把跟')
HAN=re.compile(r'[\u3400-\u9fff]+')
RUNS=re.compile(r'[a-z]+(?:\'[a-z]+)?|\d+|[\u3400-\u9fff]+')
NUM=re.compile(r'\d+(?:\.\d+)?')
DATE=re.compile(r'\d{4}[-/.年]\d{1,2}|(?:\d+|[一二三四五六七八九十几两])(?:年|月|日|周|点|天)|[上这下]周|[昨今明]天|前天|后天|去年|今年|明年|\b(?:yesterday|tomorrow|today|last|week|month|year|days?|ago|before|after|january|february|march|april|may|june|july|august|september|october|november|december)\b')
NEG=re.compile(r'不|没|别|否则|并非|取消|改成|尚未|不能|未定|换成|拒绝|仅限|\b(?:no|never|none|not|without|cancelled|instead)\b|n\'t\b')
UNCERTAIN=re.compile(r'可能|打算|想要|安排|考虑|建议|计划|准备|如果|或许|也许|好像|估计|应该|记得|还是|\b(?:may|might|consider|should|could|hope|wish|plan|planning|maybe|believe|think|seems|trying|if)\b')
JOIN=re.compile(r'，|、|[,;；]|以及|并且|还有|分别|一起|之间|同时|除了|\b(?:and|or|both|between|during|besides|including)\b')
QUOTED=re.compile(r'["“”‘’《》「」]')
TS=re.compile(r'^\[(?:user @ )?\d{4}-\d\d-\d\dT[^\]]+\]\s*')
HEADER=re.compile(r'^========== .*? \[([^\]]+)\](?: \[([^\]]+)\])? ==========$')
META=re.compile(r'(?<!\w)(score|vector|keyword)=(-?\d+(?:\.\d+)?)')
def normalize(s):return unicodedata.normalize('NFKC',s).casefold()
def terms(s):
    a=[]
    for m in RUNS.finditer(s):
        t=m[0]
        if HAN.fullmatch(t):
            a.extend(x for x in t if x not in WEAK)
            a.extend(t[k:k+2]for k in range(len(t)-1)if not (t[k] in WEAK and t[k+1]in WEAK))
        elif t not in STOP:a.append(t)
    return a
def ngrams(s):
    t=''.join(RUNS.findall(s))
    return {t[i:i+3]for i in range(len(t)-2)}
def ratio(x,n):return x/n if n else 0.
def base_features(text):
    w=terms(text)
    return dict(chars=len(text),units=len(w),distinct=len(set(w)),repeat=len(w)-len(set(w)),
        numeric=len(NUM.findall(text)),date=len(DATE.findall(text)),negation=len(NEG.findall(text)),
        uncertain=len(UNCERTAIN.findall(text)),links=len(JOIN.findall(text)),quotes=len(QUOTED.findall(text)),
        clauses=len(re.findall(r'[。!?！？\.]',text)),longest=max(map(len,w),default=0))
def question_only(question):
    if not isinstance(question,str) or not question.strip():raise ValueError('missing question')
    return {'q_'+k:float(v) for k,v in base_features(normalize(question)).items()}
def parse_body(body):
    if not isinstance(body,str)or not body.strip():raise ValueError('missing body')
    seq=[];cards=[];head=[];recent=False;card=False;meta=[]
    for s in body.splitlines():
        if s=='【作答契约】':break
        if s=='【作答核对】':card=True;continue
        if s=='【最近对话】':recent=True;continue
        if not s.strip()or s=='【相关记忆】':continue
        if card:
            cards.append(s)
            continue
        if s.startswith('=========='):
            h=HEADER.fullmatch(s)
            if not h:raise ValueError('unsupported source header')
            score={k:float(v)for k,v in META.findall(h[1])}
            meta.append((score,bool(h[2]),recent))
            continue
        # Strip technical timestamps and retain only conversational words.
        row=normalize(TS.sub('',s).strip())
        if row:seq.append((row,len(meta),recent))
    return seq,meta,cards
def extract(question,body):
    f=question_only(question);q=normalize(question)
    seq,meta,cards=parse_body(body)
    clean='\n'.join(row for row,_,_ in seq)
    f.update({'d_'+k:v for k,v in base_features(clean).items()})
    f.update(rows=len(seq),blocks=len(meta),recent_blocks=sum(z[2]for z in meta),updates=sum(z[1]for z in meta))
    cue=normalize('\n'.join(cards))
    f.update(cue_chars=len(cue),cue_count=len(cards),cue_must=int('须一并说到'in cue),cue_link=int('眼下话头对应'in cue),
            cue_nums=len(NUM.findall(cue)),cue_dates=len(DATE.findall(cue)))
    for name in ['score','vector','keyword']:
        vals=[scores[name]for scores,_,_ in meta if name in scores]
        f['missing_'+name]=len(meta)-len(vals)
        ordered=sorted(vals,reverse=True)
        f['max_'+name]=max(vals,default=0)
        f['mean_'+name]=ratio(sum(vals),len(vals))
        f['gap_'+name]=ordered[0]-ordered[1]if len(ordered)>1 else 0
        f['spread_'+name]=max(vals,default=0)-min(vals,default=0)
    qterms=set(terms(q));grams=ngrams(q);nums=set(NUM.findall(q))
    f['cue_overlap']=ratio(len(qterms.intersection(terms(cue))),len(qterms))
    f['number_coverage']=ratio(len(nums.intersection(NUM.findall(clean))),len(nums))
    observed=Counter();byblock={};scores=[];lengths=[]
    for row,k,recent in seq:
        u=set(terms(row));common=qterms&u;observed.update(common)
        byblock.setdefault(k,set()).update(common)
        grams2=ngrams(row)
        scores.append((ratio(len(common),len(qterms)),ratio(len(common),len(u)),
                       ratio(len(common),len(qterms|u)),ratio(len(grams&grams2),len(grams)),
                       recent,bool(NEG.search(row)),bool(UNCERTAIN.search(row)),bool(DATE.search(row))))
        lengths.append(len(row))
    f['row_max']=max(lengths,default=0)
    f['row_mean']=ratio(sum(lengths),len(lengths))
    f['package_coverage']=ratio(len(observed),len(qterms))
    f['unique_coverage']=ratio(sum(x==1 for x in observed.values()),len(qterms))
    f['repeated_coverage']=ratio(sum(x>2 for x in observed.values()),len(qterms))
    f['mean_hits']=ratio(sum(observed.values()),len(qterms))
    f['block_coverage']=max((ratio(len(items),len(qterms))for items in byblock.values()),default=0.)
    f['occupied_blocks']=sum(bool(z)for z in byblock.values())
    f['shared_blocks']=sum(len(z)>1 for z in byblock.values())
    for i,name in enumerate(('coverage','precision','jaccard','trigram')):
        vals=sorted((s[i]for s in scores),reverse=True)
        f['best_'+name]=max(vals,default=0)
        f['gap_'+name]=vals[0]-vals[1]if len(vals)>1 else 0
        f['average_'+name]=ratio(sum(vals),len(vals))
        f['mean3_'+name]=ratio(sum(vals[:3]),min(3,len(vals)))
    for i,name in enumerate(('recent','negative','plan','dated'),4):
        f[name+'_coverage']=max((s[0]for s in scores if s[i]),default=0)
    f['distributed_gap']=f['package_coverage']-f['best_coverage']
    f['hit_rows']=sum(s[0]>0 for s in scores)
    f['half_rows']=sum(s[0]>=.5 for s in scores)
    assert all(math.isfinite(x)for x in f.values())
    return {k:round(float(v),9)for k,v in f.items()}
def load_model(path):
    model=json.loads(Path(path).read_bytes())
    if model.get('version')!=VERSION or not model.get('features') or not model.get('trees'):raise ValueError('unsupported model')
    return model
def score_vector(model,row):
    z=model['base']
    for tree in model['trees']:
        node=tree
        while isinstance(node,list):
            j,threshold,left,right=node
            node=left if row[j]<=threshold else right
        z+=node
    return 1/(1+math.exp(-z))
def predict(model,question,body):
    """Numeric score only, no access to any other turn or data. Caller enforces authorization."""
    f=question_only(question)if model['variant']=='question'else extract(question,body)
    return score_vector(model,[f[name]for name in model['features']])
