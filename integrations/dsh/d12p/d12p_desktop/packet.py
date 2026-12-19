"""Project trusted user turns, enrich the immutable baseline, then invoke the reader."""
from __future__ import annotations

from d12p_full_date import count_tokens, open_reader, render_baseline, restore
from d12p_links import enrich


def read_packet(packet, read, *, records=None, arm="full_date"):
    """The packet comes from a trusted host, never from model-supplied search arguments."""
    if "upstream_audit" in packet:
        raise ValueError("Expected an unaugmented input")
    if "memory" in packet:
        baseline=packet
    else:
        baseline=render_baseline(packet)
    prepared=enrich(baseline, records=records)
    result=read(prepared,arm)
    audit=result["audit"]
    raw=restore(result["memory"],audit.get("display",{}).get("edits",[]))
    if (restore(raw,audit["edits"])!=prepared["memory"] or
            count_tokens(result["memory"])>4500):
        raise ValueError("Inconsistent reader output")
    return dict(result,base_memory=baseline["memory"],baseline=prepared["memory"],
                source_map=prepared.get("source_map") or {
                    row["id"]:row["source"] for row in prepared["turns"]},
                upstream_audit=prepared["upstream_audit"],accepted=prepared.get("accepted",[]),
                delivered=prepared["delivered"],partial=prepared["partial"])


def enhance_packet(packet, *, provider=None, records=None, arm="full_date"):
    """Run a single authorized packet. Returns source IDs and an in-process audit trail.

    Keep the audit private. A consumer should present only authorized evidence in memory.
    """
    mode="provided" if provider is not None else "local"
    with open_reader(vector_mode=mode,provider=provider) as read:
        return read_packet(packet,read,records=records,arm=arm)
