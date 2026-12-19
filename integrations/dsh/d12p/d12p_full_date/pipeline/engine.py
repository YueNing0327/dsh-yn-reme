"""Read-only orchestration: scoped proposals, optional sufficiency gate, one final pack.

The native D12P result is immutable. Each extension may nominate only existing
user-turn IDs; the only rendered text comes from shared.render.
"""
from __future__ import annotations

from collections import defaultdict
from importlib import import_module
from math import isfinite
from time import perf_counter

from d12p_full_date.shared.render import (MAX_TOKENS, attach_costs, count_tokens, coverage, digest, encode,
                           render, require, timestamp)
from .display import locate, overlay
from .semantic import check as check_semantic_view
from .permissions import Grant,restrictions,check_unchanged

FEATURES = ("links", "packing", "clockwork", "evidence", "repair")
ORDER = ("clockwork", "links", "evidence", "repair", "packing")
REVISION = ("links", "packing", "clockwork", "evidence", "repair")
# The original retrieval and delivery layers are identical across the factorial.
ARMS = {
    "D12P": (),
    "five3": (*FEATURES,"five3"),
    "evidence_v4": (*FEATURES,"evidence_v4"),
    "repair_v4": (*FEATURES,"repair_v4"),
    "full": FEATURES,
    "without_evidence": ("links","packing","clockwork","repair"),
}
STUDIES = {
    "cosine3": ("repair","cosine3"),
    "cosine_count": ("repair","cosine_count"),
    "cosine_budget": ("repair","cosine_budget"),
    "guarded": (*FEATURES,"guarded"),
}
COSINE={"cosine3","cosine_count","cosine_budget"}
EXTRA=("five3","evidence_v4","repair_v4",*STUDIES)


def _stamp(value):
    try:
        return timestamp(value)
    except (TypeError, ValueError):
        return None


def _eligible(row, domain):
    return (row.get("domain", domain) == domain and row.get("scope", domain) == domain
            and row.get("allowed", True) is True and row.get("authorized",True) is True
            and not any(row.get(flag) for flag in ("denied", "revoked", "withdrawn", "private", "ban", "deleted")))


def _nodes(ctx, turns, clock):
    """Ignore unpublished material; quarantine components with invalid visible members."""
    from d12p_full_date.links.preliminary.graph import _valid

    domain = ctx["domain"]
    visible = {}
    bad = set()
    neighbors = defaultdict(set)
    for row in ctx.get("nodes", ()):
        key = row.get("id")
        publish = row.get("publish_seq")
        known = _stamp(row.get("known_at"))
        if row.get("domain") != domain:
            continue
        if (known and known > clock) or (type(publish) is int and publish > ctx["base"]):
            continue
        if type(key) is not str or not key.strip():
            continue
        if key in visible or not _eligible(row, domain):
            bad.add(key)
        visible[key] = row
        for target in row["target"] if type(row.get("target")) is list else ():
            if type(target) is str:
                neighbors[key].add(target)
                neighbors[target].add(key)
    def safe_source(number, known):
        return (number in turns and turns[number]["user"].strip()
                and timestamp(turns[number]["time"]) <= known)

    # Reuse the relation module's structural validator even if links are off.
    # An invalid source or target can otherwise reach a different lane via the ranking.
    for key, row in visible.items():
        try:
            if not _valid(row, visible, safe_source, clock, ctx["base"]):
                bad.add(key)
        except (KeyError, TypeError, ValueError, OverflowError):
            bad.add(key)
    for target in neighbors:
        if target not in visible:
            bad.add(target)
    pending = list(bad)
    while pending:
        for neighbor in neighbors[pending.pop()]:
            if neighbor not in bad:
                bad.add(neighbor)
                pending.append(neighbor)
    return {k: v for k, v in visible.items() if k not in bad}


