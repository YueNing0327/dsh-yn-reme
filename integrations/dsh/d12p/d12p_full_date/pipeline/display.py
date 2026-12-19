"""Quote-bound highlights. This is an optional rendering study, never a prompt edit.

D12 T11 convention retained from the original reader:
at most three trusted user lines are marked before the timestamp. Preserve
all native sections and never replace the user's words with generated ones.
"""
from __future__ import annotations

from d12p_full_date.shared.render import original, count_tokens, digest, restore, require

TAG = "【重点】"


def locate(ctx, memory, ranked_turns):
    """Return offsets in the emitted memory and the corresponding original utterance.

    The D12 matcher may prove delivery over several physical chunks. In that
    case use the exact initial quote span only and declare its completeness.
    Never mark a bare continuation or assistant text.
    """
    if not memory or not ranked_turns:
        return []
    turns = ctx["turns"]
    wanted = list(dict.fromkeys(ranked_turns))[:3]
    ranges = {}
    boundaries = list(original()._SECTION.finditer(memory))
    limit = next((m.start() for m in boundaries if m[1] != "最近对话"), len(memory))
    headers = list(original()._HEADER.finditer(memory, 0, limit))
    for index, header in enumerate(headers):
        turn_id = int(header[2])
        if turn_id not in wanted or turn_id not in turns or header[3] != "3":
            continue
        row = turns[turn_id]
        if row["time"][:10] != header[1]:
            continue
        prefix = f'[{row["time"]}] 用户：'
        position = header.end()
        if not memory.startswith(prefix, position):
            continue
        start = position + len(prefix)
        original_text = row["user"]
        if not original_text.strip():
            continue
        stop = headers[index + 1].start() if index + 1 < len(headers) else limit
        if start + len(original_text) <= stop and memory.startswith(original_text, start):
            quote = original_text
        else:
            quote = memory[start:stop].partition("\n\n小满：")[0].partition("\n\n【最近对话】")[0].rstrip()
            if not quote.strip() or not original_text.startswith(quote):
                continue
        end = start + len(quote)
        if turn_id in ranges and ranges[turn_id]["source_end"] >= len(quote):
            continue
        ranges[turn_id] = {
            "turn": turn_id, "role": "user", "time": row["time"], "rank": wanted.index(turn_id) + 1,
            "start": start, "end": end, "line_start": position,
            "source_start": 0, "source_end": len(quote), "sha256": digest(quote),
            "contiguous_full": quote == original_text,
        }
    return [ranges[number] for number in wanted if number in ranges]


def _highlight(ctx, memory, spans, prior):
    slots = {edit["offset"]: edit["text"] for edit in prior["edits"]}
    marked = []
    output = prior["memory"]
    for span in spans:
        position = span["line_start"]
        if position <= 0 or memory[position - 1] != "\n":
            continue
        candidate = dict(slots)
        candidate[position] = slots.get(position, "") + TAG
        trial = memory
        for offset in sorted(candidate, reverse=True):
            trial = trial[:offset] + candidate[offset] + trial[offset:]
        if count_tokens(trial) <= ctx["limit"]:
            output, slots = trial, candidate
            marked.append(span["turn"])
    edits = [{"offset": position, "text": slots[position]} for position in sorted(slots)]
    proof = dict(prior["audit"], marked=marked, applied=bool(edits), date_applied=bool(prior["edits"]),
                 tokens_after=count_tokens(output), after_sha=digest(output))
    return {"memory": output, "edits": edits, "audit": proof}


def overlay(ctx, result, mode):
    """Apply an optional second layer; the raw-source edit ledger stays intact."""
    audit = result["audit"]
    memory = result["memory"]
    require(mode in {"clock_date", "focus_mark", "full_date", "full_date_focus"}, "unrecognized study arm")
    record = {"memory": memory, "edits": [], "audit": {}}
    if mode in ("clock_date", "full_date", "full_date_focus"):
        from d12p_full_date.clockwork_v3.annotation import annotate
        record = annotate(ctx, memory, result["added"], audit["modules"]["clockwork"])
        record["audit"]["date_applied"] = bool(record["edits"])
        record["audit"]["marked"] = []
    if mode in ("focus_mark", "full_date_focus"):
        record = _highlight(ctx, memory, audit["focus_spans"], record)
    output = record["memory"]
    require(restore(output, record["edits"]) == memory, "non-reversible display")
    require(count_tokens(output) <= ctx["limit"], "display exceeds token budget")
    audit["display"] = {"kind": mode, "edits": record["edits"], "audit": record["audit"],
                        "before_sha": digest(memory), "after_sha": digest(output)}
    audit["new_sha"], audit["tokens_after"] = digest(output), count_tokens(output)
    if output != memory:
        audit["reason"] = "display"
        for span in audit["focus_spans"]:
            shift = sum(len(edit["text"]) for edit in record["edits"] if edit["offset"] <= span["line_start"])
            for field in ("line_start", "start", "end"):
                span[field] += shift
            require(digest(output[span["start"]:span["end"]]) == span["sha256"],
                    "highlight moved source")
    result["memory"] = output
    return result
