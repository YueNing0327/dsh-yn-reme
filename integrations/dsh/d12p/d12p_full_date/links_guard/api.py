"""Verify asserted transaction edges against the original speakers.

For use after the host's immutable authorization projection. Nothing here
writes to the first-party store, infers an effective state from generated
text, or promotes an inferred pair to an authoritative relationship.
"""
from __future__ import annotations

from collections import defaultdict
import re
import unicodedata

from d12p_full_date.clockwork.dates import find
from d12p_full_date.clockwork.events import _PRIVATE, _HUSH, _CANCEL
from d12p_full_date.links.preliminary.graph import components, aware
from d12p_full_date.links.preliminary.terms import terms, identifiers
from d12p_full_date.links_v2.guard import eligible, _proper_slots, _mutable, _keys


# These are discourse/action forms only, not a dictionary of subjects or names.
_TIME = re.compile(
    r"(?:这|本|上|下|今|明|后|前|去|大后|过)?(?:个)?(?:年|月|天|日|星期|礼拜|周)[一二三四五六七天日末]*|"
    r"[零〇一二三四五六七八九十百千万两半\d]+(?:号|月|年|天|日|点|时|分|秒|次|元|个)?|"
    r"(?:上午|下午|中午|凌晨|傍晚|晚上|早上)|"
    r"\b(?:today|tomorrow|yesterday|last|next|week|month|day|later|earlier|hour|am|pm)\b",re.I)
_ACTION = re.compile(
    r"更正|更新|纠正|改为|改成|改到|改了|改下|调整|取消|作废|改期|延期|推迟|提前|"
    r"撤销|撤掉|不去|算了|换成|变成|改|已经|确认|还是|不再|重新|原来|现在|"
    r"注意|记得|提醒|记住|时候|到时|一下|之前|那个|这个|上次|这次|那个|再次|"
    r"\b(?:correction|instead|changed?|replaced?|moved?|postponed?|rescheduled?|"
    r"cancel(?:l?ed)?|confirmed?|still|actually|earlier|remind|remember|again)\b",re.I)
_CONDITIONAL = re.compile(
    r"如果|假如|要是|除非|不一定|可能|暂定|打算|还没|没(?:有)?(?:取消|改|确认)|不(?:用|必|会)(?:改|取消)|"
    r"\b(?:if|unless|maybe|perhaps|might|planning|haven't|not yet|not cancelled|didn't)\b",re.I)
_ELLIPSIS = re.compile(
    r"^(?:那|就|还是|改|算了|不用|取消|确定|换|推迟|延|提前|不去|作废|对|别|再|补充|"
    r"it\b|that\b|instead\b|move\b|change\b|cancel\b|actually\b|yes\b|no\b)",re.I)
_SPEAKER = re.compile(r"(?:给|替|帮|和|陪|跟|为|我|你|他|她)(?:的)?([\u3400-\u9fff]{1,3}?)(?:的)?$")
_PERSON = re.compile(r"(?:陪|和|跟|约|请|帮|替|找|给)([\u3400-\u9fff]{2,4}?)(?:去|一起|在|到|的|[，。])")
_NOISE = frozenset("""
用户 对方 当时 的时 到时 一个 还有 我们 你们 他们 这件 那个 一起 一下 下次 现在 有个 原来 已经 事情 计划
时间 日期 约定 提醒 没有 安排 应该 不要 那么 另外 还有 说了 他说 她说 状态 情况 之前 之后 需要 还是 一块
一定 说好 再次 觉得 对了 记得 记下 发现 今天 约了 约好 预约 日期 地点 时间 价格
appointment meeting schedule reminder correctly remember note event plan tell time date price place booked
""".split())