def prepared(ctx):
    """Restrict every branch, including the direct packing route, to the same snapshot."""
    denied = restrictions(ctx)
    clock = timestamp(ctx["now"])
    domain = ctx["domain"]
    base = ctx.get("base", max(ctx["turns"], default=0))
    require(type(base) is int and base >= 0 and type(domain) is str and domain.strip(), "invalid scope")
    turns = {}
    for number, row in ctx["turns"].items():
        valid = (type(number) is int and 0 < number <= base and number not in denied
                 and type(row.get("id")) is int and row["id"] == number and _eligible(row, domain)
                 and row.get("role", "user") == "user" and type(row.get("user")) is str)
        date = _stamp(row.get("time"))
        if not valid or date is None or date > clock or (row.get("user_index", 0) is None and row["user"]):
            continue
        if row.get("known_at"):
            known = _stamp(row["known_at"])
            if known is None or known > clock or known < date:
                continue
        turns[number] = row
    tokens = count_tokens(ctx["memory"])
    limit = ctx.get("limit", MAX_TOKENS)
    require(tokens == ctx.get("tokens", tokens) and type(limit) is int and tokens <= limit <= MAX_TOKENS,
            "unverified memory budget")
    scoped = dict(ctx, turns=turns, base=base, denied=sorted(denied),tokens=tokens,
                  limit=limit, remaining=limit - tokens, evidence={}, proposed=[])
    scoped.pop("revoked",None)
    scoped.pop("withdrawn",None)
    scoped["_original_grant"]=Grant(ctx)
    nodes = _nodes(scoped, turns, clock)
    adjacent = defaultdict(set)
    for identifier, row in nodes.items():
        for target in row["target"]:
            if target is not None:
                adjacent[identifier].add(target)
                adjacent[target].add(identifier)
    groups = []
    for group in ctx.get("summary_groups", ()):
        if not group or len(set(group)) != len(group) or not set(group) <= nodes.keys():
            continue
        pending, reached = [group[0]], set()
        while pending:
            key = pending.pop()
            if key not in reached:
                reached.add(key)
                pending.extend(adjacent[key] - reached)
        if reached == set(group):
            groups.append(group)
    approved = {n for group in groups for uid in group for n in nodes[uid]["source_ids"]}
    scoped.update(nodes=list(nodes.values()), summary_groups=groups,
                  summary=[n for n in ctx.get("summary", ()) if n in approved])
    for field in ("pool", "keyword", "vector", "delivered", "partial"):
        scoped[field] = list(dict.fromkeys(n for n in ctx.get(field, ()) if type(n) is int and n in turns))
    require(not set(scoped["delivered"]).intersection(scoped["partial"]), "ambiguous delivery")
    if ctx["memory"]:
        if denied:
            from d12p_full_date.shared.render import original
            require(not {int(h[2]) for h in original()._HEADER.finditer(ctx["memory"])}.intersection(denied),
                    "forbidden original source")
        complete, fragments = coverage(ctx["memory"], turns, base)
        require(set(complete) == set(scoped["delivered"]) and set(fragments) == set(scoped["partial"]),
                "delivery does not match admitted user sources")
    check_semantic_view(scoped)
    return attach_costs(scoped)


def _atomic_groups(proposals):
    """Merge overlapping groups, preserving implicit dependency closure even without packing."""
    grouped = defaultdict(set)
    components = []
    for p in proposals:
        number = p["turn"]
        grouped[p.get("group") or ("turn", number)].add(number)
    for members in grouped.values():
        separate = []
        for earlier in components:
            if members.intersection(earlier):
                members |= earlier
            else:
                separate.append(earlier)
        components = separate + [members]
    return components


def _basic_select(ctx, units):
    priority = defaultdict(float)
    for item in ctx["proposed"]:
        priority[item["turn"]] = max(item["score"], priority[item["turn"]])
    selected, remaining = [], ctx["remaining"]
    for group in sorted(units, key=lambda u: (-max(priority[n] for n in u), min(u))):
        if not group.isdisjoint(ctx.get("clock_blocked", ())):
            continue
        price = sum(ctx["cost"](n) for n in group)
        if price <= remaining:
            selected.extend(sorted(group))
            remaining -= price
    return selected


