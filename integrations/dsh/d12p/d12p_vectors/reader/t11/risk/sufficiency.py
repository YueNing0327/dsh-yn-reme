"""T08b. Offline inference on a single authorized Desktop V2 packet, with no weights from other folds."""
from pathlib import Path
from hashlib import sha256
import json, math, importlib.util
import numpy as np

PARSER='eec8699368876525d0e790ea1782d1a4d283a72d7a22414f77f1c655f3fa8676'
VERSION='support-v2-direct-1'
def check(ok,reason):
    if not ok:raise ValueError(reason)
def _parser():
    p=Path(__file__).resolve().with_name('ranker.py')
    check(sha256(p.read_bytes()).hexdigest()==PARSER,'parser changed')
    spec=importlib.util.spec_from_file_location('_frozen_v2_visible_rows',p)
    r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
    return r
R=_parser()
NAMES=('cosine_peak','cosine_second','cosine_mean','cosine_sd','cosine_gap','cosine_concentration','pair_mean',
       'question_length','row_count','row_length_mean','word_idf_peak','char_peak','word_idf_mean','peak_row_idf',
       'consecutive_peak','context_gain_peak','positive_idf_peak','card_extra_peak','card_char_peak','peak_row_card',
       'time_agreement','time_span','native_keyword_peak','native_vector_peak')
def visible(body):
    """Zero-based physical positions and exact texts to encode, in matched order. No inferred ID convention."""
    records,locations,_=R.parse(body)
    lines=body.split('\n')
    result=[]
    for record,(path,_) in zip(records,locations,strict=True):
        i=record.line;j=i
        if path.endswith('.jsonl'):
            while j+1<len(lines):
                nxt=lines[j+1]
                if nxt in (R._RECENT,R._CARD,R._CONTRACT)or nxt.startswith('==========')or R._JSON_ROLE.fullmatch(nxt):break
                if not nxt and (j+2==len(lines)or lines[j+2]in (R._RECENT,R._CARD,R._CONTRACT)or lines[j+2].startswith('==========')):break
                j+=1
        result.append((i,'\n'.join(lines[i:j+1])))
    check(result,'no explicit user observations')
    return result
def features(question,body,question_vector,row_vectors,lines):
    records,_,notes=R.parse(body)
    positions=list(lines)
    check(records and all(type(i)is int for i in positions)and positions==[r.line for r in records],'expected aligned visible rows')
    q=np.asarray(question_vector,float);u=np.asarray(row_vectors,float)
    check(q.ndim==1 and q.size and u.shape==(len(records),len(q))and np.isfinite(u).all()and np.isfinite(q).all(),'vector shape')
    norm=np.linalg.norm(u,axis=1,keepdims=True);qn=np.linalg.norm(q)
    check(np.isfinite(norm).all()and np.isfinite(qn)and np.min(norm)>1e-7 and qn>1e-7,'bad embedding normalization')
    u=u/norm;cos=u@(q/qn)
    k=int(np.argmax(cos));n=len(cos);peak=cos[k];second=np.sort(cos)[-min(2,n)]
    focus=np.exp((cos-peak)*10);focus/=focus.sum()
    center=u.sum(axis=0);pairs=(center@center-n)/(n*(n-1))if n>1 else 0.
    mat=np.array(R.matrix(question,records,notes)[0],float)
    check(mat.shape==(n,68)and np.isfinite(mat).all(),'feature schema')
    def col(name):return mat[:,R.FEATURES.index(name)]
    def high(name):return col(name).max()
    values=[peak,second,cos.mean(),cos.std(),peak-second,focus@focus,pairs,
            col('question_length_log')[0],math.log1p(n),col('length_log').mean(),high('query_idf_cover'),
            high('char_cover'),col('query_idf_cover').mean(),col('query_idf_cover')[k],high('paired_words'),
            high('context_gain'),high('positive_card_idf'),high('new_card_terms'),high('card_char_cover'),
            col('positive_card_idf')[k],high('time_match'),high('distance_to_latest'),high('keyword'),high('vector')]
    check(len(values)==len(NAMES)==24 and np.isfinite(values).all(),'undefined features')
    return np.asarray(values,float)
def validate(model):
    check(model['version']==VERSION and model['parser']==PARSER and model['features']==list(NAMES),'incompatible T08b')
    for name in ('weight','mean','scale'):
        z=np.asarray(model[name],float)
        check(z.shape==(len(NAMES),)and np.isfinite(z).all()and (name!='scale'or (z>0).all()),'invalid field '+name)
    check(type(model['dim'])is int and model['dim']>0 and math.isfinite(model['bias']),'invalid metadata')
    return model
def load_model(path,expected_sha256=None,encoder_sha256=None):
    raw=Path(path).read_bytes()
    if expected_sha256 is not None:check(sha256(raw).hexdigest()==expected_sha256,'wrong T08b parameters')
    model=validate(json.loads(raw))
    if encoder_sha256 is not None:check(model['encoder_sha256']==encoder_sha256,'incompatible encoding')
    return model
def apply(model,x):
    validate(model)
    x=np.asarray(x,float)
    check(x.shape==(len(NAMES),)and np.isfinite(x).all(),'invalid summary')
    score=float((x-model['mean'])/model['scale']@model['weight']+model['bias'])
    check(math.isfinite(score),'non-finite score')
    prob=math.exp(-float(np.logaddexp(0.,-score)))
    return dict(prob=prob,risk=1.-prob)
def predict(model,question,body,question_vector,row_vectors,lines):
    check(np.shape(question_vector)==(model['dim'],),'incompatible encoder dimension')
    return apply(model,features(question,body,question_vector,row_vectors,lines))
