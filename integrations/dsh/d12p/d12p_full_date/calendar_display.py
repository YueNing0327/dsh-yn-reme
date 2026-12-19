"""Verified temporal display on an unmodified parent packet."""
from copy import deepcopy
PROFILE="full_date"

def full_date(ctx,result):
    from d12p_full_date.pipeline import engine
    from d12p_full_date.pipeline.display import overlay
    from d12p_full_date.pipeline.permissions import check_unchanged
    from d12p_full_date.shared.render import count_tokens,digest,render,restore,require
    scoped=engine.prepared(ctx)
    parent=result["audit"]
    require(parent["enabled"]==list(engine.ARMS["full"]) and not parent.get("study")
            and not parent["error"] and "display" not in parent,"expected a pure full parent")
    require(parent["comparison"]==dict(guard=False,gate="v4",repair="v4",policy="incremental",
                                       turns=None,extra=None,reference=None),"wrong variant")
    decision=parent["semantic"]
    binding=scoped.get("semantic_audit",{"status":"disabled"})
    require(all(binding.get(k)==decision.get(k) for k in
                ("source_digest","status","encoder","vectors_digest")),"stale retrieval snapshot")
    added=result["added"]
    require(added==parent["added_turns"]==sorted(set(added)) and
            set(added)==set(parent["selected"]) and not set(added).intersection(parent["clock_blocked"]),
            "mismatched selection")
    raw=result["memory"]
    require(parent["orig_sha"]==digest(scoped["memory"]) and parent["new_sha"]==digest(raw)
            and render(scoped,added)==(raw,parent["edits"]) and parent["tokens_after"]==count_tokens(raw),
            "stale source material")
    signed=parent["modules"]["clockwork"]
    scoped.update(clock_expand=True,weak_event_links=False,clock_blocked=parent["clock_blocked"],
                  clock_mode=signed["audit"].get("mode","unknown"),proposed=parent["proposed"],
                  evidence=parent["evidence"],risk_model="T11",revision=engine.REVISION)
    output={"memory":raw,"added":list(added),"audit":deepcopy(parent)}
    output["audit"]["study"]=PROFILE
    overlay(scoped,output,PROFILE)
    display=output["audit"]["display"]
    require(restore(output["memory"],display["edits"])==raw and display["before_sha"]==parent["new_sha"]
            and output["added"]==added and output["audit"]["tokens_after"]<=min(scoped["limit"],parent["tokens_after"]+256),
            "display not reversible")
    check_unchanged(ctx,scoped["denied"])
    return output