def _evidence_check(data, delivered):
    risk = data["risk"]
    require(type(risk) in (int, float) and isfinite(risk) and 0 <= risk <= 1
            and type(data["insufficient"]) is bool, "invalid evidence result")
    require(all(type(n) is int and n in delivered for n in data["focus"]), "ungrounded focus")


def _assess(ctx):
    check_unchanged(ctx,ctx["denied"])
    selector=import_module("d12p_full_date.evidence_"+ctx["evidence_revision"]+".legacy")
    signal=selector.run(ctx,excluded_history=ctx.get("excluded_history"))
    check_unchanged(ctx,ctx["denied"])
    return signal


def _invoke(ctx, name):
    check_unchanged(ctx,ctx["denied"])
    then = perf_counter()
    if name=="evidence":
        output=_assess(ctx)
    elif name=="repair":
        component=import_module("d12p_full_date.repair_"+ctx["repair_revision"]+".verified")
        output=component.propose(ctx,_assess)
        require(output["audit"].get("stop_reason")!="invalid_snapshot","repair snapshot refused")
    else:
        output=import_module("d12p_full_date."+name+"_v3.api").run(ctx)
    elapsed = (perf_counter() - then) * 1000
    check_unchanged(ctx,ctx["denied"])
    require(type(output) is dict, "non-dictionary component output")
    return output, round(elapsed, 4)


def _audit_base(ctx, features):
    memory_hash = digest(ctx["memory"])
    return {
        "enabled": list(features), "modules": {}, "elapsed_ms": {}, "cache_hits": [],
        "orig_sha": memory_hash, "new_sha": memory_hash, "added_turns": [], "edits": [],
        "delivered": list(ctx["delivered"]), "partial": list(ctx["partial"]),
        "proposed": [], "selected": [], "tokens_before": ctx["tokens"], "tokens_after": ctx["tokens"],
        "error": "", "reason": "disabled" if not features else "no_change",
        "evidence": {}, "final_evidence": {}, "focus_spans": [],
    }


def _control(scoped, name, memo):
    """Bounds use only actual count or cost of the same question's full packet."""
    if name=="cosine3":
        return dict(policy="cosine",turns=3,extra=None,reference=None)
    if name not in COSINE:
        return dict(policy="incremental",turns=None,extra=None,reference=None)
    if "full_limits" not in memo:
        _evaluate(scoped,FEATURES,memo)
    bounds=memo["full_limits"]
    if name=="cosine_count":
        return dict(policy="matched",turns=bounds["turns"],extra=None,reference=bounds)
    return dict(policy="matched",turns=None,extra=bounds["extra"],reference=bounds)