def _clean(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _words(text):
    stripped = _ACTION.sub(" ", _TIME.sub(" ", _clean(text)))
    return {word for word in terms(stripped) if word not in _NOISE and not _mutable(word)}


def _actors(text, subject):
    """Owner qualifiers immediately preceding an independently matched noun."""
    value = _clean(text)
    owners = set()
    offset = 0
    while True:
        i = value.find(subject, offset)
        if i < 0:
            break
        offset = i + 1
        match = _SPEAKER.search(value[max(0,i-6):i])
        if match:
            prefix = match.group(1).removesuffix("的")
            if prefix and not _mutable(prefix) and not _ACTION.search(prefix):
                owners.add(re.sub(r"(.)\1+",r"\1",prefix))
    return owners


def _different_actor(left, right, subject_terms):
    a,b = _proper_slots(left), _proper_slots(right)
    for term in sorted(subject_terms):
        if term in a and term in b and a[term].isdisjoint(b[term]):
            return True
        one,two = _actors(left,term), _actors(right,term)
        if one and two and one.isdisjoint(two):
            return True
    return False


def _actor_alone(left,right,shared):
    first,second=_proper_slots(left),_proper_slots(right)
    names_a={w for group in first.values() for w in group}
    names_b={w for group in second.values() for w in group}
    owners=names_a & names_b
    for text in (left,right):
        for match in _PERSON.finditer(text):
            name=match.group(1)
            if name in left and name in right:
                owners.update(terms(match.group()))
    return bool(shared and shared<=owners)


def _grant(ctx):
    approval = ctx.get("_original_grant")
    if approval is not None:
        approval.check()
    domain = ctx.get("domain")
    if (not isinstance(domain,str) or not domain.strip() or ctx.get("scope",domain)!=domain
            or any(ctx.get(k,True) is not True for k in ("authorized","allowed"))
            or any(ctx.get(k,False) is not False for k in ("private","deleted","ban"))):
        raise PermissionError("invalid grant")
    denied=set()
    for key in ("denied","withdrawn","revoked"):
        blocked = ctx.get(key,())
        if blocked is False:
            continue
        if type(blocked) not in (list,set,tuple,frozenset) or any(type(i) is not int or i <= 0 for i in blocked):
            raise PermissionError("invalid exclusion set")
        denied.update(blocked)
    return denied


class _Snapshot:
    def __init__(self,ctx):
        self.ctx=ctx
        self.domain=ctx["domain"]
        self.now=aware(ctx["now"])
        self.base=ctx.get("base",max(ctx["turns"],default=0))
        self.blocked=_grant(ctx)
        self.texts={}
        self.features={}
        self.days={}

    def original(self,n):
        if n not in self.texts:
            row=self.ctx["turns"].get(n)
            allowed=(type(n) is int and 0<n<=self.base and n not in self.blocked and
                     eligible(n,row,self.domain,self.now) and row.get("user_index",0) is not None)
            self.texts[n]=row["user"] if allowed and not _PRIVATE(row["user"]) else ""
        return self.texts[n]

    def words(self, text):
        if text not in self.features:
            self.features[text]=_words(text)
        return self.features[text]

    def text(self, refs):
        return "\n".join(self.original(n) for n in sorted(set(refs)))

    def adjacent(self, earlier, later):
        if later != earlier+1 or not self.original(earlier) or not self.original(later):
            return False
        a,b=(self.ctx["turns"][i] for i in (earlier,later))
        delta=aware(b["time"])-aware(a["time"])
        return a.get("session")==b.get("session") and 0<=delta.total_seconds()<=600

    def all_days(self, refs):
        values=set()
        for n in refs:
            if n not in self.days:
                row=self.ctx["turns"][n]
                stamp=aware(row["time"]).date()
                self.days[n]=tuple(day.day.isoformat() for day in find(self.original(n),stamp))
            values.update(self.days[n])
        return sorted(values)

    def compare(self, old, child, op, new_refs):
        prior=old["source_ids"]
        old_raw,new_raw=self.text(prior),self.text(new_refs)
        if not all(self.original(n) for n in [*prior,*new_refs]):
            return False,"missing_original",[]
        if min(new_refs)<=max(prior):
            return False,"noncausal_evidence",[]
        if _HUSH(new_raw):
            return False,"stop_request",[]
        if op in {"edit","drop","cancel","replace"} and _CONDITIONAL.search(new_raw):
            return False,"uncertain_operation",[]
        if op in {"cancel","drop"} and not _CANCEL(new_raw):
            return False,"cancellation_unattested",[]
        # Repeated summary words never count as two witnesses. Only the
        # original utterances can independently substantiate a topic.
        title=self.words(old["item"])
        source_a=self.words(old_raw)
        source_b=self.words(new_raw)
        context=[]
        previous=min(prior)-1
        if (not title.intersection(source_a) or len(old_raw.strip())<=30) and self.adjacent(previous,min(prior)):
            nearby=self.original(previous)
            if title.intersection(self.words(nearby)):
                context=[previous]
        extended=self.text([*context,*prior])
        grounded_a=self.words(extended) & title
        grounded_b=source_b & title
        both=grounded_a & grounded_b
        ids_a,ids_b=_keys(old_raw),_keys(new_raw)
        if ids_a and ids_b and ids_a.isdisjoint(ids_b):
            if op!="replace" or not both:
                return False,"identifier_conflict",context
        if _different_actor(extended,new_raw,both):
            return False,"actor_conflict",context
        if ids_a & ids_b:
            return True,"same_original_identifier",context
        if _actor_alone(extended,new_raw,both):
            return False,"shared_person_only",context
        if both:
            return True,"topic_in_both_originals",context
        # A short local correction may resolve an omitted subject in the
        # immediately preceding sentence. No hidden intervening turn is allowed.
        close=self.adjacent(max(prior),min(new_refs))
        if (grounded_a and close and len(new_raw)<=65 and _ELLIPSIS.search(new_raw.strip())
                and _ACTION.search(new_raw) and not source_b):
            return True,"local_ellipsis",context
        if len(source_a & source_b)>=2 and grounded_a and grounded_b:
            return True,"shared_raw_details",context
        inherited=self.words(child["text"]) & grounded_a
        if inherited and not inherited.intersection(source_b):
            return False,"summary_subject_not_in_source",context
        if not grounded_a:
            return False,"unattested_parent_subject",context
        return False,"unverified_continuity",context


def _project(ctx,seeds,targets,details):
    snapshot=_Snapshot(ctx)
    ids=set()
    for node in ctx["nodes"]:
        for parent in node.get("target",()) or ():
            if isinstance(parent,str):
                ids.add(parent)
                ids.add(node["id"])
    connected=[row for row in ctx["nodes"] if row["id"] in ids]
    groups,quarantined=components(dict(ctx,nodes=connected))
    blocked=set()
    clusters=[]
    checks=[]
    for group in groups:
        mapping={n["id"]:n for n in group.nodes}
        if (seeds or targets) and not seeds.intersection(group.refs) and not targets.intersection(mapping):
            continue
        # Structural validation is necessary but does not prove the claimed
        # continuity. Apply every operation to its own source list.
        for child in group.nodes:
            for parent,op,refs in zip(child["target"],child["op"],child["src"],strict=True):
                if parent is None:
                    continue
                if parent in blocked:
                    valid,reason,context=False,"unverified_ancestor",[]
                else:
                    valid,reason,context=snapshot.compare(mapping[parent],child,op,refs)
                if not valid:
                    blocked.add(child["id"])
                days=snapshot.all_days(refs) if details else []
                checks.append(dict(child=child["id"],target=parent,op=op,source_ids=list(refs),
                                   parent_source_ids=list(mapping[parent]["source_ids"]),
                                   context_source_ids=context, known_at=child["known_at"],
                                   date_mentions=days, effective_days=days if valid and len(days)==1 else [],
                                   verified=valid,reason=reason))
    hints=[]
    for edge in checks:
        if edge["child"] in blocked and edge["verified"]:
            edge.update(verified=False,reason="mixed_unverified_record",effective_days=[])
    if details:
        # Rebuild connected components after doubtful nodes and descendants
        # are removed. Parent facts stand on their own, not on a bad update.
        retained=[row for row in connected if row["id"] not in blocked]
        safe_groups,_=components(dict(ctx,nodes=retained))
        kept={r["child"] for r in checks if r["verified"] and r["child"] not in blocked}
        edge_lookup=defaultdict(list)
        for edge in checks:
            if edge["verified"]:
                edge_lookup[edge["child"]].append(edge)
        for group in safe_groups:
            members={n["id"] for n in group.nodes}
            if not members.intersection(kept):
                continue
            clusters.append(dict(ids=[n["id"] for n in group.nodes],
                                 supported_source_ids=sorted(group.refs),
                                 edges=[row for n in group.nodes for row in edge_lookup[n["id"]]]))
        # Suggest a separately grounded older source only for a unique
        # concrete identifier. A date, person or topic by itself is never
        # enough. Suggestions are diagnostic-only; protect() does not use them.
        rejected=[r for r in checks if not r["verified"] and
                  r["reason"] in ("identifier_conflict","summary_subject_not_in_source","unverified_continuity")]
        for row in rejected:
            codes=_keys(snapshot.text(row["source_ids"]))
            if not codes:
                continue
            matches=[]
            for n in sorted(ctx["turns"]):
                if n>=min(row["source_ids"]):
                    break
                if n in row["parent_source_ids"]:
                    continue
                text=snapshot.original(n)
                if text and not _HUSH(text) and codes.intersection(_keys(text)):
                    matches.append(n)
                if len(matches)>1:
                    break
            if len(matches)==1:
                hints.append(dict(source_ids=list(row["source_ids"]),parent_source_ids=matches,
                                  reason="unique_other_source_identifier",effective_days=[]))
    if _grant(ctx)!=snapshot.blocked:
        raise PermissionError("authorization changed")
    return dict(blocked_node_ids=sorted(blocked),verified_clusters=clusters,inferred_links=hints,
                edges=checks,structural_quarantines=quarantined)


def guard(ctx,seed_turns=(),targets=()):
    """Diagnostic view. Date candidates are not user-confirmed effective dates."""
    return _project(ctx,set(seed_turns),set(targets),True)


def protect(ctx):
    """A fresh projected request. The caller must supply engine.prepared(ctx).
    Return a new top-level context; do not copy or change read-only semantic
    bindings, raw turns, grants, callables, the original memory or its budget.
    """
    report=_project(ctx,set(),set(),False)
    if report["structural_quarantines"]:
        raise ValueError("unprepared or inconsistent graph")
    blocked=set(report["blocked_node_ids"])
    nodes=[node for node in ctx["nodes"] if node["id"] not in blocked]
    # A ranking was calculated on the old whole-component text. Do not keep
    # the contaminated rank by silently assigning it to a surviving parent.
    groups=[list(group) for group in ctx.get("summary_groups",()) if blocked.isdisjoint(group)]
    ranked={key for group in groups for key in group}
    admitted={n for node in nodes if node["id"] in ranked for n in node["source_ids"]}
    summary=[n for n in ctx.get("summary",()) if n in admitted]
    return dict(ctx,nodes=nodes,summary_groups=groups,summary=summary)
