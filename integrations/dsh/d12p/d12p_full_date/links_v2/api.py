"""Re-use the first draft with per-transaction disambiguation before packing."""
from d12p_full_date.links.preliminary.api import run as _propose
from .indexed import build


def run(ctx):
    output = _propose(ctx)
    candidates = output["candidates"]
    if not candidates:
        return output
    guard = build(ctx, [row["turn"] for row in candidates])
    audit = output["audit"]
    accepted = []
    removed = {}
    for chain in audit["chains"]:
        vote = guard.assess(chain["added"])
        if vote["decision"] == "conflict":
            removed[chain["group"]] = vote["reason"]
            continue
        accepted.append(chain)
    audit["chains"] = accepted
    audit["identity_rejections"] = removed
    if not accepted:
        audit["reason"] = "conflicting_subject"
    output["candidates"] = [row for row in candidates if row["group"] not in removed]
    return output

__all__ = ["run"]
