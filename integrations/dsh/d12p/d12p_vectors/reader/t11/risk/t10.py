"""Frozen T10 scoring on an independently authorized V2 body and verified restored rows."""
from pathlib import Path
from hashlib import sha256
from hmac import compare_digest
import importlib.util,json,re
import numpy as np

HEAD='53d2f0c46cc1ac98e36755fa3a5bd9c77c3e75000ecedea01ec5bf8ec8d6f813'
PROTOCOL='authorized-visible-continuations-v1'
def _check(condition,reason):
    if not condition:raise ValueError(reason)
def _load_features():
    p=Path(__file__).resolve().with_name('sufficiency.py')
    _check(sha256(p.read_bytes()).hexdigest()==HEAD,'aggregation code changed')
    spec=importlib.util.spec_from_file_location('_frozen_visible_support',p)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module
_scorer=_load_features()
def _hash(value):
    return sha256(value.encode('utf-8')if isinstance(value,str)else value).hexdigest()
def _vectors(value,shape):
    v=np.asarray(value)
    _check(v.dtype.kind=='f'and v.dtype.itemsize in (4,8)and v.shape==shape,'wrong dimensions or vector dtype')
    v=np.array(v,dtype='<f4',order='C',copy=True)
    _check(np.isfinite(v).all(),'non-finite embedding')
    n=np.linalg.norm(v.astype(float),axis=-1)
    _check(np.all(np.abs(n-1.)<.005),'expected L2-normalized input')
    v.setflags(write=False)
    return v
def _snapshot(question,body,units,question_vector,row_vectors):
    _check(type(question)is str and question.strip()and type(body)is str,'question and full V2 body required')
    visible=_scorer.visible(body)
    _check(type(units)in (list,tuple)and len(units)==len(visible),'missing visible user rows')
    ids=set();positions=[];per=[]
    q=_vectors(question_vector,(1024,));u=_vectors(row_vectors,(len(units),1024))
    for j,(row,(pos,head))in enumerate(zip(units,visible,strict=True)):
        _check(type(row)is dict,'missing row fields')
        line=row.get('line');uid=row.get('id');text=row.get('text')
        _check(type(line)is int and pos==line,'user head order')
        _check((type(uid)is int and uid>=0 or type(uid)is str and uid.strip())and uid not in ids,'duplicate or invalid source')
        _check(type(text)is str and text.startswith(head)and '\r'not in text and '\x00'not in text,'inconsistent user head')
        _check(text==head or _scorer.R._MARKDOWN_USER.fullmatch(head),'only approved user markdown continuations are supported')
        ids.add(uid);positions.append(line)
        per.append([uid,line,_hash(text),_hash(u[j].tobytes())])
    binding=[PROTOCOL,_hash(question),_hash(body),_hash(q.tobytes()),per]
    signature=_hash(json.dumps(binding,ensure_ascii=False,separators=(',',':'),allow_nan=False))
    return signature,positions,q,u
def fingerprint(question,body,units,question_vector,row_vectors):
    """Compute in the trusted host only after verifying live scope, proof and text-to-vector binding."""
    return _snapshot(question,body,units,question_vector,row_vectors)[0]
def features(question,body,units,question_vector,row_vectors,*,approved_digest):
    signature,positions,q,u=_snapshot(question,body,units,question_vector,row_vectors)
    _check(type(approved_digest)is str and re.fullmatch('[0-9a-f]{64}',approved_digest)
           and compare_digest(signature,approved_digest),'unapproved or changed evidence')
    # Reuse the old native body and all 24 T08b statistics, without splicing or rewriting it.
    return _scorer.features(question,body,q,u,positions)
def _validate(model):
    _scorer.validate(model)
    _check(model.get('protocol')==PROTOCOL and model['dim']==1024 and model.get('aggregation')==HEAD,'wrong T10 version')
    return model
def load_model(path,expected_sha256=None,encoder_sha256=None):
    return _validate(_scorer.load_model(path,expected_sha256,encoder_sha256))
def predict(model,question,body,units,question_vector,row_vectors,*,approved_digest):
    """Return P(sufficient) and its complement. No retrieval or reader action is triggered."""
    x=features(question,body,units,question_vector,row_vectors,approved_digest=approved_digest)
    return _scorer.apply(_validate(model),x)
