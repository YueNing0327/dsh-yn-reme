"""Bala Cost-Scaled Greedy Submodular Evidence Packer + RAAP-v1 Substring Fidelity.

Key properties:
1. Hard anchor locks:
   - First sentence (index 0) and last sentence (index N-1) are locked when budget permits.
   - All sentences containing explicit time anchors (dates/timestamps/calendar refs) are hard-locked.
   - Caller may also pass custom `hard_anchor_indices`.
2. Cost-scaled greedy submodular selection (Bala-style):
   - Marginal gain = alpha * importance(i) + (1 - alpha) * novelty(i | S)
   - Divided by token_cost(i)^gamma (cost-scaled greedy, submodular diminishing returns
     via covered content-token set).
3. Single-sentence gap bridging:
   - If i and i+2 are selected and i+1 fits within `token_budget`, automatically bridge i+1
     so discourse continuity is preserved without fragmented `[...]` markers.
4. Strict `token_budget` hard ceiling:
   - Output token count is guaranteed <= token_budget (unless even a single hard anchor
     exceeds budget, in which case we still guarantee strict budget compliance by
     dropping non-essential anchors in priority order).
5. RAAP-v1 100% exact substring fidelity:
   - Kept contiguous sentence ranges are sliced directly from `original_text[start:end]`.
   - Skipped gaps are joined with ` [...] `.
   - Zero character mutation inside any kept segment; `verify_substring_fidelity()` asserts
     every non-ellipsis segment is an exact substring of `original_text` in strictly
     increasing offset order.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from .features import has_time_anchor, tokenize_content
from .sentence_split import SentenceSpan, count_tokens_approx, split_sentences

ELLIPSIS = "[...]"


@dataclass(frozen=True)
class PackResult:
    text: str
    pruned: bool
    orig_tokens: int
    new_tokens: int
    kept_indices: tuple[int, ...]
    anchor_indices: tuple[int, ...]
    bridged_indices: tuple[int, ...]
    total_sentences: int
    segments: tuple[str, ...]
    fidelity_ok: bool


def render_kept_spans(
    original_text: str,
    spans: Sequence[SentenceSpan],
    kept_indices: Sequence[int],
) -> tuple[str, tuple[str, ...]]:
    """Slice contiguous kept sentence spans directly from `original_text` (zero mutation)."""
    if not kept_indices or not spans:
        return "", ()
    ordered = sorted(set(kept_indices))
    groups: list[tuple[int, int]] = []
    g_start = ordered[0]
    g_end = ordered[0]
    for idx in ordered[1:]:
        if idx == g_end + 1:
            g_end = idx
        else:
            groups.append((g_start, g_end))
            g_start = idx
            g_end = idx
    groups.append((g_start, g_end))

    segments: list[str] = []
    for s_idx, e_idx in groups:
        char_start = spans[s_idx].start
        char_end = spans[e_idx].end
        segments.append(original_text[char_start:char_end])

    # Leading / trailing ellipsis if start or end was trimmed
    parts: list[str] = []
    if groups[0][0] > 0:
        parts.append(ELLIPSIS)
    for k, seg in enumerate(segments):
        if k > 0:
            parts.append(ELLIPSIS)
        parts.append(seg)
    if groups[-1][1] < len(spans) - 1:
        parts.append(ELLIPSIS)

    return " ".join(parts), tuple(segments)


def verify_substring_fidelity(original_text: str, segments: Sequence[str]) -> bool:
    """Verify RAAP-v1 100% exact substring fidelity in strictly non-decreasing order."""
    cursor = 0
    for seg in segments:
        if not seg:
            return False
        pos = original_text.find(seg, cursor)
        if pos < 0:
            return False
        cursor = pos + len(seg)
    return True


def bala_pack(
    original_text: str,
    scores: Sequence[float],
    token_budget: int,
    *,
    spans: Sequence[SentenceSpan] | None = None,
    hard_anchor_indices: Sequence[int] | None = None,
    lock_boundaries: bool = True,
    lock_time_anchors: bool = True,
    bridge_single_gaps: bool = True,
    novelty_weight: float = 0.25,
    cost_exponent: float = 0.7,
    token_counter: Callable[[str], int] = count_tokens_approx,
) -> PackResult:
    """Pack high-utility non-redundant sentences under a strict token budget."""
    if spans is None:
        spans = split_sentences(original_text)
    n = len(spans)
    orig_tokens = token_counter(original_text)

    if n == 0:
        return PackResult(
            text="",
            pruned=False,
            orig_tokens=0,
            new_tokens=0,
            kept_indices=(),
            anchor_indices=(),
            bridged_indices=(),
            total_sentences=0,
            segments=(),
            fidelity_ok=True,
        )

    if len(scores) != n:
        raise ValueError(f"scores length {len(scores)} != spans length {n}")

    # Fast path: already fits within budget -> zero perturbation
    if orig_tokens <= token_budget:
        all_idx = tuple(range(n))
        return PackResult(
            text=original_text,
            pruned=False,
            orig_tokens=orig_tokens,
            new_tokens=orig_tokens,
            kept_indices=all_idx,
            anchor_indices=all_idx,
            bridged_indices=(),
            total_sentences=n,
            segments=(original_text,),
            fidelity_ok=True,
        )

    # Precompute token sets and costs per sentence
    sent_tok_sets = [set(tokenize_content(sp.text)) for sp in spans]
    sent_costs = [max(1, token_counter(sp.text)) for sp in spans]

    # Step 1: Collect prioritized hard anchors
    # Priority order: caller anchors > time anchors > first sentence > last sentence
    anchor_priority: list[int] = []
    seen_a: set[int] = set()

    def _add_anchor(idx: int) -> None:
        if 0 <= idx < n and idx not in seen_a:
            seen_a.add(idx)
            anchor_priority.append(idx)

    if hard_anchor_indices:
        for idx in hard_anchor_indices:
            _add_anchor(idx)
    if lock_time_anchors:
        # Sort time anchors by score descending so highest-value time anchors win if budget is tight
        time_idxs = [i for i, sp in enumerate(spans) if has_time_anchor(sp.text)]
        time_idxs.sort(key=lambda i: (-float(scores[i]), i))
        for idx in time_idxs:
            _add_anchor(idx)
    if lock_boundaries:
        _add_anchor(0)
        if n > 1:
            _add_anchor(n - 1)

    selected: set[int] = set()
    locked_kept: list[int] = []
    covered_tokens: set[str] = set()

    def _fits(cand_set: set[int]) -> tuple[bool, int]:
        rendered, _ = render_kept_spans(original_text, spans, sorted(cand_set))
        tks = token_counter(rendered)
        return (tks <= token_budget, tks)

    for idx in anchor_priority:
        cand = selected | {idx}
        ok, _ = _fits(cand)
        if ok:
            selected = cand
            locked_kept.append(idx)
            covered_tokens |= sent_tok_sets[idx]

    # Step 2: Cost-scaled greedy submodular packing
    remaining = set(range(n)) - selected
    alpha = 1.0 - novelty_weight
    while remaining:
        best_idx = -1
        best_ratio = -1.0
        for i in remaining:
            # Fast approximate bound before exact render check
            toks_i = sent_tok_sets[i]
            if toks_i:
                novelty = len(toks_i - covered_tokens) / len(toks_i)
            else:
                novelty = 0.0
            gain = alpha * max(0.0, float(scores[i])) + novelty_weight * novelty
            ratio = gain / (sent_costs[i] ** cost_exponent)
            if ratio > best_ratio:
                best_ratio = ratio
                best_idx = i
        if best_idx < 0:
            break
        remaining.remove(best_idx)
        cand = selected | {best_idx}
        ok, _ = _fits(cand)
        if ok:
            selected = cand
            covered_tokens |= sent_tok_sets[best_idx]

    # Step 3: Single-sentence gap bridging (if i and i+2 kept, try adding i+1)
    bridged: list[int] = []
    if bridge_single_gaps and len(selected) >= 2:
        ordered = sorted(selected)
        gap_cands: list[int] = []
        for a, b in zip(ordered, ordered[1:]):
            if b - a == 2:
                gap_cands.append(a + 1)
        # Prioritize gaps with highest score
        gap_cands.sort(key=lambda i: (-float(scores[i]), i))
        for g in gap_cands:
            cand = selected | {g}
            ok, _ = _fits(cand)
            if ok:
                selected = cand
                bridged.append(g)

    # Edge fallback: if nothing fit (extremely tiny budget), keep shortest highest-score sentence if possible
    if not selected:
        cands = sorted(range(n), key=lambda i: (sent_costs[i], -float(scores[i])))
        for i in cands:
            ok, _ = _fits({i})
            if ok:
                selected.add(i)
                break

    final_kept = tuple(sorted(selected))
    rendered, segments = render_kept_spans(original_text, spans, final_kept)
    new_tokens = token_counter(rendered)
    fidelity_ok = verify_substring_fidelity(original_text, segments)

    return PackResult(
        text=rendered,
        pruned=(len(final_kept) < n),
        orig_tokens=orig_tokens,
        new_tokens=new_tokens,
        kept_indices=final_kept,
        anchor_indices=tuple(sorted(locked_kept)),
        bridged_indices=tuple(sorted(bridged)),
        total_sentences=n,
        segments=segments,
        fidelity_ok=fidelity_ok,
    )
