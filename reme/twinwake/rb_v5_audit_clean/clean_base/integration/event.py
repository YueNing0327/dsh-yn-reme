"""No-label development projection. The owner supplies authenticated B, history and live permission.
A candidate can only request original physical user coordinates outside all displayed B turns.
"""
from pathlib import Path
from hashlib import sha256
import re
import numpy as np

HERE=Path(__file__).resolve().parent
OLD=HERE.parents[1]/"beam100k-exam-1220/integration/api.py"
OLD_PIN="3229e9527bde574a497b0043a3c9f66dfd18ac63c17982e37e59cb07190f9c4e"
DEFAULT_ASSISTANT_LABEL="助手："
DEFAULT_DOC_PREFIX="turn"
HEADER=re.compile(r"^========== daily/(\d{4}-\d{2}-\d{2})/[a-zA-Z0-9_-]+-(\d{6})\.md:(\d+)-(\d+) [^\n]+ ==========\n",re.M)
SECTION=re.compile(r"\n\n【(?:最近对话|作答核对|作答契约|今日事项线索)】(?:\n|$)")
SPOOF=re.compile(r"^(?:========== daily/|【(?:相关记忆|最近对话|作答核对|作答契约|现在|今日事项线索)】|(?:\[[^\]\n]+\]\s*)?(?:用户|助手|User|Assistant)[：:])",re.M)
app=method=None


def check(ok):
    if not ok:raise PermissionError("incorrect BEAM source authority")


def bind(original,linked):
    global app,method
    check(Path(original.__file__).resolve()==OLD==OLD.resolve() and sha256(OLD.read_bytes()).hexdigest()==OLD_PIN)
    check(callable(linked.expand) and (app is None or app is original and method is linked))
    app,method=original,linked
    return True


def _key(ref):
    n,r=ref
    check(type(n)is int and n>0 and r in ("user","assistant"))
    return n,r


def _boundary(book,a,b,trace):
    check(book["authorized"]is True and not book["denied"] and book["through_role"]=="turn")
    check(all(a[k]==b[k]for k in ("domain","order","key","prefix_sha256","question","now")))
    check(all(a[k]==trace[k] for k in ("domain","order","key","prefix_sha256")))
    check(all(book[k]==b[k] for k in ("domain","prefix_sha256","now")))
    check(trace["b_same_as_a"] is (a["wire_sha"]==b["wire_sha"]) and trace["original_sha256"]==app.sha(a["memory_text"]))
    check(trace["snapshot_sha256"]==app.digest(book["summaries"]) and len(book["turns"])==book["base"])
    for label,row in (("a",a),("b",b)):
        check(0<=row["memory_tokens"]==app.candidate.count_tokens(row["memory_text"])<=4500)
        check(row["wire_sha"]==trace[label+"_wire_sha"]==
              app.contract.issue_answer(row["memory_text"],row["now"],row["question"])["wire_sha"])


def _roles(book,b,trace):
    full=not trace["b_same_as_a"]
    text=b["memory_text"]
    spans={}
    display=[]
    for piece in trace["b_spans"] if full else trace["source_spans"]:
        n,r=key=_key((piece["turn"],piece["role"]))
        source=book["turns"][n-1]
        body=source[r]
        check(key not in spans and n==source["id"] and source[r+"_index"]==piece["message_index"] and
              piece["time"]==source["time"]<=b["now"] and piece["position"]==source["position"] and
              source["session"]==piece.get("session",source["session"]) and app.sha(body)==piece["sha256"])
        if full:
            begin,end=piece["start"],piece["end"]
            assistant_label=book.get("assistant_label",DEFAULT_ASSISTANT_LABEL)
            prefix="["+source["time"]+"] "+("用户：" if r=="user" else assistant_label)
            check(text[begin:end]==body and text[begin-len(prefix):begin]==prefix)
            display.append((n,begin-len(prefix)))
            spans[key]=[(0,len(body))]
        else:
            spans[key]=[tuple(x) for x in piece["intervals"]]
            check(all(0<=i<j<=len(body) and app.norm(body[i:j]) in app.norm(text) for i,j in spans[key]))
    if full:
        check(set(spans)==set(map(tuple,trace["selected"])))
        check(set(spans)=={(v["turn"],v["role"]) for v in trace["source_spans"]}|set(map(tuple,trace["increment"])))
    if not full:display=[(int(m[2]),m.start())for m in HEADER.finditer(text)]
    return spans,display,full