def _evaluate(scoped, enabled, memo):
    """The case-local memo can reuse identical work between arms of one immutable request."""
    require(not set(enabled).difference(FEATURES + EXTRA), "unknown feature")
    features = tuple(name for name in FEATURES if name in enabled)
    modifiers = tuple(name for name in EXTRA if name in enabled)
    require(len(modifiers) <= 1, "incompatible study arms")
    if modifiers:
        require((*features, *modifiers) in (ARMS|STUDIES).values(), "only predeclared study arms")
    variant=modifiers[0] if modifiers else ""
    control=variant in COSINE
    scheme=_control(scoped,variant,memo)
    risk_model="T11"
    revision = REVISION
    ctx = dict(scoped, proposed=[], evidence={}, risk_model=risk_model, revision=revision)
    protected=variant=="guarded"
    if protected:
        from d12p_full_date.links_guard.api import protect
        ctx=protect(ctx)
        check_unchanged(ctx,scoped["denied"])
    gate_version="v3" if variant in ("five3", "repair_v4") else "v4"
    recall_version="v3" if variant in ("five3", "evidence_v4") else "v4"
    ctx.update(evidence_revision=gate_version,repair_revision=recall_version,
               repair_policy=scheme["policy"],repair_max_turns=scheme["turns"],
               repair_max_tokens=scheme["extra"])
    ctx["clock_blocked"] = []
    ctx["clock_mode"] = "disabled"
    ctx["clock_expand"] = "clockwork" in features and "links" in features
    ctx["weak_event_links"] = False
    ctx["evidence_policy"] = "joint_calibrated"
    ctx["proposals_only"] = False
    audit = _audit_base(ctx, features)
    if not features:
        ctx["semantic"] = None
        ctx["semantic_audit"] = {"status":"disabled"}
    audit["comparison"]=dict(guard=protected,gate=gate_version,repair=recall_version,**scheme)
    if protected:
        audit["comparison"]["excluded_nodes"]=len(scoped["nodes"])-len(ctx["nodes"])
    audit["semantic"] = dict(ctx.get("semantic_audit", {"status":"disabled"}))
    audit["clock_expand"] = ctx["clock_expand"]
    audit["weak_event_links"] = ctx["weak_event_links"]
    audit["evidence_policy"] = ctx["evidence_policy"]
    audit["study"] = modifiers[0] if modifiers else ""
    audit["requested_model"] = risk_model
    audit["revision"] = list(revision)
    if not features:
        return {"memory": ctx["memory"], "added": [], "audit": audit}
    for name in ORDER:
        if name not in features:
            continue
        if name == "repair" and ctx["evidence"] and not ctx["evidence"]["insufficient"]:
            audit["modules"]["repair"] = {
                "candidates": [], "audit": {"trigger": False, "stop_reason": "sufficient", "mode": "gated"}}
            audit["elapsed_ms"]["repair"] = 0
            continue
        # Data seen by these modules is identical across arms only for identical
        # predecessor outputs. A memo is never shared across cases or domains.
        identity = (name, risk_model, encode(ctx["proposed"]), encode(ctx["evidence"]),
                    tuple(ctx["clock_blocked"]), ctx["proposals_only"] if name == "packing" else False)
        if name == "evidence":
            identity = ("final", risk_model, audit["orig_sha"])
        elif name in ("links", "clockwork"):
            identity = (name, encode(ctx["proposed"]),tuple(ctx["clock_blocked"]))
        projection = bool(ctx.get("semantic") is not None)
        site=(gate_version if name in ("evidence","repair","packing") else None,
              recall_version if name=="repair" else None,protected,
              variant if control else None)
        identity = (site,tuple(revision), projection, ctx["clock_expand"],ctx["weak_event_links"],
                    ctx["clock_mode"],tuple(ctx["clock_blocked"]),
                    ctx["evidence_policy"] if name in ("evidence","repair","packing") else None,identity)
        if identity not in memo:
            memo[identity] = _invoke(ctx, name)
        else:
            audit["cache_hits"].append(name)
        result, elapsed = memo[identity]
        audit["modules"][name] = result
        audit["elapsed_ms"][name] = elapsed
        if name == "clockwork":
            ctx["clock_mode"] = result["audit"].get("mode", "unknown")
            ctx["clock_blocked"] = sorted({n for n in result["audit"].get("blocked_turns", ())
                                           if type(n) is int and n in ctx["turns"]})
            audit["clock_blocked"] = sorted(set(ctx["clock_blocked"]))
        if name == "evidence":
            _evidence_check(result, ctx["delivered"])
            ctx["evidence"] = audit["evidence"] = result
        elif name != "packing":
            for raw in result["candidates"]:
                turn, score = raw["turn"], raw["score"]
                require(type(turn) is int and turn in ctx["turns"] and turn not in ctx["delivered"]
                        and ctx["turns"][turn]["user"].strip(), "proposal lacks a new user source")
                require(type(score) in (int, float) and isfinite(score) and 0 <= score <= 1,
                        "invalid candidate score")
                require(type(raw.get("group", "")) is str and type(raw["reason"]) is str,
                        "invalid proposal")
                ctx["proposed"].append(dict(raw, source=name))
            ctx["proposed"].sort(key=lambda p: ("links","clockwork","repair").index(p["source"]))
    proposals = ctx["proposed"]
    units = _atomic_groups(proposals)
    audit["proposed"] = proposals
    admissible = {p["turn"] for p in proposals}
    if control:
        chosen=[p["turn"] for p in proposals]
        require(chosen==audit["modules"]["repair"]["audit"].get("selection_order",[]),
                "cosine proposal order changed")
    elif "packing" in features:
        chosen = audit["modules"]["packing"]["selected"]
        if not ctx["proposals_only"]:
            for lane in ("vector", "keyword", "pool", "summary"):
                admissible.update(ctx[lane])
    else:
        chosen = _basic_select(ctx, units)
    require(type(chosen) is list and all(type(n) is int and n in admissible for n in chosen),
            "selected item not nominated")
    selected = set(chosen)
    require(selected.isdisjoint(ctx["clock_blocked"]), "suppressed clock source reintroduced")
    require(all(not u.intersection(selected) or u <= selected for u in units), "broken group")
    require(len(selected) == len(chosen) and not selected.intersection(ctx["delivered"]),
            "duplicate or already delivered source")
    if not control:
        require(sum(ctx["cost"](n) for n in selected) <= ctx["remaining"], "selection above budget")
    ordered = sorted(selected)
    check_unchanged(ctx,scoped["denied"])
    if not ctx["memory"] and ordered:
        # The frozen request has no native related-memory section. Leave it byte-identical.
        audit["reason"] = "no_native_section"
        ordered = []
    audit["selected"] = chosen
    memory, edits = render(ctx, ordered)
    tokens = count_tokens(memory) if ordered else ctx["tokens"]
    audit.update(new_sha=digest(memory), added_turns=ordered, edits=edits, tokens_after=tokens)
    if control:
        require(scheme["turns"] is None or len(ordered)<=scheme["turns"],"control exceeded arm count")
        require(scheme["extra"] is None or tokens-ctx["tokens"]<=scheme["extra"],"control exceeded arm tokens")
    if features==FEATURES and not variant:
        bounds=dict(turns=len(ordered),extra=tokens-ctx["tokens"],sha=audit["new_sha"])
        require(memo.get("full_limits",bounds)==bounds,"inconsistent main-arm bounds")
        memo["full_limits"]=bounds
    if ordered:
        audit["reason"] = "added"
    if ctx["evidence"] or "repair" in features:
        final_ids = sorted(set(ctx["delivered"]).union(ordered))
        complete, fragments = coverage(memory, ctx["turns"], ctx["base"])
        require(set(final_ids) == set(complete), "delivered quotation mismatch")
        final_ctx = dict(ctx, memory=memory, tokens=tokens, remaining=ctx["limit"] - tokens,
                         delivered=complete, partial=fragments, evidence={})
        final_key = ((gate_version,None,protected,None),tuple(revision),
                     bool(ctx.get("semantic") is not None), ctx["clock_expand"],ctx["weak_event_links"],
                     ctx["clock_mode"],tuple(ctx["clock_blocked"]),
                     ctx["evidence_policy"],
                     ("final", risk_model, audit["new_sha"]))
        if final_key not in memo:
            memo[final_key] = _invoke(final_ctx, "evidence")
        else:
            audit["cache_hits"].append("final_evidence")
        final, elapsed = memo[final_key]
        _evidence_check(final, final_ids)
        audit["final_evidence"] = final
        audit["focus_spans"] = locate(final_ctx, memory, final["focus"])
        audit["elapsed_ms"]["final_evidence"] = elapsed
    result = {"memory": memory, "added": ordered, "audit": audit}
    return result


def evaluate(ctx, enabled=FEATURES):
    """Run one configuration on one scoped request. Unknown or invalid input raises."""
    scoped=prepared(ctx)
    output=_evaluate(scoped, enabled, {})
    check_unchanged(ctx,scoped["denied"])
    return output


def evaluate_arms(ctx, arms=ARMS):
    """Yield named arms with no cross-item state, all anchored to the same baseline."""
    scoped = prepared(ctx)
    memo = {}
    for name, enabled in arms.items():
        check_unchanged(ctx,scoped["denied"])
        output=_evaluate(scoped, enabled, memo)
        check_unchanged(ctx,scoped["denied"])
        yield name,output
