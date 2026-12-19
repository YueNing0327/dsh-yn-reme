"""Verified D12P tokenizer, native coverage, source-only chronological insertions."""
from __future__ import annotations

from bisect import bisect_left
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
MAX_TOKENS = 4500


def require(valid, message):
    if not valid:
        raise ValueError(message)


def digest(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return sha256(data).hexdigest()


def encode(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def pinned(path, signature):
    path = Path(path)
    require(path.resolve(strict=True) == path, "redirected input: " + path.name)
    data = path.read_bytes()
    require(digest(data) == signature, "changed frozen input: " + path.name)
    return data


from . import format as _format

def original():
    return _format


def count_tokens(text):
    return original().count_tokens(text)


def timestamp(stamp):
    return original()._time(stamp)


def source(turn):
    return original()._Turn(turn["time"], timestamp(turn["time"]), turn["user"])


def coverage(memory, turns, base):
    """Use the frozen matcher's exact distinction between full evidence and fragments."""
    if not memory:
        return [], []
    if memory.startswith('【相关记忆】\n\n\n【作答契约】\n') and '========== daily/' not in memory:
        return [], []
    header = original()._HEADER
    references = {int(match[2]) for match in header.finditer(memory)
                  if int(match[2]) <= base}
    snapshot = SimpleNamespace(turns={n: source(turns[n]) for n in references if n in turns})
    _, seen, complete = original()._native_coverage(memory, snapshot, base)
    return sorted(complete), sorted(seen - complete)


def block(turn):
    """No model-generated strings or summary text ever enter this block."""
    require(type(turn["id"]) is int and 0 < turn["id"] <= 999999, "unsupported source number")
    user = turn["user"]
    require(type(user) is str and user.strip(), "missing user text")
    require(not re.search(r"(?:^|\n)(?:========== daily/|【(?:相关记忆|最近对话|作答核对|作答契约|现在)】)",
                          user), "ambiguous source boundary")
    return source(turn).render(turn["id"])[2:]


def attach_costs(ctx):
    """Attach the local tokenizer and per-item cost to an already scoped input, in place."""
    turns = ctx["turns"]
    costs = {}

    def cost(turn_id):
        if turn_id not in costs:
            require(turn_id in turns, "cannot price invisible turn")
            try:
                rendered = block(turns[turn_id])
            except ValueError:
                costs[turn_id] = MAX_TOKENS + 1
            else:
                # Conservative at both the existing and inserted boundaries.
                costs[turn_id] = max(count_tokens("\n\n" + rendered), count_tokens(rendered + "\n\n")) + 1
        return costs[turn_id]

    ctx["count_tokens"] = count_tokens
    ctx["cost"] = cost
    ctx.setdefault("tokens", count_tokens(ctx["memory"]))
    ctx.setdefault("limit", MAX_TOKENS)
    ctx.setdefault("remaining", ctx["limit"] - ctx["tokens"])
    return ctx


def restore(memory, edits):
    """Undo edits in their original offset order, checking every inserted byte."""
    previous = -1
    result = memory
    for edit in edits:
        offset, text = edit["offset"], edit["text"]
        require(type(offset) is int and previous < offset <= len(result), "invalid edit position")
        require(text and result.startswith(text, offset), "irreversible source edit")
        result = result[:offset] + result[offset + len(text):]
        previous = offset
    return result


def render(ctx, selected):
    memory = ctx["memory"]
    if not selected:
        return memory, []
    require(len(set(selected)) == len(selected), "duplicate addition")
    require(not set(selected).intersection(ctx["delivered"]), "already complete")
    require(not set(selected).intersection(ctx.get("denied", ())), "denied source")
    require(memory.startswith("【相关记忆】\n"), "no native related-memory section")
    boundary = original()._SECTION.search(memory)
    require(boundary is not None, "missing native insertion boundary")
    end = boundary.start()
    headers = list(original()._HEADER.finditer(memory, 0, end))
    order = [int(match[2]) for match in headers]
    sorted_input = order == sorted(order)
    edits = {}
    now = timestamp(ctx["now"])
    for number in sorted(selected):
        require(type(number) is int and number in ctx["turns"] and 0 < number <= ctx["base"],
                "unavailable source")
        turn = ctx["turns"][number]
        require(turn["id"] == number and turn.get("domain", ctx["domain"]) == ctx["domain"],
                "source domain or identity")
        require(timestamp(turn["time"]) <= now, "future source")
        rendered = block(turn)
        position = bisect_left(order, number) if sorted_input else len(order)
        if position < len(order):
            offset = headers[position].start()
            insertion = rendered + "\n\n"
        else:
            offset = end
            insertion = ("\n\n" if headers or edits else "") + rendered
        edits[offset] = edits.get(offset, "") + insertion
    records = [{"offset": offset, "text": edits[offset]} for offset in sorted(edits)]
    result = memory
    for record in reversed(records):
        offset = record["offset"]
        result = result[:offset] + record["text"] + result[offset:]
    require(restore(result, records) == memory, "base not byte-recoverable")
    require(count_tokens(result) <= ctx["limit"] <= MAX_TOKENS, "memory cap exceeded")
    return result, records
