"""Use the detector explicitly selected by the host, never access a test-specific store."""
from .verified import propose


def assess(ctx):
    from d12p_full_date.evidence_v4 import legacy
    method=ctx.get("risk_model","T11")
    if method not in ("T11","T13"):
        raise ValueError("unknown detector")
    fn=legacy.run_t13 if method=="T13" else legacy.run
    return fn(ctx,excluded_history=ctx.get("excluded_history"))


def run(ctx):
    return propose(ctx,assess)
