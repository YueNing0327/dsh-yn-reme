"""Third-format driver, with the same detector for initial assessment and dry runs."""
from .verified import propose


def assess(ctx):
    revision=ctx.get("revision",("evidence",))
    if "evidence" in revision:
        from d12p_full_date.evidence_v3 import legacy
    else:
        from d12p_full_date.evidence_v2 import legacy
    name=ctx.get("risk_model","T11")
    if name not in ("T11","T13"):
        raise ValueError("unsupported risk head")
    function=legacy.run_t13 if name=="T13" else legacy.run
    return function(ctx,excluded_history=ctx.get("excluded_history"))


def run(ctx):
    return propose(ctx,assess)
