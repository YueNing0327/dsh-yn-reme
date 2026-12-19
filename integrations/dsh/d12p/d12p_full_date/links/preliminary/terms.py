"""Query-conditioned text matching with no training data or question templates."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import NamedTuple


# Only structural words, not phrases naming benchmark scenarios. Words that
# express changed quantities or negation stay in the underlying utterances.
_FUNCTION = frozenset("""
a an the of for and or in on by as is am are was were will would can could should
do does did have has had be been having this those these them then into about with from
his her he she what which when where how who whose why whether may might you your
me my i mine we our it its to at that there any something please tell remember
here there now currently still last first recently latest new old already previously
today tomorrow yesterday my own much many us user before after again anymore also
我的 你的 他们 她们 我们 什么 怎么 哪个 哪些 多少 现在 之前 以前 最新 最近 今天 明天
现在 这件 到底 还是 那个 这个 事情 一下 时候 上次 目前 应该 记得 后来 然后 那次
""".split())
_WORD = re.compile(r"[\u3400-\u9fff]+|[^\W_]+", re.UNICODE)
_CJK = re.compile(r"[\u3400-\u9fff]")
_IDENTIFIERS = re.compile(r"(?<![a-z0-9])(?:[a-z]{1,12}[-_/#]?\d{2,}[a-z0-9-]*|"
                          r"\d{2,}[-_/][a-z]{2,}[\da-z-]*|[@#][\da-z_-]{2,})(?![a-z0-9])")
_NAMES = re.compile(r"\b[A-Z][a-z]{2,}\b")


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def identifiers(text):
    # Keep alphanumeric references whole. Bare amounts or dates can be the
    # very values being changed, so those cannot act as identity constraints.
    return set(_IDENTIFIERS.findall(_normalize(text)))


def names(text):
    return {word.casefold() for word in _NAMES.findall(text)
            if word.casefold() not in _FUNCTION}


def terms(text: str) -> set[str]:
    result = set()
    for match in _WORD.finditer(_normalize(text)):
        word = match.group()
        if _CJK.match(word):
            result.update(word[i:i + 2] for i in range(len(word) - 1))
        elif len(word) > 1 and not word.isdigit():
            # A very small plural normalizer. Never normalize an identifier.
            if word.isascii() and word.isalpha() and len(word) > 4 and word.endswith("s"):
                if not word.endswith(("ss", "us", "is")):
                    word = word[:-1]
            result.add(word)
    result.update(identifiers(text))
    return result - _FUNCTION


class Features(NamedTuple):
    component: object
    title: set[str]
    prose: set[str]
    raw: set[str]
    serials: set[str]
    proper: set[str]
    support: set[str]
    identity: set[str]
    score: float
    rare: bool


def _weight(vocabulary, weights):
    return math.fsum(weights.get(word, 0) for word in sorted(vocabulary))


def _conflicting_ids(groups):
    present = [refs for refs in groups if refs]
    return len(present) > 1 and not set.intersection(*present)


def candidates(ctx, visible, audit):
    """Filter proposals using local IDF, source agreement and actual query evidence.

    A link alone supplies no relevance. Equally, a high lexical rank by itself
    cannot attach a different record to a person or account.
    """
    question = ctx["question"]
    query = terms(question)
    serials = identifiers(question)
    if not query:
        return []
    documents, frequency = [], Counter()
    for component in visible:
        title = terms(component.nodes[0]["item"])
        prose = terms(" ".join(node["text"] for node in component.nodes))
        overlap = query & (title | prose)
        if overlap:
            documents.append((component, title, prose, overlap))
            frequency.update(overlap)
    if not documents:
        return []
    count = len(visible)
    weights = {word: 1.0 + math.log((count + 1) / (frequency[word] + 1))
               for word in sorted(frequency)}
    total = _weight(weights, weights)
    hits = []
    for component, title, prose, overlap in documents:
        raw = [ctx["turns"][ref]["user"] for ref in sorted(component.refs)]
        raw_ids = [identifiers(body) for body in raw]
        ids = set.union(*raw_ids)
        if ((serials and not ids.intersection(serials))
                or _conflicting_ids(raw_ids)):
            audit["identifier_conflict"] += 1
            continue
        words = terms(" ".join(raw))
        # Authoritative source evidence must substantiate at least one of
        # the matched terms. This prevents a summary-only invented keyword
        # from injecting unrelated text.
        supported = overlap & words
        if not supported:
            audit["unsupported"] += 1
            continue
        coverage = _weight(supported, weights) / total
        title_match = _weight(title & supported, weights) / total
        in_summary = _weight(overlap, weights) / total
        rarity = any(frequency[word] <= max(1, count * 0.07) for word in supported)
        rank_bonus = 0.0 if component.rank is None else 1.0 / math.sqrt(component.rank)
        score = (0.53 * coverage + 0.20 * in_summary + 0.17 * title_match +
                 0.10 * rank_bonus)
        hits.append(Features(component, title, prose, words, ids,
                             set.union(*(names(body) for body in raw)), supported,
                             serials & ids, score, rarity))
    return sorted(hits, key=lambda x: (-x.score, x.component.rank or math.inf,
                                       tuple(sorted(x.component.refs))))


def plausible_pair(left, right):
    """A query-local hypothesis, never a statement of update semantics."""
    if left.component.refs & right.component.refs:
        return False
    if _conflicting_ids([left.serials, right.serials]):
        return False
    if left.identity & right.identity:
        return True
    # Do not connect two different named people on a topic match. Dates,
    # brands and place names can also reject a pair here. A miss is safer
    # than manufacturing an irreversible transaction edge.
    if _conflicting_ids([left.proper, right.proper]):
        return False
    common = left.raw & right.raw & (left.title | left.prose) & (right.title | right.prose)
    same_title = common & left.title & right.title
    shared_query = left.support & right.support
    if not shared_query or not same_title:
        return False
    if len(common) < 2:
        return False
    return (len(same_title) >= 2 and len(shared_query) >= 2
            or (len(common) >= 3 and len(shared_query) >= 2)
            or (left.title == right.title and len(same_title) >= 2))
