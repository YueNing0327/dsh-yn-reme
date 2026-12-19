"""Request-local value of a single group and of a complementary pair."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import fsum, log
import re
import unicodedata

from d12p_full_date.evidence.features import CHANGE, NEGATION, QUANTITY, TEMPORAL
from d12p_full_date.links.preliminary.terms import identifiers, terms
from d12p_full_date.repair_v2.intent import intention


_HAN = re.compile(r"[\u3400-\u9fff]+")
_NUMBER = re.compile(r"\d+(?:[.,:/-]\d+)*|[零〇一二三四五六七八九十百千万亿两]{2,}")
_QUOTED = re.compile(r'["“「《『]([^"”」》』\n]{1,48})["”」》』]')
_UNRESOLVED = re.compile(
    r"待定|未知|不清楚|还不知|还没|暂未|没说|未填|请问|能否查|尚未|待确认|"
    r"想知道|不知道|不确定|想问|帮我查|能不能查|"
    r"\b(?:unsure|unknown|undecided|unconfirmed|pending|tbd|unspecified|unclear|"
    r"not (?:yet |been )?(?:confirmed|set|known|decided|specified))\b")
_PARTS = re.compile(r"\b(?:and|both|or|also|each|respectively|between|plus)\b|[和及与、，,;；]|还有|分别|以及")
_BOUNDARY = re.compile(r"[。！？!?;；\n]+|(?<!\d)\.(?=\s|$)")
_CONNECTOR_CHARS = frozenset("的了和呢啊吗呀与把及在是")
_FUNCTIONS = frozenset("哪个 么的 什么 一下 多少 怎么 再说 帮我 哪天 上次".split())


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _words(text):
    return {w for w in terms(text) if w not in _FUNCTIONS
            and not (_HAN.fullmatch(w) and set(w).issubset(_CONNECTOR_CHARS))}


def _characters(text):
    return set("".join(_HAN.findall(text))) - _CONNECTOR_CHARS


def _values(text):
    return set(_NUMBER.findall(text)) | set(_QUOTED.findall(text))


def _mass(words):
    latin = sum(not _HAN.fullmatch(w) for w in words)
    characters = set("".join(w for w in words if _HAN.fullmatch(w)))
    return latin + 0.5 * len(characters)


@dataclass(frozen=True)
class Evidence:
    turns: tuple[int, ...]
    words: frozenset
    hits: frozenset
    anchors: frozenset
    facts: frozenset
    literal: float
    shape: float
    strength: float
    prior: float
    price: int
    independent: bool
    requested: float
    urgency: float
    protection: float
    score: float


class Query:
    """Fit relative rarity to this authorized query only."""

    def __init__(self, ctx, candidates, covered):
        self.text = _normalize(ctx["question"])
        self.question = _words(self.text)
        self.characters = _characters(self.text)
        self.words = {}
        self.texts = {}
        self.values = {}
        self.code = identifiers(self.text)
        self.multi = bool(_PARTS.search(self.text))
        self.invited, self.intent_reason = intention(ctx["question"])
        self.numeric = bool(QUANTITY.search(self.text) or TEMPORAL.search(self.text))
        self.amount = max(1, ctx["remaining"])
        frequency = Counter()
        for n in sorted(candidates | covered):
            text = _normalize(ctx["turns"][n]["user"])
            self.texts[n] = text
            self.words[n] = _words(text)
            self.values[n] = _values(text)
            frequency.update(self.words[n])
        # Unmatched words do not disqualify every candidate equally.
        self.weights = {term: 1 + log((1 + len(self.words)) / (1 + frequency[term]))
                        for term in sorted(self.question) if frequency[term]}
        self.total = fsum(self.weights.values()) or 1.0
        self.spoken = set().union(*(self.words[n] for n in covered))
        self.previous = set().union(*(self.values[n] for n in covered))
        self.previous.update(_values(self.text))
        # A two-sided phrase must appear in at least two different sources.
        self.rare = {word for word, count in frequency.items()
                     if 2 <= count <= max(2, len(self.words) // 5) and len(word) >= 2}
        evidence = ctx.get("evidence", {})
        self.focus = {n for n in evidence.get("focus", ()) if type(n) is int and n in covered}
        hints = {token for raw in evidence.get("missing_terms", ()) if isinstance(raw, str)
                 for token in _words(raw)}
        self.missing = hints.intersection(self.question) - self.spoken
        self.answered = False
        self.witness = set()
        for n in covered:
            hits = self.words[n] & self.question
            if self.fraction(hits) > self.fraction(self.witness):
                self.witness = hits
            if (self.fraction(hits) >= 0.80 and self.values[n] - _values(self.text)
                    and not _UNRESOLVED.search(self.texts[n])
                    and not self.texts[n].rstrip().endswith(("?", "？"))):
                self.answered = True

    def focus_effect(self, numbers):
        group = set().union(*(self.words[n] for n in numbers))
        shared = max((len((self.words[n] & group & self.rare) - self.question)
                      for n in self.focus), default=0)
        fills = self.missing.intersection(group)
        # Focus is useful when two independent details support the same topic,
        # or when a source actually carries the specifically missing query word.
        gain = 0.035 * (shared >= 2) + 0.045 * bool(fills)
        return dict(delta=gain, shared=int(shared), resolved=len(fills))

    def fraction(self, hits):
        return fsum(self.weights.get(w, 0) for w in sorted(hits)) / self.total

    def continuity(self, text):
        # Short Chinese utterances with inserted particles may have no
        # surviving bigrams even though the original phrase is preserved.
        if not self.characters or len(text) > 120:
            return 0.0
        symbols = _characters(text)
        common = symbols & self.characters
        if len(common) < 4:
            return 0.0
        return len(common) / len(symbols)

    def assess(self, numbers, *, cost, direct, priority, offers, matched, focus_effect, partial):
        words = set().union(*(self.words[n] for n in numbers))
        facts = set().union(*(self.values[n] for n in numbers)) - self.previous
        hits = words & self.question
        anchors = (words & self.rare) - self.question
        text = "\n".join(self.texts[n] for n in numbers)
        continuous = self.continuity(text)
        overlap = self.fraction(hits)
        fresh = self.fraction(hits - self.spoken)
        mass = _mass(hits)
        values = bool(facts)
        uncertain = bool(_UNRESOLVED.search(text))
        asks = text.rstrip().endswith(("?", "？"))
        declarative = bool(re.search(r"[。.!！;；\n]", text.rstrip("?？")))
        restates = not (words - self.question) and not values
        if restates or uncertain and not values:
            shape = 0.05
        elif values:
            shape = 1.0 if not uncertain else 0.70
        elif asks and not declarative:
            shape = 0.15
        elif NEGATION.search(text) or CHANGE.search(text) or re.search(r"[:=]", text):
            shape = 0.90
        else:
            shape = 0.75
        shared_code = bool(self.code & identifiers(text))
        # Whole-turn overlap can join a name in one paragraph to a price
        # several unrelated paragraphs later. Score the closest evidence.
        local = 0.0
        grounded_value = False
        for clause in _BOUNDARY.split(text):
            span = _words(clause) & self.question
            local = max(local, self.fraction(span))
            if (_values(clause) - self.previous) and (_mass(span) >= 1.5 or self.continuity(clause) >= 0.7):
                grounded_value = True
        if values and not grounded_value:
            shape = min(shape, 0.45)
        if local < 0.55 * overlap:
            shape *= 0.65
        if asks and not grounded_value:
            shape = min(shape, 0.25)
        # Rank is corroboration, not a prerequisite. A missing attribute that
        # occurs in a single route is permitted to qualify independently.
        witness = matched in {"identifier_match", "explicit_timeline", "quoted_topic"}
        support = 0.78 * priority + 0.22 * direct
        strength = (0.20 * overlap + 0.12 * min(1.0, mass / 2.5)
                    + 0.21 * support + 0.24 * shape + 0.10 * min(1.0, fresh * 2)
                    + 0.10 * (witness or shared_code) + 0.045 * partial
                    + 0.04 * (matched == "matched_context") + 0.07 * (values and self.numeric))
        # A question-shaped passage can share every word and still supply
        # no observation. Preserve explicit state-change evidence separately.
        if shape < 0.3:
            strength *= 0.55
        if not hits:
            strength = 0.0
        requested = max(offers.values(), default=0.0)
        ordinary = strength
        if shape >= 0.7 and grounded_value and continuous >= 0.70:
            ordinary = max(ordinary, 0.32 + 0.52 * continuous + 0.09 * support)
        length = cost / (cost + 300)
        price = 0.105 * length + 0.04 * cost / self.amount
        preliminary = ordinary - 0.69 - price + min(0.06, max(-0.05, focus_effect))
        if self.answered and not fresh and not witness:
            preliminary -= 0.25
        if cost > 240 and not (shared_code or witness):
            preliminary -= 0.12 * (1 - local)
        # A valid explicit proposal carries supporting information unavailable
        # to the lexical arm. Respect event chains and unsolicited due items.
        urgency = max(offers.get("clockwork", 0.0), offers.get("links", 0.0))
        protection = 0.0
        if requested >= 0.67:
            protection = 0.21 + (requested - 0.67) * 0.8 + 0.08 * witness
            if urgency >= 0.70:
                protection += 0.07
            protection -= price * 0.35
        score = max(preliminary, protection) if protection else preliminary
        independent = bool(hits and shape >= 0.65 and (mass >= 1.4 or witness or (grounded_value and fresh)))
        if self.answered and not fresh and not witness:
            independent = False
        return Evidence(tuple(numbers), frozenset(words), frozenset(hits), frozenset(anchors),
                        frozenset(facts), overlap, shape, strength, direct, cost, independent,
                        requested, urgency, protection, score)

    def pair(self, first, second):
        """Attribute gain for jointly useful independent facts, not doubled votes."""
        if not self.multi or not first.independent or not second.independent:
            return 0.0
        a, b = first.hits, second.hits
        left, right = a - b, b - a
        complementary = left and right
        if not complementary:
            return 0.0
        shared = a & b
        common_topic = _mass(shared) >= 1 or _mass(first.anchors & second.anchors) >= 1.5
        if not common_topic and not (self.multi and _mass(a) >= 1.5 and _mass(b) >= 1.5):
            return 0.0
        if first.facts and first.facts == second.facts and not self.multi:
            return 0.0
        balance = min(1.0, 4 * min(self.fraction(left), self.fraction(right)))
        coverage = self.fraction(a | b)
        if coverage < 0.34 or balance < 0.18:
            return 0.0
        return ((0.14 + 0.14 * self.multi + 0.12 * balance + 0.13 * coverage)
                * min(first.shape, second.shape))
