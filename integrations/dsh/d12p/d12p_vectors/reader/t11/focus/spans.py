"""Portable, pure host-side rendering of independently authorized visible continuations."""
import json,hashlib,re,hmac
from datetime import datetime
def sha(s):return hashlib.sha256(s.encode('utf-8')).hexdigest()
def fingerprint(obj):
    return sha(json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False))
def signature(units):
    return fingerprint([{k:u[k]for k in ('id','line','text')}for u in units])
def require(b):
    if not b:raise ValueError('invalid or unapproved user fragment')
def blocked(s):
    t=s.strip()
    return not t or bool(re.match(r'(?:[—－-]{2,}|远舟\s*(?:又及|于|$)|小满[：:]|用户[：:]|助手[：:]|【|={5,}|^\[[^\]]*\]\s*(?:用户|助手|小满)[：:])',t))
def joiner(l0,e0,l1,s1):
    require((l1,s1)>=(l0,e0))
    if l1==l0 and s1==e0:return ''
    return '\n' if l1==l0+1 else '\n\n'
def restore(body,units,proof,*,approved_digest):
    """Caller must independently authorize the proof for this question and live scope.
    Invalid proof raises ValueError. On refusal, the caller must keep the original units.
    Never sign a proof received from an untrusted source.
    """
    try:return _restore(body,units,proof,approved_digest)
    except (TypeError,AttributeError,IndexError,KeyError,OverflowError)as err:
        raise ValueError('malformed user fragment')from err
def _restore(body,units,p,d):
    require(type(d)is str and re.fullmatch('[0-9a-f]{64}',d)and hmac.compare_digest(fingerprint(p),d))
    require(p['version']==1 and p['body_sha']==sha(body)and p['unit_sha']==signature(units))
    require('\r'not in body and '\x00'not in body and '【作答' not in body and body.startswith('【相关记忆】\n'))
    out=[dict(v)for v in units]
    if not p['parts']:
        require(not p['heads']);return out
    require(p['scope']['authorized']is True and p['scope']['revoked']is False)
    now=datetime.fromisoformat(p['scope']['now'])
    require(now.utcoffset()is not None and type(p['scope']['cutoff'])is int)
    lines=body.split('\n');starts=[];block=-1;physical=[];headers=[];a=0
    for line in lines:
        if line.startswith('========== '):
            block+=1;headers.append(line)
        physical.append(block);starts.append(a);a+=len(line)+1
    known={v['id']:v for v in out};require(len(known)==len(out))
    def check_range(z):
        j=z['display_line'];b=z['block'];s=z['source_line']
        require(all(type(z[k])is int for k in ('id','line','block','source_line','source_start','source_end','display_line','start','end')))
        require(0<=b<len(headers) and 0<=j<len(lines) and physical[j]==b)
        require(0<=z['source_start']<z['source_end'] and z['role']=='user' and z['allowed']is True and z['revoked']is False)
        require(re.fullmatch('[a-f0-9]{64}',z['source_id']) and z['domain']==p['scope']['domain'])
        require(0<z['id']<=p['scope']['cutoff'] and datetime.fromisoformat(z['time'])<=now)
        require(z['start']==starts[j] and z['end']==starts[j]+len(lines[j]) and z['sha']==sha(lines[j]))
        require(z['line']==known[z['id']]['line'])
        match=re.fullmatch(r'========== (.+):([0-9]+)-([0-9]+) \[.*\] ==========',headers[b])
        require(match and match[1]==z['path'] and int(match[2])<=s<=int(match[3]))
        return lines[j]
    current={};used=set();seen=set()
    for a in p['heads']:
        raw=check_range(a);n=a['id'];unit=known[n]
        require(n not in current and a['source_line']==3 and a['source_start']==0 and a['display_line']==a['line'])
        require(raw==unit['text'] and raw.startswith('['+a['time']+'] 用户：'))
        current[n]=(3,a['source_end'],a['path'],a['time']);used.add(a['display_line'])
    for a in p['parts']:
        raw=check_range(a);n=a['id'];unit=known[n];last,end,path,stamp=current[n]
        require((path,stamp)==(a['path'],a['time'])and a['display_line']not in used and not blocked(raw))
        sep=joiner(last,end,a['source_line'],a['source_start'])
        require(sep==a['join'])
        used.add(a['display_line']);seen.add(n)
        current[n]=(a['source_line'],a['source_end'],path,stamp)
        unit['text']+=sep+raw
        if 'content'in unit:unit['content']+=sep+raw
    require(seen==set(current))
    return out
