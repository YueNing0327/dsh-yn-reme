"""Validate the caller's per-owner snapshot before linking any two pieces of evidence.

A target is a pointer to an earlier published description. Neither it nor its
operation proves that a new intention was carried out. Retain the actual
utterances, including old ones, and never write an inferred edge to the store.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import NamedTuple


CHANGES = frozenset({"add", "confirm", "edit", "replace", "cancel", "drop"})
STANDALONE = frozenset({"new", "none"})


class Component(NamedTuple):
    nodes: tuple[dict, ...]
    refs: frozenset[int]
    rank: int | None


def aware(stamp: str) -> datetime:
    value = datetime.fromisoformat(stamp)
    if value.utcoffset() is None:
        raise ValueError("snapshot has an unqualified time")
    return value


def _valid(node, by_id, source_is_safe, current, base):
    if (not isinstance(node.get("item"), str) or not node["item"].strip()
            or not isinstance(node.get("text"), str) or not node["text"].strip()):
        return False
    known = aware(node["known_at"])
    published = node["publish_seq"]
    if (type(published) is not int or not 0 < published <= base or known > current
            or node.get("created_at") and aware(node["created_at"]) > known):
        return False
    if node.get("revoked") or node.get("allowed") is False:
        return False
    sources, parents, operations, provenance = (
        node.get(field) for field in ("source_ids", "target", "op", "src")
    )
    if not all(type(values) is list and values for values in
               (sources, parents, operations, provenance)):
        return False
    if not (len(parents) == len(operations) == len(provenance)):
        return False
    if any(type(source) is not int or source > published or not source_is_safe(source, known)
           for source in sources):
        return False
    if not all(type(group) is list and group and all(type(s) is int for s in group)
               for group in provenance):
        return False
    if set(sources) != {s for group in provenance for s in group}:
        return False
    for parent, operation in zip(parents, operations):
        if parent is None:
            if operation not in STANDALONE:
                return False
            continue
        old = by_id.get(parent)
        if (not old or operation not in CHANGES or old["item"] != node["item"]
                or old["publish_seq"] >= published or aware(old["known_at"]) > known):
            return False
    return True


def components(ctx: dict) -> tuple[list[Component], int]:
    """Build directed and reverse adjacency as of the supplied time.

    Unpublished updates do not exist at this cutoff. A *visible* but revoked,
    malformed or untraceable member quarantines the entire connected component,
    so its predecessor cannot be revived through this channel.
    """
    turns = ctx["turns"]
    current = aware(ctx["now"])
    base = ctx.get("base", max(turns, default=0))
    denied = set(ctx.get("denied", ()))
    domain = ctx["domain"]
    if not domain or type(base) is not int or base < 0:
        raise ValueError("invalid scope")
    source_times = {}

    def source_is_safe(source, known):
        if source <= 0 or source > base or source in denied:
            return False
        turn = turns.get(source)
        if (not turn or type(turn.get("id")) is not int or turn["id"] != source
                or turn.get("domain", domain) != domain
                or turn.get("role", "user") != "user"
                or turn.get("revoked") or turn.get("allowed") is False
                or turn.get("user_index", 0) is None
                or not isinstance(turn.get("user"), str) or not turn["user"].strip()):
            return False
        if source not in source_times:
            source_times[source] = aware(turn["time"])
        return source_times[source] <= known

    by_id, blocked = {}, set()
    adjacent = defaultdict(set)
    for node in ctx["nodes"]:
        identifier = node.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("missing identity")
        if node.get("domain") != domain:
            # Other owners cannot shadow IDs, alter ranks, or affect lexical statistics.
            continue
        try:
            if node["publish_seq"] > base or aware(node["known_at"]) > current:
                continue
        except (TypeError, ValueError, KeyError, OverflowError):
            blocked.add(identifier)
        if identifier in by_id:
            blocked.add(identifier)
        by_id[identifier] = node
        parents = node.get("target")
        if type(parents) is list:
            for parent in parents:
                if isinstance(parent, str):
                    adjacent[parent].add(identifier)
                    adjacent[identifier].add(parent)
    for identifier, node in by_id.items():
        try:
            if not _valid(node, by_id, source_is_safe, current, base):
                blocked.add(identifier)
        except (KeyError, ValueError, TypeError, OverflowError):
            blocked.add(identifier)
    ranks = {frozenset(group): rank for rank, group in
             enumerate(ctx.get("summary_groups", ()), start=1)}
    visited, result, rejected = set(), [], 0
    for identifier in by_id:
        if identifier in visited:
            continue
        pending = [identifier]
        members = set()
        while pending:
            key = pending.pop()
            if key not in members:
                members.add(key)
                pending.extend(adjacent.get(key, ()))
        visited.update(members)
        if blocked.intersection(members) or any(key not in by_id for key in members):
            rejected += 1
            continue
        entries = tuple(sorted((by_id[key] for key in members),
                               key=lambda x: (x["publish_seq"], x["id"])))
        if all(set(entry["op"]) == {"none"} for entry in entries):
            continue
        refs = frozenset(s for n in entries for s in n["source_ids"])
        result.append(Component(entries, refs, ranks.get(frozenset(members))))
    return result, rejected


def describe(component: Component) -> list[dict]:
    """Audit material only. Deliberately exclude paraphrases and generated answers."""
    return [{field: node[field] for field in
             ("id", "known_at", "publish_seq", "source_ids", "target", "op", "src")}
            for node in component.nodes]
