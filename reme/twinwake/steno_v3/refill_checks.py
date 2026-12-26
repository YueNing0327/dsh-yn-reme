"""Inverse checks for balanced refill. Never search prompt text for section or speaker boundaries."""
from __future__ import annotations

from dataclasses import replace
from typing import Mapping

from ..rb_v10_distill_bala.bala_packer import verify_substring_fidelity
from .contracts import ChannelKind, EvidenceItem, RenderReceipt
from .l4_renderer import _format_item_block

DIALOGUE_CHANNELS = (ChannelKind.DIALOGUE, ChannelKind.NEIGHBOR, ChannelKind.RECENT)


def delivered_items(base: RenderReceipt) -> tuple[EvidenceItem, ...] | None:
    """Bind each native occurrence to one immutable source and one exact L4 block."""
    plan = base.plan
    items = (
        *plan.p1_primary, *plan.p1_anchored, *plan.p2_verbatim, *plan.p2_events,
        *plan.p2_broad, *plan.p3_neighbors, *plan.p3_recent,
    )
    by_id = {item.item_id: item for item in items}
    if len(by_id) != len(items):
        return None
    result = []
    cursor = 0
    for span in base.trace.delivered_spans:
        item = by_id.pop(span.item_id, None)
        if (
            item is None
            or not cursor <= span.char_start < span.char_end <= len(base.text)
            or span.root_id != item.span.root_id
            or span.source_version != item.span.source_version
            or span.channel != item.channel.value
        ):
            return None
        block = (
            item.text if item.channel in (ChannelKind.EVENT, ChannelKind.BROAD)
            else _format_item_block(item, plan.text_overrides)
        )
        if base.text[span.char_start:span.char_end] != block:
            return None
        result.append(item)
        cursor = span.char_end
    return None if by_id else tuple(result)


def compact_projection(base: RenderReceipt, items: tuple[EvidenceItem, ...]) -> dict[str, str]:
    """Independent witness for the one separator L4 may shorten in each full pair."""
    changes = {}
    for item, span in zip(items, base.trace.delivered_spans, strict=True):
        if (
            item.channel not in DIALOGUE_CHANNELS or item.item_id in base.plan.text_overrides
            or not item.timestamp or not item.user_text or not item.assistant_text
        ):
            continue
        block = base.text[span.char_start:span.char_end]
        separator = f"\n[assistant @ {item.timestamp}] "
        end = len(block) - len(item.assistant_text)
        start = end - len(separator)
        if (
            block.startswith(f"[user @ {item.timestamp}")
            and block[:start].endswith("] " + item.user_text)
            and block[start:end] == separator
            and block[end:] == item.assistant_text
        ):
            changes[item.item_id] = block[:start] + "\n[assistant] " + block[end:]
    return changes


def only_replacements(before: RenderReceipt, after: RenderReceipt, changes: Mapping[str, str]) -> bool:
    """Project changed blocks by offset; preserve every gap, old source, flag and unchanged byte."""
    if len(before.trace.delivered_spans) != len(after.trace.delivered_spans):
        return False
    cursor = shift = replaced = 0
    parts = []
    for old, new in zip(before.trace.delivered_spans, after.trace.delivered_spans):
        if old.item_id in changes:
            block = changes[old.item_id]
            parts.extend((before.text[cursor:old.char_start], block))
            cursor = old.char_end
            replaced += 1
            delta = len(block) - (old.char_end - old.char_start)
        else:
            delta = 0
        if shift or delta:
            old = replace(old, char_start=old.char_start + shift, char_end=old.char_end + shift + delta)
        if new != old:
            return False
        shift += delta
    parts.append(before.text[cursor:])
    return replaced == len(changes) and "".join(parts) == after.text


def only_insertion(before: RenderReceipt, after: RenderReceipt, item: EvidenceItem) -> bool:
    """Remove one new dialogue at its real chronological position and recover the entire prior receipt."""
    old = before.trace.delivered_spans
    new = after.trace.delivered_spans
    if len(new) != len(old) + 1 or after.text.count("【作答契约】") != 1:
        return False
    index = next((i for i, span in enumerate(new) if span.item_id == item.item_id), None)
    if index is None or new[:index] != old[:index]:
        return False
    span = new[index]
    block = after.text[span.char_start:span.char_end]
    if (
        span.channel != ChannelKind.DIALOGUE.value or span.root_id != item.span.root_id
        or span.source_version != item.span.source_version or not span.user_verbatim_intact
        or block != _format_item_block(item, {})
        or not verify_substring_fidelity(block, tuple(x for x in (item.user_text, item.assistant_text) if x))
    ):
        return False

    # A first entry owns the following separator (or a new section title);
    # subsequent entries own the separator immediately preceding them.
    memory = {it.item_id for it in (*before.plan.p1_primary, *before.plan.p3_neighbors)}
    follows_memory = any(prior.item_id in memory for prior in old[:index])
    prefix = "【相关记忆】\n" if not memory else ("\n\n" if follows_memory else "")
    suffix = "" if follows_memory else "\n\n"
    left, right = span.char_start - len(prefix), span.char_end + len(suffix)
    if left < (old[index - 1].char_end if index else 0) or right > len(after.text):
        return False
    if after.text[left:right] != prefix + block + suffix or after.text[:left] + after.text[right:] != before.text:
        return False
    shift = right - left
    return all(
        actual == replace(prior, char_start=prior.char_start + shift, char_end=prior.char_end + shift)
        for prior, actual in zip(old[index:], new[index + 1:])
    )
