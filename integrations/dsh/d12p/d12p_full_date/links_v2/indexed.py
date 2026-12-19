"""Seeded closure adapter for callers that know their full working set."""
from collections import defaultdict
from .guard import build as _guard


def build(ctx, numbers=None):
    """Evaluate only complete explicit components incident to queried source IDs.

    This is valid for already scoped contexts. References outside the supplied
    set cannot receive extra protection from this instance. The default is
    the packing pool including all proposal lanes. For open-ended later retrieval
    use guard.build(ctx).
    """
    if numbers is None:
        numbers = {n for k in ("pool", "vector", "keyword", "summary")
                   for n in ctx.get(k, ())}
        numbers.update(p.get("turn") for p in ctx.get("proposed", ()))
    seeds = set(numbers)
    nodes = ctx.get("nodes", ())
    if not seeds or not nodes:
        return _guard(dict(ctx, nodes=[], _guard_contrast=seeds))
    adjacency = defaultdict(set)
    keep = set()
    for row in nodes:
        key = row.get("id")
        for parent in row.get("target", ()) or ():
            if isinstance(parent, str):
                adjacency[key].add(parent)
                adjacency[parent].add(key)
        if not seeds.isdisjoint(row.get("source_ids", ()) or ()):
            keep.add(key)
    keep.intersection_update(adjacency)
    pending = list(keep)
    while pending:
        new = adjacency[pending.pop()] - keep
        pending.extend(new)
        keep.update(new)
    scoped = [n for n in nodes if n.get("id") in keep]
    return _guard(dict(ctx, nodes=scoped, _guard_contrast=seeds))


def assess(ctx, numbers=None):
    selection = None if numbers is None else set(numbers)
    return build(ctx, selection).assess(selection)
