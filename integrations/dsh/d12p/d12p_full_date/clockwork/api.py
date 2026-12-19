"""Candidate-only clock recall for the D12P pipeline. No network, persistence, timers or answers."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .dates import instant, find
from .events import (Statement, opening, statements, keys, _ACTIVITY, _FIRM,
                     _PRIVATE, _UNCERTAIN, _HUSH, _CANCEL, _DONE, _MOVE)
from . import legacy


@dataclass(slots=True)
class Occurrence:
    turn: int
    state: Statement
    spoken: datetime
    local: datetime
    parent: int | None = None
    terms: frozenset[int] = frozenset()
    priority: float = 0.
    diary_support: bool = False
    supplement: int | None = None

    @property
    def due(self) -> bool:
        return bool(self.state.anchor and self.state.anchor.matches(self.local.date()))


def _visible(ctx, domain, now):
    turns = ctx.get("turns",{})
    cutoff = ctx.get("cutoff",ctx.get("cutoff_turn",ctx.get("base",2**63-1)))
    if type(cutoff) is not int or not isinstance(turns,dict):
        return {}
    denied = set(ctx.get("denied",())) | set(ctx.get("revoked",())) | set(ctx.get("withdrawn",()))
    available = {}
    for tid, source in turns.items():
        if type(tid) is not int or not 0 < tid <= cutoff or tid in denied or not isinstance(source,dict):
            continue
        if type(source.get("id")) is not int or source["id"] != tid:
            continue
        if (source.get("domain",domain) != domain or source.get("role","user") != "user"
                or source.get("allowed",True) is not True or any(source.get(flag) for flag in
                                                                ("revoked","withdrawn","denied"))):
            continue
        text = source.get("user")
        if not isinstance(text,str) or not text.strip():
            continue
        try:
            spoken = instant(source["time"])
            known = instant(source["known_at"]) if "known_at" in source else spoken
            if not spoken <= known <= now:
                continue
        except (TypeError,ValueError,KeyError,OverflowError):
            continue
        available[tid] = (spoken,known,text)
    return available


def _relations(ctx, available, domain, now, inspect):
    """Read only causal, visible and same-item edges. Do not follow inferred summary text."""
    if not inspect:
        return {}, {}
    by_id = {}
    ambiguous = set()
    relevant = set()
    # Index just the nodes citing a due source and their successors. No permanent
    # user data or graph is held across retrievals.
    nodes = ctx.get("nodes",())
    for n in nodes:
        if (isinstance(n,dict) and n.get("domain")==domain and isinstance(n.get("id"),str)
                and isinstance(n.get("source_ids"),(list,tuple))
                and any(ref in inspect for ref in n["source_ids"] if type(ref) is int)):
            relevant.add(n["id"])
    for node in nodes:
        if (not isinstance(node,dict) or node.get("domain") != domain or node.get("allowed",True) is not True
                or any(node.get(flag) for flag in ("revoked","withdrawn","denied"))):
            continue
        key = node.get("id")
        if not isinstance(key,str) or not key:
            continue
        if key not in relevant and not any(t in relevant for t in node.get("target",()) if isinstance(t,str)):
            continue
        try:
            refs = frozenset(map(int,node["source_ids"]))
            if not refs or not refs.issubset(available):
                continue
            stamp = instant(node["known_at"])
            if stamp>now or any(available[turn][1] > stamp for turn in refs):
                continue
            if (type(node["publish_seq"]) is not int or not isinstance(node["item"],str) or not node["item"]
                    or not max(refs) <= node["publish_seq"] <= ctx.get("base",ctx.get("cutoff",2**63-1))):
                continue
            if len(node["op"]) != len(node["target"]) or len(node["op"]) != len(node["src"]):
                continue
            if not all(set(map(int,group)).issubset(refs) for group in node["src"]):
                continue
            if key in by_id:
                ambiguous.add(key)
            by_id[key] = (node, refs, stamp)
        except (KeyError,TypeError,ValueError,OverflowError):
            continue
    references = defaultdict(set)
    mentions = defaultdict(list)
    for key,(node,refs,stamp) in by_id.items():
        if key in ambiguous:
            continue
        if key in relevant and isinstance(node.get("text"),str):
            for reference in refs.intersection(inspect):
                mentions[reference].append((node,refs))
        for target,op,src in zip(node["target"],node["op"],node["src"]):
            if op not in ("cancel","drop","edit","replace") or not isinstance(target,str):
                continue
            if target not in by_id or target in ambiguous:
                continue
            parent,old,old_stamp = by_id[target]
            if (parent["item"] != node["item"] or parent["publish_seq"] >= node["publish_seq"]
                    or old_stamp > stamp or not old.intersection(inspect)):
                continue
            for newer in map(int,src):
                for earlier in old:
                    if (earlier < newer and earlier in inspect and
                            available[earlier][0] <= available[newer][0]):
                        references[earlier].add((newer,op))
    return references,mentions


def _witness(event, mentions, allowed):
    """Reuse same-section diary corroboration without treating summary dates as user facts."""
    if not mentions or not event.terms:
        return
    source = allowed[event.turn][2]
    due = event.local.date()
    detail = []
    for node,refs in mentions:
        if len(refs)>6 or legacy.GENERIC(node["item"]) and len(refs)>2:
            continue
        label = node["text"]
        if (not label or _PRIVATE(label) or _UNCERTAIN(label) or legacy.STOP(label) or
                any(op in ("drop","cancel") for op in node["op"])):
            continue
        visible_body = keys(label)
        title = keys(node["item"])
        shared = visible_body & event.terms
        if not shared or (len(shared)<2 and not title.intersection(event.terms)):
            continue
        # Resolve a diary repetition against the original speaker, not against the
        # summary publication. If it names a different day it cannot attest today's task.
        anchors = find(label,event.spoken.date())
        if anchors and not any(anchor.matches(due) for anchor in anchors):
            continue
        speaks_for_plan = legacy.HINT(label) or _FIRM(label)
        if speaks_for_plan and (anchors or legacy.HINT(source) or _ACTIVITY(source)):
            event.diary_support=True
        # A second, source-grounded quote may supply the missing detail. Never
        # supplement from unrelated diary titles, inferred dates or new plan changes.
        if not (event.diary_support or event.state.explicit):
            continue
        for extra in refs-{event.turn}:
            at,_,text=allowed[extra]
            if not (0 < len(text)<=260) or any(f(text) for f in (_PRIVATE,_HUSH,_CANCEL,_DONE,_MOVE,_UNCERTAIN)):
                continue
            if text==source or abs((at-event.spoken).days)>30:
                continue
            context=keys(text)
            common=context & event.terms
            if len(context & visible_body)<2 or len(common)<1 or len(context-event.terms)<2:
                continue
            if not ((common & title) or len(common)>=2):
                continue
            if any(not d.matches(due) for d in find(text,at.date())):
                continue
            detail.append((len(context & visible_body)+len(common),extra))
    if detail:
        event.supplement=max(detail)[1]


def _related(left, right):
    overlap = len(left & right)
    smaller = min(len(left),len(right))
    return overlap and (overlap >= 2 or smaller <= 2 or overlap*2 >= smaller)


def _same_event(left: Occurrence, right: Occurrence) -> bool:
    if left.turn == right.turn or left.parent == right.turn or left.turn == right.parent:
        return True
    if not left.terms or not right.terms:
        return False
    overlap = len(left.terms & right.terms)
    if left.terms == right.terms:
        return True
    return overlap >= 2 and overlap*3 >= 2*min(len(left.terms),len(right.terms))


def _predecessor(change, prior, links):
    """Use a unique prior date only. A vague 'move it' never picks among similar tasks."""
    matches = {}
    for event in reversed(prior):
        if event.turn >= change.turn or event.spoken > change.spoken:
            continue
        if change.turn - event.turn > 400 and not links.get(event.turn):
            break
        attached = (change.turn,"edit") in links.get(event.turn,()) or (change.turn,"replace") in links.get(event.turn,())
        related = _related(event.terms,change.terms)
        if attached or related or (change.state.generic and change.turn-event.turn<=2):
            score = (int(attached), int(bool(related)), len(event.terms & change.terms))
            matches.setdefault(event.turn,(score,event))
    if not matches:
        return None
    choices = sorted(matches.values(),key=lambda pair:pair[0],reverse=True)
    if len(choices)>1 and choices[1][0]==choices[0][0] and not _same_event(choices[0][1],choices[1][1]):
        return None
    return choices[0][1]


def _inactive(event, changes, links, cutoff_events):
    """Activation and knowledge time are separate. A future cancellation stays pending."""
    if event.turn in cutoff_events:
        return "host_closed"
    for update in changes:
        if update.turn < event.turn or update.spoken < event.spoken:
            continue
        state = update.state
        if state.action == "move" and update.turn==event.turn:
            continue
        if state.effective and state.effective > update.local.date():
            continue
        if state.today_only and update.spoken.date()!=update.local.date():
            continue
        if state.action=="quiet" and state.generic and (state.today_only or not state.terms):
            return "quiet"
        if (update.parent==event.turn or _related(event.terms,update.terms)
                or (state.generic and 0 <= update.turn-event.turn<=2)
                or any(tid==update.turn for tid,op in links.get(event.turn,()))):
            return state.action
    changed = {change.turn for change in changes}
    for tid,op in links.get(event.turn,()):
        if tid not in changed and op in ("cancel","drop","replace"):
            return "linked_"+op
    return None


def _shown(ctx, event, domain):
    date_text = event.local.date().isoformat()
    return (event.turn in ctx.get("shown",()) or
            f"{domain}|{date_text}|{event.turn}" in ctx.get("shown",()) or
            event.turn in ctx.get("shown_today",()))


def run(ctx: dict) -> dict:
    """Return exact turn IDs to the common budgeted packer. No mutation of ctx."""
    audit = {"clock_version":"1.0","mode":opening(ctx.get("question","")),
             "now":str(ctx.get("now","")), "triggered":False, "sources":[], "suppressed":{}}
    output = {"candidates":[], "audit":audit}
    domain = ctx.get("domain")
    if not isinstance(domain,str) or not domain or audit["mode"] not in ("implicit","explicit"):
        audit["reason"] = "invalid_scope" if not domain else audit["mode"]
        return output
    try:
        now = instant(ctx["now"])
        zone = ZoneInfo(ctx["clock_zone"]) if ctx.get("clock_zone") else None
    except (ValueError,TypeError,KeyError,OverflowError,ZoneInfoNotFoundError):
        audit["reason"] = "invalid_clock"
        return output
    allowed = _visible(ctx,domain,now)
    delivered = set(ctx.get("delivered",()))
    events, changes = [], []
    inspect = set()
    for tid in sorted(allowed):
        spoken,known,text = allowed[tid]
        if zone:
            spoken = spoken.astimezone(zone)
        local = now.astimezone(spoken.tzinfo)
        for state in statements(domain,text,spoken.date()):
            entry = Occurrence(tid,state,spoken,local,terms=state.terms)
            if state.action!="event":
                changes.append(entry)
            if state.anchor:
                events.append(entry)
                if entry.due:
                    inspect.add(tid)
    audit["raw_due_count"] = len(inspect)
    if not inspect:
        audit["reason"] = "no_due"
        return output
    links,mentions = _relations(ctx,allowed,domain,now,inspect)
    for change in changes:
        if change.state.action == "move":
            previous = _predecessor(change,events,links)
            if previous is not None:
                change.parent = previous.parent or previous.turn
                change.terms |= previous.terms
    candidates = []
    blocked = Counter()
    already = []
    closed = set(ctx.get("closed_turns",()))
    for event in events:
        if not event.due:
            continue
        if event.state.action=="move" and not event.parent and event.state.generic:
            blocked["ambiguous_move"]+=1
            continue
        status = _inactive(event,changes,links,closed)
        if status:
            blocked[status]+=1
            continue
        if event.state.latest is not None and event.local.hour*60+event.local.minute > event.state.latest:
            blocked["elapsed"]+=1
            continue
        if event.turn in delivered or _shown(ctx,event,domain):
            already.append(event)
            blocked["delivered_or_shown"]+=1
            continue
        _witness(event,mentions.get(event.turn),allowed)
        if event.state.witness_required and not event.diary_support:
            blocked["unconfirmed_activity"]+=1
            continue
        repeats=sum(x.due and x.turn!=event.turn and len(x.terms & event.terms)>=3 for x in events)
        event.priority=(event.state.priority+1.4*event.diary_support+min(1.2,repeats*.6)
                        +min(1.5,.5*len(keys(ctx["question"]) & event.terms)))
        if event.priority < 3.3 and not (event.state.explicit or event.state.action=="move"
                or event.state.anchor.kind in ("daily","weekly","monthly","annual")
                or (event.state.anchor.day-event.spoken.date()).days<=1):
            blocked["insufficient_priority"]+=1
            continue
        candidates.append(event)
    candidates.sort(key=lambda entry:(entry.state.explicit,entry.priority,entry.state.score,entry.turn),reverse=True)
    selected = []
    sent = set()
    for event in candidates:
        if any(_same_event(event,x) for x in already+selected):
            blocked["duplicate"]+=1
            continue
        if len(selected)>=2:
            blocked["topic_limit"]+=1
            continue
        required = [event.turn]
        if event.parent and event.parent not in delivered:
            required.insert(0,event.parent)
        elif (event.supplement is not None and event.supplement not in (delivered|closed|sent)
              and event.supplement not in inspect and
              (not ctx.get("cost") or
               ctx["cost"](event.turn)+ctx["cost"](event.supplement)<=ctx.get("remaining",4500))):
            required.append(event.supplement)
        if any(tid in sent or tid in closed for tid in required):
            blocked["dependency_conflict"]+=1
            continue
        day = event.local.date().isoformat()
        kind = event.state.anchor.kind
        group = f"clock:{event.turn}" if len(required)>1 else ""
        for tid in required:
            output["candidates"].append({
                "turn":tid, "score":event.state.score, "group":group,
                "reason":("clock_due_" + kind if tid==event.turn else
                          "clock_change_origin" if tid==event.parent else "clock_linked_detail")
            })
        sent.update(required)
        selected.append(event)
        audit["sources"].append({"turn":event.turn,"required":required,"day":day,"kind":kind,
            "source_time":event.spoken.isoformat(),"observed_time":event.local.isoformat(),
            "shown_key":f"{domain}|{day}|{event.turn}","explicit_reminder":event.state.explicit,
            "diary_support":event.diary_support,"priority":round(event.priority,4)})
    audit["suppressed"] = dict(blocked)
    audit["triggered"] = bool(selected)
    audit["reason"] = "due" if selected else "suppressed"
    return output
