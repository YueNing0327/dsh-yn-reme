"""T13 offline shadows for complete Desktop V2 packets. One input, shared feature extraction."""
from pathlib import Path
import hashlib,json,importlib.util
import numpy as np
ROOT=Path(__file__).resolve().parent
VERSION='desktop-v2-t13-retain-shadow'
def ensure(ok,message):
    if not ok:raise ValueError(message)
def verify():
    m=json.loads((ROOT/'files.json').read_bytes())
    ensure(m['version']==VERSION,'wrong version')
    for f,h in m['sha256'].items():
        ensure(hashlib.sha256((ROOT/f).read_bytes()).hexdigest()==h,'component mismatch')
    return m['sha256']
FILES=verify()
def load(path):
    spec=importlib.util.spec_from_file_location('_public_'+Path(path).stem,ROOT/path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
ranker=load('focus/span_rank.py')
risk=load('risk/t10.py')
ENCODER=ranker.ENCODER
previous=('T10','T11','P10','P11','F10','F11')
MODELS=previous+('T13',)
retain=load('focus/retain_rank.py')
partial=load('risk/partial.py')
def _prepare(question,body,source_by_line,proof,*,approved_digest,cutoff,domain):
    ensure(type(domain)is str and domain.strip() and type(proof)is dict and
           proof.get('scope',{}).get('domain',domain)==domain,'unverified domain')
    ensure(type(source_by_line)is dict and len(set(map(type,source_by_line.values())))==1,'invalid source type')
    return ranker._prepare(question,body,source_by_line,proof,approved_digest,cutoff)
def plan(*a,**kw):
    """The host must verify all access, roles, source ranges and cutoffs before calling."""
    return _prepare(*a,**kw)[0]
class Shadow:
    def __init__(self):
        verify()
        def model(task,name,implementation):
            path=f'{task}/{name}.json'
            return implementation.load_model(ROOT/path,FILES[path])
        self.rankers={k:model('focus',k,ranker)for k in previous}
        self.risks={k:model('risk',k,risk)for k in previous}
        self.retained=retain.load_model(ROOT/'focus/retained.json',FILES['focus/retained.json'])
        self.partial=partial.load_model(ROOT/'risk/partial.json',FILES['risk/partial.json'])
        ensure(partial.base_id(self.risks['T11'])==self.partial['base_id'],'incompatible base risk')
    def score(self,question,body,source_by_line,proof,*,approved_digest,cutoff,domain,encoded,binding,
              encoder_sha256,task='both',models=MODELS):
        ensure(task in ('focus','sufficiency','both'),'invalid task')
        ensure(type(models)in (tuple,list)and models and len(set(models))==len(models)and set(models)<=set(MODELS),'invalid branch')
        ensure(encoder_sha256==ENCODER,'unverified encoder')
        p,original,notes,changed=_prepare(question,body,source_by_line,proof,
                       approved_digest=approved_digest,cutoff=cutoff,domain=domain)
        ensure(type(encoded)in (list,tuple) and p['binding']==binding and
               [h for h,v in encoded]==p['sha256'],'invalid input binding')
        x=np.asarray([v for h,v in encoded])
        ensure(x.dtype.kind=='f'and x.dtype.itemsize in (4,8)and x.shape==(len(p['texts']),1024)
               and np.isfinite(x).all()and np.all(abs(np.linalg.norm(x.astype(float),axis=1)-1)<.005),'invalid encoder rows')
        x=np.array(x,dtype='<f4',copy=True)
        result={k:{}for k in models}
        if task!='focus':
            units=[dict(id=i,line=l,text=t)for i,l,t in zip(p['ids'],p['lines'],p['texts'][1:],strict=True)]
            digest=risk.fingerprint(question,body,units,x[0],x[1:])
            z=risk.features(question,body,units,x[0],x[1:],approved_digest=digest)
            for k in models:
                if k=='T13':
                    v=partial.predict(self.partial,question,body,units,x[0],x[1:],
                                      approved_digest=digest,base_model=self.risks['T11'])
                    result[k].update(base_review_priority=v['base_risk'],partial_score=v['partial'])
                else:
                    v=risk._scorer.apply(risk._validate(self.risks[k]),z)
                result[k]['review_priority']=v['risk']
        if task!='sufficiency':
            old=ranker.frozen.original.matrix(question,original,notes)[0]
            feats=ranker.combine(question,original,notes,changed,old,x)
            for k in models:
                vals=retain.score_matrix(self.retained,feats) if k=='T13' else ranker.frozen._scores(self.rankers[k],feats)
                order=[p['ids'][j]for j in sorted(range(len(vals)),key=vals.__getitem__,reverse=True)]
                result[k].update(order=order,top3=order[:3])
        return dict(version=VERSION,shadow=True,models=result)