def _blocked(book,trace,clock):
    denied=set(clock)|set(trace["blocked"])
    check(all(type(i)is int and 0<i<=book["base"] for i in denied))
    for row in book["turns"]:
        check(row["domain"]==book["domain"] and row["time"]<=book["now"] and row["known_at"]==row["time"])
        if any(row.get(k,True)is not True for k in ("authorized","allowed","user_allowed","user_authorized")) or any(
            row.get(k) for k in ("withdrawn","revoked","private","deleted","user_revoked","user_withdrawn","denied")):
            denied.add(row["id"])
    nodes=book["summaries"]
    by_id={node["id"]:node for node in nodes}
    check(len(by_id)==len(nodes))
    edges=[]
    for node in nodes:
        check(node["domain"]==book["domain"] and node["known_at"]<=book["now"])
        refs={node["publish_seq"],*node["source_ids"]}
        for target in node["target"]:
            if target is None:continue
            check(target in by_id and by_id[target]["publish_seq"]<node["publish_seq"])
            refs.update(by_id[target]["source_ids"])
            refs.add(by_id[target]["publish_seq"])
        edges.append(refs)
    start=set(denied)
    while True:
        prior=len(denied)
        for link in edges:
            if link&denied:denied.update(link)
        if len(denied)==prior:return denied,denied-start


def _writer(b,rows,seen,display,full,allowed,doc_prefix=DEFAULT_DOC_PREFIX):
    body=b["memory_text"]
    boundary=SECTION.search(body)
    check(boundary is not None)
    end=boundary.start()
    def render(refs):
        refs=tuple(map(_key,refs))
        check(len(set(refs))==len(refs)<=2 and all(r=="user" and n in allowed and n not in seen for n,r in refs))
        edits=[]
        for n,r in sorted(refs):
            row=rows[n];raw=row[r]
            if not raw.strip() or SPOOF.search(raw):return None
            # The existing recent section is never expanded or split.
            if any(k<=n for k,off in display if off>=end):return None
            lower=[off for k,off in display if k<n and off<end]
            upper=[off for k,off in display if k>n and off<end]
            pos=min(upper,default=end)
            if lower and max(lower)>=pos:return None
            if pos>0 and pos<end and pos!=len("【相关记忆】\n") and body[pos-2:pos]!="\n\n":return None
            label="["+row["time"]+"] 用户："
            stamp="" if full else f'========== daily/{row["time"][:10]}/{doc_prefix}-{n:06d}.md:3-{3+raw.count(chr(10))} [original] ==========\n'
            quote=stamp+label+raw
            value=quote+"\n\n" if pos<end else "\n\n"+quote
            edits.append((pos,n,value,raw))
        cursor=length=0
        pieces=[];offsets=[];sources=[]
        for pos,n,value,raw in sorted(edits):
            check(cursor<=pos)
            pieces.append(body[cursor:pos]);length+=pos-cursor
            start=length+value.index("] 用户：")+len("] 用户：")
            offsets.append((length,length+len(value),n))
            sources.append(dict(turn=n,role="user",time=rows[n]["time"],position=rows[n]["position"],
                 session=rows[n]["session"],message_index=rows[n]["user_index"],start=start,end=start+len(raw),
                 sha256=app.sha(raw)))
            pieces.append(value);length+=len(value);cursor=pos
        text="".join(pieces)+body[cursor:]
        restored=text
        for start,end0,n in reversed(offsets):restored=restored[:start]+restored[end0:]
        check(restored==body and all(text[s["start"]:s["end"]]==rows[s["turn"]]["user"] for s in sources))
        return text,app.candidate.count_tokens(text),tuple(offsets),tuple(sources)
    return render


