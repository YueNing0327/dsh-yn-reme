"""Collect corroborating details *after* a real date or original-text hit.

Inputs are caller-approved turns. Only user turn IDs are proposed. A natural
language question determines the raw-text retrieval path.
An already accepted calendar source can find its own details even if the user
has just said hello. No unvetted generated summary is ever attached.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
import math
import re

from d12p_full_date.clockwork.dates import find, instant
from d12p_full_date.clockwork.events import (_CANCEL, _DONE, _HUSH, _MOVE, _PRIVATE, _RETROSPECT,
                              _UNCERTAIN)
from d12p_full_date.clockwork_v2.temporal import _HUSH_MORE, _DONE_MORE
from d12p_full_date.links.preliminary.graph import components
from d12p_full_date.links.preliminary.terms import identifiers, terms, _normalize
from d12p_full_date.links_v2.guard import eligible
from d12p_full_date.links_v2.indexed import build as build_guard


# Generic grammatical cues. Never identify people, places or activities by
# a scenario dictionary. Dates are evaluated in the source's civil time.
_DETAIL = re.compile(
    r"\d|[一二三四五六七八九十两百半]+(?:点|时|分|个|元|份|块|张|号|位|次|楼|杯|天)|"
    r"要带|带上|记得|别忘|千万|需要|不用|要拿|顺便|准备|提前|最迟|必须|得先|"
    r"负责|约好|叫我|让[我他她]|记住|不能|不带|放在|门口|楼下|楼上|地址|位置|"
    r"\b(?:bring|carry|take|must|remember|need|before|by|at|after|cost|paid|room|without|"
    r"meet|contact|tickets?|wear|fee|budget|gate|pick up)\b", re.I)
_FOLLOW = re.compile(
    r"^\s*(?:对[的了，, ]|还有|另外|到时|那[我个就里天]|他[说让要还]|她[说让要还]|"
    r"顺便|就是说|记得|别忘|然后|所以|具体|补充|也要|还要|还得|没错|这个|就是|费用|"
    r"(?:and|also|there|he|she|they|then|yes|right|remember|plus|bring|it|that|we)\b)", re.I)
_RESET = re.compile(
    r"^\s*(?:换个话题|说点别的|另一个事|另外一件|对了还有件|先不说|不说这个|回头再说|"
    r"anyway\b|changing (?:the )?subject|unrelated\b|another matter\b)", re.I)
_RESPONSIBILITY = re.compile(
    r"负责|要带|带上|记得|别忘|提前|最迟|必须|先给|顺便|帮忙|"
    r"\b(?:bring|take|carry|before|must|need|prepare|without|pick up)\b", re.I)
_CONDITIONAL = re.compile(
    r"如果|假如|要是|万一|等到|除非|假设|暂定|不一定|看情况|尚未确定|"
    r"\b(?:if|unless|provided|assuming|tentative|possibly|might|uncertain)\b", re.I)
_FILTER = frozenset("""
今天 明天 后天 昨天 现在 里面 这个 那个 后来 下周 时间 周末 下午 上午 晚上 早上 提醒
我说 还有 记得 一起 之后 到时 朋友 说我 你说 明年 需要 已经 约了 约好 一个 一下 还是
准备 那天 时候 上次 怎么 好像 如果 计划 事情 那边 之前 因为 不能 他们 同事 回来 安排
week last next tomorrow today yesterday really like about meeting appointment remind morning evening
""".split())


def _words(text, anchors):
    for item in reversed(anchors):
        text = text[:item.start] + " " + text[item.stop:]
    return terms(re.sub(r"\[[^]\n]{1,16}\]", " ", text)) - _FILTER


def _scoped(ctx, blocked, now):
    domain = ctx["domain"]
    limit = ctx.get("base", max(ctx["turns"], default=0))
    denied = set(blocked)
    for field in ("denied", "withdrawn", "revoked"):
        denied.update(ctx.get(field, ()))
    if ctx.get("clock_mode") != "historical":
        denied.update(ctx.get("clock_blocked", ()))
    return {i:row for i,row in ctx["turns"].items() if type(i) is int and 0 < i <= limit
            and i not in denied and row.get("user_index", 0) is not None
            and eligible(i,row,domain,now)}


def _literal_groups(ctx, seeds):
    """Locate any visible group containing a seed, including disconnected notes
    sharing a source. Do not *merge* two groups merely because that source occurs
    in both. Revalidate complete, connected groups before consulting their IDs.
    """
    if not ctx.get("nodes"):
        return []
    from collections import defaultdict
    adjacency = defaultdict(set)
    keep = set()
    for node in ctx["nodes"]:
        key = node["id"]
        if not seeds.isdisjoint(node.get("source_ids", ())):
            keep.add(key)
        for parent in node.get("target", ()) or ():
            if isinstance(parent, str):
                adjacency[key].add(parent)
                adjacency[parent].add(key)
    pending = list(keep)
    while pending:
        extra = adjacency[pending.pop()] - keep
        keep.update(extra)
        pending.extend(extra)
    matched = [node for node in ctx["nodes"] if node["id"] in keep]
    groups, _ = components(dict(ctx, nodes=matched))
    return groups


def _cosine(ctx, left, right):
    """Use native approved embeddings only as supporting evidence, never as a key."""
    cache = ctx.get("semantic") or {}
    vectors = cache.get("turns", {})
    if left not in vectors or right not in vectors:
        return 0.0
    import numpy as np
    first = np.asarray(vectors[left], dtype=np.float32)
    second = np.asarray(vectors[right], dtype=np.float32)
    if first.ndim != 1 or first.shape[0] == 0 or second.shape != first.shape:
        return 0.0
    norm = float(np.linalg.norm(first)) * float(np.linalg.norm(second))
    if not math.isfinite(norm) or norm < 1e-8:
        return 0.
    value = float(np.dot(first, second)) / norm
    return min(1., max(0., value)) if math.isfinite(value) else 0.


def _local(turns, first, second):
    """Avoid bridging another conversation, a missing message or a topic break."""
    distance = abs(first - second)
    if not 0 < distance <= 3:
        return False
    a,b = sorted((first,second))
    for n in range(a, b+1):
        row = turns.get(n)
        if row is None:
            return False
        if n > a and _RESET.search(row["user"]):
            return False
        if row.get("session") is not None and row.get("session") != turns[a].get("session"):
            return False
    delta = (instant(turns[b]["time"]) - instant(turns[a]["time"])).total_seconds()
    return 0 <= delta <= (360 if distance == 1 else 720)


def _neighborhood(turns, root, seed_words, seed_codes, pinned, ctx):
    """Find local continuations and rare repeated original-language identifiers."""
    near = {i for i in range(root-3, root+4) if i != root and _local(turns,root,i)}
    pool = set(near) | set(pinned)
    query = set(seed_words) | set(seed_codes)
    if not query:
        return pool, near, {}
    words = sorted(query, key=lambda x:(-len(x),x))[:40]
    # Record per-utterance incidence only; no posting or frequency crosses calls.
    incidence = Counter()
    matches = {}
    for number, row in turns.items():
        if number == root:
            continue
        text = row["user"]
        if len(text)>750:
            continue
        normalized = _normalize(text)
        hit = {word for word in words if word in normalized}
        if hit:
            incidence.update(hit)
            matches[number] = hit
    rarity = {word: math.log((len(turns)+1)/(1+count)) for word,count in incidence.items()}
    ranked = sorted(matches, key=lambda n:(-int(bool(matches[n]&seed_codes)),
                    -math.fsum(rarity[token] for token in sorted(matches[n])),
                    abs(root-n), n))
    pool.update(ranked[:18])
    # A semantic-only connection still needs temporal proximity or a second
    # signal at evaluation; never expand to the entire vector neighborhood.
    pool.update(n for n in (ctx.get("semantic") or {}).get("order", ())[:8] if n in turns)
    pool.discard(root)
    return pool, near, incidence


def _distinct(words):
    """Maximum number of non-overlapping shared units, capped at two."""
    if not words:
        return 0
    for i, word in enumerate(sorted(words)):
        if re.search(r"[\u3400-\u9fff]", word):
            if any(set(word).isdisjoint(other) for other in words):
                return 2
        elif len(words) > 1:
            return 2
    return 1


def _boundaries(component):
    """Find the latest state-bearing action in each branch.

    A confirmation or supporting note must not erase a preceding cancellation.
    Older utterances remain available for chronology. These are documentary
    endpoints; the code does not assert that a plan has actually taken effect.
    """
    by_id = {node["id"]:node for node in component.nodes}
    targets = {key for node in component.nodes for key in node["target"] if key is not None}
    pending = list(by_id.keys() - targets)
    origin, terminal, visited = set(), set(), set()
    for node in component.nodes:
        if all(key is None for key in node["target"]):
            origin.update(node["source_ids"])
    while pending:
        identifier = pending.pop()
        if identifier in visited:
            continue
        visited.add(identifier)
        node = by_id[identifier]
        if {"cancel","drop","replace","edit"}.intersection(node["op"]):
            terminal.update(node["source_ids"])
        else:
            pending.extend(key for key in node["target"] if key is not None)
    latest = {source for key in by_id.keys() - targets for source in by_id[key]["source_ids"]}
    return origin, terminal, latest


def _specific_subjects(question, touching):
    """An utterance can authorize two distinct records; a common category
    alone cannot identify which one the question is referring to.
    """
    if len(touching) < 2:
        return touching
    clues = (terms(question) - _FILTER) | identifiers(question)
    overlaps = []
    for component in touching:
        item = component.nodes[0]["item"]
        signature = (terms(item) - _FILTER) | identifiers(item)
        overlaps.append(clues & signature)
    distinct = []
    for index, component in enumerate(touching):
        support = overlaps[index]
        # Each retained event needs at least one distinguishing cue against
        # every competitor. When two events were explicitly named, both can
        # pass. A tie on the common noun means neither can be safely inferred.
        if support and all(index == other or support - alternate
                           for other, alternate in enumerate(overlaps)):
            distinct.append(component)
    return distinct


def _evidence(ctx, source, terms_at_root, codes, day, local, pinned, direct,
              candidate, number, incidence, calendar, endpoint=False, replaced=False):
    root = source["turn"]
    text = candidate["user"]
    minimum = 1 if endpoint and number in pinned else 3
    if (not minimum <= len(text.strip()) <= 370 or _PRIVATE(text) or _HUSH(text)
            or _HUSH_MORE.search(text) or _UNCERTAIN(text) or _RESET.search(text)):
        return None
    if calendar and (_CANCEL(text) or _DONE(text) or _DONE_MORE.search(text)
                     or _MOVE(text) or _RETROSPECT(text) or _CONDITIONAL.search(text)):
        return None
    stamp = instant(candidate["time"])
    anchors = find(text, stamp.date())
    same_day = any(anchor.matches(day) for anchor in anchors) if day else False
    if calendar and any(anchor.day > stamp.date() and not anchor.matches(day) for anchor in anchors):
        return None
    other_codes = identifiers(text)
    if codes and other_codes and codes.isdisjoint(other_codes) and not replaced:
        return None
    matched_id = bool(codes & other_codes)
    shared = _words(text, anchors) & terms_at_root
    rare = {term for term in shared if incidence.get(term, 0) <= max(2, len(ctx["turns"]) // 80)}
    distinctive = _distinct(rare)
    nearby = number in local
    immediate = nearby and abs(root-number) == 1
    continuation = bool(_FOLLOW.search(text)) and number > root
    detailed = bool(_DETAIL.search(text))
    related = number in pinned
    same_record = number in direct
    similarity = _cosine(ctx,root,number)
    if not detailed and not same_record and not related and not matched_id and not distinctive:
        return None
    if same_record and (detailed or distinctive or nearby):
        reason, score = "same_record", 0.94
    elif matched_id:
        reason, score = ("verified_link" if related else "shared_identifier"), 0.96
    elif related and (detailed or distinctive or same_day or endpoint):
        reason, score = "verified_link", 0.91
    elif (nearby and distinctive and (detailed or continuation or same_day or similarity >= 0.55)
          and (distinctive >= 2 or continuation or _RESPONSIBILITY.search(text) or similarity >= 0.55)):
        reason, score = "local_shared_terms", 0.82 + 0.03 * distinctive
    elif immediate and detailed and continuation and (same_day or similarity >= 0.48):
        reason, score = "local_continuation", 0.79
    elif distinctive >= 2 and detailed and (same_day or similarity >= 0.66):
        reason, score = "repeated_topic", 0.81
    elif immediate and detailed and similarity >= 0.70:
        reason, score = "local_semantic", 0.77
    else:
        return None
    grounded = reason in {"same_record", "verified_link"}
    high = (grounded and bool(distinctive or detailed or same_day)
            and not _CONDITIONAL.search(text) and not _CONDITIONAL.search(ctx["turns"][root]["user"]))
    return {"turn":number, "relation":reason, "confidence":"high" if high else "medium",
            "score":round(score,4), "near":nearby,"distinct":distinctive,
            "date_match":same_day,"cosine":round(similarity,4)}


def expand(ctx, sources, *, blocked=(), max_extra=3, extra_budget=320):
    """Attach corroborated user utterances to accepted time or raw-text roots.

    sources = [{turn, required, day, ...}, ...], with an ISO day for a date
    event. Without day the source must be an explicit original-text hit.
    Caller commits all required IDs and preserves their atomic grouping.
    """
    include_weak = ctx.get("weak_event_links",False) is True
    audit = {"timelines":[], "rejected":{}, "weak_event_links": include_weak}
    result = {"candidates":[], "audit":audit}
    if not sources or max_extra <= 0 or extra_budget <= 0:
        return result
    now = instant(ctx["now"])
    delivered = set(ctx["delivered"])
    groups = _literal_groups(ctx,{s["turn"] for s in sources})
    # Two strong original hits may be in one chain. Keeping both as roots
    # would incorrectly exclude a not-yet-delivered root from the other's
    # details. Calendar roots are committed by their caller and stay distinct.
    if len(sources)>1 and all(not s.get("day") for s in sources):
        unique, accounted = [], set()
        for source in sorted(sources, key=lambda s: s["turn"] not in delivered):
            root = source["turn"]
            if root in accounted:
                continue
            unique.append(source)
            accounted.add(root)
            for component in groups:
                if root in component.refs:
                    accounted.update(component.refs)
        sources = unique
    requested = {n for s in sources for n in [s["turn"], *s.get("required", ())]}
    if include_weak:
        visible = _scoped(ctx,blocked,now)
    else:
        relevant = {i for n in requested for i in range(n-3,n+4)}
        relevant.update(i for group in groups for i in group.refs)
        scope = dict(ctx,turns={n:ctx["turns"][n] for n in relevant if n in ctx["turns"]})
        visible = _scoped(scope,blocked,now)
    skipped = Counter()
    accepted = []
    reserved = set()
    for source in sources:
        root = source["turn"]
        required = set(source.get("required", ())) | {root}
        if any(type(n) is not int or n not in visible for n in required):
            skipped["unauthorized_root"] += 1
            continue
        if any(_PRIVATE(visible[n]["user"]) or _HUSH(visible[n]["user"])
               or _HUSH_MORE.search(visible[n]["user"]) for n in required):
            skipped["private_root"] += 1
            continue
        accepted.append(source)
        reserved.update(required - delivered)
    if not accepted:
        audit["rejected"] = dict(skipped)
        return result
    reserve_cost = sum(ctx["cost"](n) for n in sorted(reserved))
    remaining = min(extra_budget, ctx["remaining"]-reserve_cost)
    if remaining <= 0:
        audit["rejected"] = {"no_budget":len(accepted)}
        return result
    emitted = set()
    for source in accepted:
        root = source["turn"]
        entry = visible[root]
        text = entry["user"]
        calendar = bool(source.get("day"))
        day = date.fromisoformat(source["day"]) if calendar else None
        seed_clock = instant(entry["time"])
        anchors = find(text,seed_clock.date())
        seed_words, codes = _words(text,anchors), identifiers(text)
        pinned, direct, terminal, origin, latest, replaced = set(), set(), set(), set(), set(), set()
        touching = [c for c in groups if root in c.refs]
        if not calendar and len(touching)>1:
            resolved = _specific_subjects(ctx["question"], touching)
            skipped["ambiguous_subject"] += len(touching) - len(resolved)
            if not resolved:
                continue
            touching = resolved
        for component in touching:
            if root not in component.refs or not component.refs.issubset(visible):
                continue
            if calendar and any({"cancel","drop"} & set(n["op"]) for n in component.nodes):
                continue
            pinned.update(component.refs)
            if not calendar:
                early, late, tips = _boundaries(component)
                terminal.update(late)
                origin.update(early)
                latest.update(tips)
                by_id = {node["id"]:node for node in component.nodes}
                for node in component.nodes:
                    for op, target, refs in zip(node["op"],node["target"],node["src"]):
                        if op == "replace":
                            old_refs = by_id[target]["source_ids"]
                            if root in old_refs:
                                replaced.update(refs)
                            if root in refs:
                                replaced.update(old_refs)
            for note in component.nodes:
                if root in note["source_ids"]:
                    direct.update(note["source_ids"])
        if include_weak:
            pool, local, incidence = _neighborhood(visible,root,seed_words,codes,pinned,ctx)
        else:
            pool = pinned
            local = {n for n in pinned if _local(visible,root,n)}
            incidence = {}
        pool = {n for n in pool if n in visible and n not in requested|delivered|emitted}
        # Calendar interactions may be casual greetings. An explicit query
        # identifies the stable subject better than an old utterance including
        # mutable details such as a superseded venue.
        intent = text if calendar else ctx["question"]
        guard = build_guard(dict(ctx, question=intent, delivered=[root], turns=visible, nodes=[],
                                 pool=[], vector=[], keyword=[], summary=[], proposed=[]), pool)
        offers = []
        for number in sorted(pool):
            proof = _evidence(ctx,source,seed_words,codes,day,local,pinned,direct,
                              visible[number],number,incidence,calendar,
                              number in terminal|origin|latest,number in replaced)
            if proof is None:
                continue
            if not include_weak and proof["relation"] not in ("same_record","verified_link"):
                continue
            identity = guard.assess([number])
            if (identity["decision"] == "conflict"
                    and not (number in replaced and identity["reason"] == "identifier_conflict")):
                skipped["identity_conflict"] += 1
                continue
            offers.append(proof)
        critical = terminal - delivered - requested - emitted
        if (not critical.issubset({p["turn"] for p in offers})
                or len(critical)+len(emitted)>max_extra
                or sum(ctx["cost"](n) for n in critical)>remaining):
            skipped["terminal_unavailable"] += 1
            continue
        offers.sort(key=lambda p:(p["turn"] not in critical, p["turn"] not in origin, p["turn"] not in latest,
                                  -p["score"],abs(p["turn"]-root),p["turn"]))
        timeline = dict(root=root, required=sorted(set(source.get("required",()))|{root}),
                        added=[],evidence=[], witnessed=sorted(pinned & delivered),
                        terminal=sorted(terminal),origin=sorted(origin))
        for proof in offers:
            if len(emitted) >= max_extra:
                break
            number = proof["turn"]
            cost = ctx["cost"](number)
            if cost>remaining:
                skipped["budget"] += 1
                continue
            emitted.add(number)
            remaining -= cost
            timeline["added"].append(number)
            timeline["evidence"].append(proof)
            result["candidates"].append(dict(turn=number,score=proof["score"],
                 group="event."+str(root),reason="event."+proof["relation"]))
        audit["timelines"].append(timeline)
    audit["rejected"] = dict(skipped)
    return result
