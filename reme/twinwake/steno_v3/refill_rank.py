"""Read-only S2 shortlist from the second AdaGReS inputs.

Keep the native head and the number of R4 slots. Smooth the score tail and
give a one-hop lift to connected candidates, without changing L2 or looking
up any new evidence. Delivery, time and budget checks belong to the packer.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from .contracts import EvidenceItem
from .l1_channels import bilingual_tokens, cosine_sim
from .l2_adjudicator import _has_embedding, _is_correction_pair

_MAX_LIFT = 0.12
_SHOULDER = 0.45
_VALUE = re.compile(
    r"\d+(?:[./:：-]\d+)*(?:%|年|月|日|号|点|分|元|[a-zA-Z]+)?"
    r"|[“「《\"]([^”」》\"\n]{2,40})[”」》\"]"
    r"|\b(?:[A-Z][a-z]+(?: [A-Z][a-z]+)+|[A-Z]{2,}|[A-Za-z]+\d+)\b"
    r"|[\u4e00-\u9fff]{1,2}(?:老师|先生|女士|同学|医生|经理|主任|师傅|教授)"
    r"|[\u4e00-\u9fff]{2,3}(?:市|区|县|路|街|站|机场|广场|公园|中心|酒店|医院|学校)"
    r"|(?:周|星期|礼拜)[一二三四五六日天]|[今明昨后前]天"
)
_STATE = re.compile(
    r"不再|不要|不是|没有|拒绝|同意|决定|定了|确定|确认|取消|作废|暂停|停止|"
    r"已[经完成]|改[为成期到]|换[为成到]|推迟|提前|延后|保留|放弃|撤回|"
    r"最终|目前|现在|后来|原来|改口|反而|但[是因]|仍然|不行|没[有了]|"
    r"\b(?:not|never|no longer|instead|rather than|confirmed|rejected|approved|"
    r"decided|changed|switched|rescheduled|cancelled|canceled|postponed|stopped|"
    r"finally|now|previously|however|already|updated|declined|accepted|completed)\b",
    re.I,
)


@dataclass(frozen=True)
class RankedCandidates:
    """Original L2 objects; graph counts include nodes outside this shortlist."""

    items: tuple[EvidenceItem, ...]
    scores: Mapping[str, float]
    positive_ids: frozenset[str]
    pool_size: int


@dataclass(frozen=True)
class _Node:
    terms: set[str]
    user_terms: set[str]
    specificity: float
    vector: np.ndarray | None


def _terms(text: str) -> set[str]:
    return {term for term in bilingual_tokens(text) if len(term) >= 2 and not term.isdecimal()}


def _node(item: EvidenceItem, vectors: Mapping[str, Sequence[float]] | None) -> _Node:
    text = item.user_text or item.text
    user_terms = _terms(text)
    terms = user_terms | _terms(item.assistant_text) | set(item.entity_keys)
    if item.entity_keys or _VALUE.search(text) or _STATE.search(text):
        specificity = 1.0
    elif _VALUE.search(item.assistant_text) or _STATE.search(item.assistant_text):
        specificity = 0.82
    else:
        specificity = 0.6

    vector: Sequence[float] | None = item.embedding
    if not _has_embedding(vector) and vectors is not None:
        vector = vectors.get(item.item_id)
    unit = None
    if _has_embedding(vector):
        array = np.asarray(vector, dtype=np.float32)
        norm = float(np.linalg.norm(array))
        if array.ndim == 1 and math.isfinite(norm) and norm > 0:
            unit = array / norm
    return _Node(terms, user_terms, specificity, unit)


def _smooth(scores: list[float], pivot: float, span: float) -> list[float]:
    """Replace the native zero floor with a soft shoulder and bounded CDF over distinct levels."""
    levels = sorted(set(scores))
    cdf = {score: i / max(1, len(levels) - 1) for i, score in enumerate(levels)}
    result = []
    for score in scores:
        scaled = (score - pivot) / span
        soft = scaled if scaled >= 0.02 else 0.02 * math.exp(scaled / 0.02 - 1)
        result.append(soft + 0.07 * cdf[score] * max(0.0, 1 - soft / _SHOULDER) ** 2)
    return result


def _bridge(
    items: list[EvidenceItem],
    nodes: dict[int, _Node],
    original: list[float],
    smoothed: list[float],
    query: str,
) -> dict[int, float]:
    """Use a fixed seed set: no propagation from nodes newly lifted by the graph."""
    count = len(nodes)
    frequency = Counter(term for node in nodes.values() for term in node.terms)
    idf = {
        term: math.log((count + 1) / (freq + 0.5))
        for term, freq in frequency.items()
        if freq <= max(2, 0.18 * count)
    }
    query_terms = _terms(query) & idf.keys()
    direct = {}
    for i, node in nodes.items():
        hit = math.fsum(idf[t] * (1 if t in node.user_terms else 0.55) for t in node.terms & query_terms)
        direct[i] = min(1.0, hit / 5.0)
    seeds = {i: 0.75 + 0.25 * direct[i] for i in list(nodes)[:6] if original[i] >= 0.5}
    for i in sorted(nodes, key=lambda j: -direct[j])[:6]:
        if direct[i] >= 0.45:
            seeds[i] = max(seeds.get(i, 0.0), 0.6 * direct[i])

    bonus = {}
    for i, node in nodes.items():
        if smoothed[i] >= _SHOULDER:
            continue
        best = 0.0
        for j, mass in seeds.items():
            item, other = items[i], items[j]
            if item.span.root_id == other.span.root_id or (item.user_text and item.user_text == other.user_text):
                continue
            seed = nodes[j]
            shared = math.fsum(
                idf[t] * (1 if t in node.user_terms or t in seed.user_terms else 0.5) * (0.3 if t in query_terms else 1)
                for t in node.terms & seed.terms
                if t in idf
            )
            lexical = min(1.0, shared / 7.0)
            semantic = 0.0
            if node.vector is not None and seed.vector is not None and node.vector.shape == seed.vector.shape:
                cosine = max(0.0, min(1.0, float(np.dot(node.vector, seed.vector))))
                semantic = max(0.0, min(1.0, (cosine - 0.60) / 0.30))
            if lexical < 0.20 and semantic < 0.45:
                continue
            local = 0.0
            if item.turn is not None and other.turn is not None and item.session_id == other.session_id:
                local = 0.08 / max(1, abs(item.turn - other.turn))
            edge = min(1.0, max(0.85 * lexical, 0.55 * semantic) + 0.25 * min(lexical, semantic) + local)
            best = max(best, mass * edge)
        if best:  # Direct query matches alone are not graph evidence.
            strength = min(1.0, best * node.specificity + 0.30 * direct[i])
            bonus[i] = _MAX_LIFT * strength * (1 - smoothed[i] / _SHOULDER)
    return bonus


def _shadow(
    items: list[EvidenceItem],
    old: list[int],
    head: int,
    pool: list[int],
    values: list[float],
    beta: float,
    correction_exempt: bool,
) -> list[int]:
    """Preserve the original head and every non-R4 slot, including their diversity penalties."""
    selected = old[:head]
    locked = set(selected)
    active = [i for i in pool if i not in locked]
    outside = set(old) - set(pool)
    worst = [0.0] * len(items)

    # Side vectors affect graph edges only. Reproduce native float32 GEMV or
    # lexical Jaccard for diversity using only the embeddings present at L2.
    has_vector = [_has_embedding(item.embedding) for item in items]
    dimensions = {len(item.embedding) for item in items if item.embedding is not None and len(item.embedding)}
    matrix = None
    valid = set()
    if beta and len(dimensions) == 1:
        matrix = np.zeros((len(items), next(iter(dimensions))), dtype=np.float32)
        for i, item in enumerate(items):
            if has_vector[i]:
                vector = np.asarray(item.embedding, dtype=np.float32)
                norm = float(np.linalg.norm(vector))
                if norm > 0:
                    matrix[i] = vector / norm
                    valid.add(i)
    words = [set(bilingual_tokens(item.user_text or item.text)) for item in items] if beta else []

    def include(j: int) -> None:
        if not beta:
            return
        dots = matrix @ matrix[j] if matrix is not None and j in valid else None
        for i in active:
            if correction_exempt and _is_correction_pair(items[i], items[j]):
                continue
            if has_vector[i] and has_vector[j]:
                similarity = (
                    cosine_sim(items[i].embedding, items[j].embedding)
                    if dots is None
                    else max(0.0, min(1.0, float(dots[i])))
                )
            else:
                similarity = len(words[i] & words[j]) / max(1, len(words[i] | words[j]))
            worst[i] = max(worst[i], similarity)

    for i in selected:
        include(i)
    for incumbent in old[head:]:
        if incumbent in outside:
            winner = incumbent
        else:
            # max() breaks ties in original decreasing-score order.
            winner = max(active, key=lambda i: values[i] - beta * worst[i])
            active.remove(winner)
        selected.append(winner)
        if len(selected) < len(old):
            include(winner)
    return selected


def _breaks_correction(items: list[EvidenceItem], old: list[int], new: list[int]) -> bool:
    """Veto displacement of an update or a newly inverted correction pair."""
    updates = [i for i, item in enumerate(items) if item.supersedes_ids]
    if not updates:
        return False
    by_id = {item.item_id: i for i, item in enumerate(items)}
    by_root = {item.span.root_id: i for i, item in enumerate(items)}
    before = {i: rank for rank, i in enumerate(old)}
    after = {i: rank for rank, i in enumerate(new)}
    for i in updates:
        if i in before and i not in after:
            return True
        for ref in items[i].supersedes_ids:
            j = by_root.get(ref, by_id.get(ref))
            if j is None:
                continue
            if after.get(j, len(new)) < after.get(i, len(new)) and before.get(j, len(old)) >= before.get(i, len(old)):
                return True
    return False


def rank_candidates(
    candidates: Sequence[EvidenceItem],
    scores: Mapping[str, float],
    primary: Sequence[EvidenceItem],
    *,
    alpha: float,
    correction_exempt: bool,
    query: str,
    eligible: Collection[str],
    vectors: Mapping[str, Sequence[float]] | None,
    head: int,
) -> RankedCandidates:
    """Rank strictly within the intersection of pre-A1 R4 and post-A1 scored IDs.

    The packer must still exclude all roots already delivered. Its density
    numerator is graph utility, not the order-dependent diversity penalty.
    """
    allowed = set(eligible)
    head = min(len(primary), max(0, head))
    natural = tuple(item for item in primary if item.item_id in allowed)
    if not natural:
        return RankedCandidates((), {}, frozenset(), 0)
    sources = {id(item) for item in candidates if item.item_id in allowed}
    if len({item.item_id for item in natural}) != len(natural) or any(id(item) not in sources for item in natural):
        raise ValueError("ambiguous or unmatched native R4 selection")
    if not any(item.item_id in allowed for item in primary[head:]):
        # Without an eligible tail we keep native scores and have no graph.
        raw_scores = {item.item_id: float(scores[item.item_id]) for item in natural}
        return RankedCandidates(natural, raw_scores, frozenset(), 0)

    items = sorted(candidates, key=lambda item: (-scores[item.item_id], item.turn or 0, item.item_id))
    index = {item.item_id: i for i, item in enumerate(items)}
    old = [index[item.item_id] for item in primary]
    if len(index) != len(items) or len(set(old)) != len(old):
        raise ValueError("ambiguous native item IDs")
    pool = [i for i, item in enumerate(items) if item.item_id in allowed]
    raw = [scores[item.item_id] for item in items]
    anchor = min(30, len(items))
    pivot = raw[anchor - 1]
    span = max(1e-9, raw[0] - pivot)
    original = [max(0.0, min(1.0, (score - pivot) / span)) for score in raw]
    mean = sum(original[:anchor]) / anchor
    std = math.sqrt(sum((x - mean) ** 2 for x in original[:anchor]) / anchor)
    beta = min(alpha, max(0.0, alpha * (0.5 + std))) if alpha > 0 else 0.0

    smoothed = original.copy()
    for i, score in zip(pool, _smooth([raw[i] for i in pool], pivot, span)):
        smoothed[i] = score
    nodes = {i: _node(items[i], vectors) for i in pool}
    bonus = _bridge(items, nodes, original, smoothed, query)
    values = [smoothed[i] + bonus.get(i, 0.0) + 1e-4 * score for i, score in enumerate(raw)]
    proposal = _shadow(items, old, head, pool, values, beta, correction_exempt)
    result = natural
    if proposal != old and not _breaks_correction(items, old, proposal):
        result = tuple(items[i] for i in proposal if items[i].item_id in allowed)
    return RankedCandidates(
        result,
        {items[i].item_id: float(values[i]) for i in pool},
        frozenset(items[i].item_id for i in bonus if bonus[i] > 0),
        len(pool),
    )