def run(a,b,audit,book,raw,*,clock_blocked,check_unchanged):
    check(app and check_unchanged() is True)
    _boundary(book,a,b,audit)
    def keep(reason,metrics=None):
        check(check_unchanged() is True)
        return dict(row=dict(b),audit=dict(changed=False,reason=reason,increment=(),insertions=(),sources=(),
            metrics=metrics or {},b_wire_sha=b["wire_sha"],stripped_sha256=app.sha(b["memory_text"])))
    if any(audit.get(k) for k in ("held","stop","requires_examiner","already","clock_overlap")):return keep("protected")
    spans,display,full=_roles(book,b,audit)
    if not spans or not display:return keep("empty")
    visible={i for i,r in spans}
    excluded,linked=_blocked(book,audit,clock_blocked)
    if visible&excluded:return keep("linked_scope")
    if any(n not in visible for n,_ in display):return keep("ambiguous_header")
    table=[];blocked=[]
    for row in book["turns"]:
        item={k:row[k] for k in app.SPEECH}
        if item["id"] in excluded:
            item.update(user="",assistant="")
            blocked.extend((item["id"],role) for role in ("user","assistant"))
        table.append(item)
    allowed={t["id"]for t in table if t["user"].strip()}
    nodes=[{k:v for k,v in node.items()if k!="domain"} for node in book["summaries"]
           if node["publish_seq"] in allowed and set(node["source_ids"])<=allowed]
    index=book["vectors"]["raw"]
    check(raw.shape==(1024,) and raw.dtype.str=="<f4" and not raw.flags.writeable and np.isfinite(raw).all()
        and index.matrix.shape==(len(index.ids),1024) and index.matrix.dtype.str=="<f4" and not index.matrix.flags.writeable)
    keep_ids=[j for j,n in enumerate(index.ids) if n in allowed]
    ids=[int(index.ids[j]) for j in keep_ids]
    check(len(set(ids))==len(ids) and set(ids)==allowed)
    matrix=index.matrix[keep_ids]
    check(np.isfinite(matrix).all())
    matrix.flags.writeable=False
    scores=matrix@raw
    pool=tuple((i,"user") for i in ids)
    current=app.candidate.build(b["question"],b["now"],table,b["memory_text"],spans,nodes,blocked=blocked,
           pool=tuple(ids),query_vector=raw,raw_vectors=dict(zip(ids,matrix,strict=True)),
           raw_scores=dict(zip(ids,map(float,scores),strict=True)),evidence=dict(clock_blocked=tuple(clock_blocked)))
    current["recent_header_refs"]=tuple(map(_key,audit["recent_header_refs"])) if full and audit["branch"]=="n" and audit["p_wire_sha"]!=audit["n_wire_sha"] else ()
    current["linked_blocked"]=tuple(sorted(linked))
    current["packed"]=dict(mode="replace" if full else "baseline",selected=tuple(current["visible"]),
        complete=tuple(current["complete"]),memory=b["memory_text"],tokens=b["memory_tokens"])
    render=_writer(b,current["turns"],visible,display,full,allowed,doc_prefix=book.get("doc_prefix",DEFAULT_DOC_PREFIX))
    def fits(refs,mode="append"):
        if mode!="append":return False
        try:claim=render(refs)
        except (KeyError,TypeError,PermissionError,ValueError):return False
        return claim is not None and claim[1]<=4500
    current.update(fits=fits,partial=tuple(k for k in current["visible"] if k not in current["complete"]))
    current.pop("measure",None)
    check(check_unchanged() is True)
    plan=method.expand(app.candidate._base.isolated(current),pool)
    check(type(plan)is dict and set(plan)=={"groups","audit"} and type(plan["groups"]) in (list,tuple))
    groups=tuple(tuple(map(_key,g)) for g in plan["groups"])
    metrics=app.candidate._base._metrics(plan["audit"])
    refs=tuple(k for g in groups for k in g)
    check(len(groups)<=1 and len(set(refs))==len(refs)<=2 and all(groups))
    if not refs:return keep("no_offer",metrics)
    output=render(refs)
    if output is None:return keep("unavailable_position",metrics)
    text,tokens,ranges,sources=output
    if tokens>4500:return keep("over_limit",metrics)
    check(check_unchanged() is True and text!=b["memory_text"])
    row=dict(b,memory_text=text,memory_tokens=tokens,wire_sha=app.contract.issue_answer(text,b["now"],b["question"])["wire_sha"])
    return dict(row=row,audit=dict(changed=True,increment=tuple(sorted(refs)),proposed_groups=groups,
       reason="added",metrics=metrics,insertions=ranges,sources=sources,b_wire_sha=b["wire_sha"],
       stripped_sha256=app.sha(b["memory_text"])))
