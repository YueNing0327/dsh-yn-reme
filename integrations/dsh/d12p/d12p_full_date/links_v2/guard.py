"""Local, conservative triage of candidate user turns for retrieval and packing.

Uses only the caller's authorized snapshot, question and original sources. No
generated prose is sent to the reader and no record is updated. An ordinary
change to quantity, time or status is not by itself an identity conflict.
"""
from __future__ import annotations

from calendar import month_abbr, month_name
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

from d12p_full_date.evidence.features import CHANGE, DIGIT, TIME, TEMPORAL
from d12p_full_date.links.preliminary.graph import aware, components
from d12p_full_date.links.preliminary.terms import identifiers, names, terms, _normalize

# Named handles and mixed letter/digit keys remain indivisible. A bare number,
# quantity or date has no identity semantics. Avoid interpreting dates as codes.
_CALENDAR = re.compile(r"^(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
                       r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
                       r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|am|pm|year|day|week|hour|month)[-_]?\d+$")
_QUOTE = re.compile(r'["“「《『]([^"”」》』\n]{2,45})["”」》』]')
_HAN = re.compile(r"[\u3400-\u9fff]+")
_PARTICLE = re.compile(r"(?<=[\u3400-\u9fff])[的了着](?=[\u3400-\u9fff])")
_PIECE = re.compile(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff\d]+")
_LATIN_WORD = re.compile(r"[A-Za-z]+(?:[.-][A-Za-z]+)*")
_MONTHS = frozenset(x.casefold() for x in (*month_name, *month_abbr) if x)
_SOURCE_LANES = ("pool", "vector", "keyword", "summary")


def eligible(number, turn, domain, now):
    """Check only caller-supplied ACL, time, identity, role and actual user text."""
    if not isinstance(turn, dict) or not domain:
        return False
    if type(turn.get("id")) is not int or turn["id"] != number:
        return False
    if turn.get("domain", domain) != domain or turn.get("scope", domain) != domain:
        return False
    if turn.get("role", "user") != "user" or turn.get("allowed", True) is not True:
        return False
    if any(turn.get(name) for name in ("revoked", "deleted", "denied", "withdrawn", "private", "ban")):
        return False
    try:
        said = aware(turn["time"])
        known = aware(turn.get("known_at", turn["time"]))
    except (TypeError, ValueError, OverflowError, KeyError):
        return False
    return (said <= known <= now and isinstance(turn.get("user"), str)
            and bool(turn["user"].strip()))


def _stable(text):
    return {t for t in terms(text) if not (TIME.fullmatch(t) or CHANGE.fullmatch(t)
                                        or TEMPORAL.fullmatch(t))}


def _keys(text):
    return frozenset(i for i in identifiers(text) if not _CALENDAR.fullmatch(i))


def _quotes(text):
    return frozenset(_normalize(match.group(1)).strip() for match in _QUOTE.finditer(text))


@dataclass(frozen=True)
class Match:
    overlap: frozenset
    identities: frozenset
    quoted: frozenset
    named: frozenset
    contextual: frozenset


def _mass(words):
    """Do not count a long overlapping sequence of CJK bigrams as many independent topics."""
    han = [word for word in words if _HAN.fullmatch(word)]
    return len(words) - len(han) + len(set("".join(han))) / 2


def _parts(text):
    # Only local substitutions in matching sentences are used as evidence.
    # This is a soft abstention signal. An unaligned paraphrase stays neutral.
    return tuple(_PIECE.findall(_normalize(text[:600])))[:100]


def _mutable(term):
    return bool(term in _MONTHS or TIME.search(term) or DIGIT.search(term) or CHANGE.search(term)
                or TEMPORAL.search(term) or _CALENDAR.fullmatch(term))


def _proper_slots(text):
    """Index proper qualifiers by the next content word, not the other way round."""
    pieces = _LATIN_WORD.findall(text[:1800])
    slots = {}
    for i, word in enumerate(pieces[:-1]):
        if len(word) < 2 or not word[0].isupper():
            continue
        modifier = word.casefold()
        if not terms(modifier) or _mutable(modifier):
            continue
        # One additional token handles possessive inflection and punctuation.
        following = next((p.casefold() for p in pieces[i+1:i+3] if terms(p)), None)
        if not following or _mutable(following):
            continue
        slots.setdefault(following, set()).add(modifier)
    return slots


def _phrase_slots(query, witnesses):
    """Find literal topic prefixes supported by the question and at least
    one eligible statement. No title dictionary or guessed person list."""
    phrases = {}
    witnesses = _PARTICLE.sub("", witnesses)
    for sequence in _HAN.findall(_PARTICLE.sub("", query[:400])):
        for start in range(len(sequence) - 3):
            form = sequence[start:start+4]
            if form not in witnesses:
                continue
            owner, topic = form[:2], form[2:]
            if (_mutable(owner) or not terms(owner) or _mutable(topic) or not terms(topic)):
                continue
            phrases.setdefault(topic, set()).add(owner)
    return phrases


def _slot_disagrees(reference, alternate, question):
    """Small competing subject/object within a repeated utterance pattern.

    The original qualifier must occur in both the question and the complete
    witness. Changed attributes do not assert an identity conflict.
    """
    if not reference or not alternate or reference == alternate:
        return False
    operations = SequenceMatcher(None, reference, alternate, autojunk=False).get_opcodes()
    for index, (kind, start, end, left, right) in enumerate(operations):
        if kind != "replace" or max(end-start, right-left) > 4:
            continue
        old = reference[start:end]
        new = alternate[left:right]
        chinese = bool(_HAN.fullmatch(old[0]))
        previous = (operations[index-1][2] - operations[index-1][1]
                    if index and operations[index-1][0] == "equal" else 0)
        following = (operations[index+1][2] - operations[index+1][1]
                     if index + 1 < len(operations) and operations[index+1][0] == "equal" else 0)
        if previous + following < (4 if chinese else 2):
            continue
        if (not previous or not following) and (start != 0 or left != 0):
            continue
        separator = "" if chinese else " "
        old_text, new_text = separator.join(old), separator.join(new)
        if _mutable(old_text) or _mutable(new_text):
            continue
        if not chinese and (not _stable(old_text) or not _stable(new_text)):
            continue
        if old_text in question and new_text not in question:
            return True
    return False


class Guard:
    """An ephemeral per-request matcher; never cache across owners or cutoffs."""
    def __init__(self, ctx):
        self.ctx = ctx
        q = ctx["question"]
        self.query_text = _normalize(q)
        self.query_phrases = _PARTICLE.sub("", self.query_text)
        self.topics = _stable(q)
        self.query_keys = _keys(q)
        self.query_quotes = _quotes(q)
        self.domain = ctx["domain"]
        self.now = aware(ctx["now"])
        self.ceiling = ctx.get("base", max(ctx["turns"], default=0))
        self.denied = set(ctx.get("denied", ())) | set(ctx.get("withdrawn", ()))
        self.cache = {}
        self.default = {n for field in _SOURCE_LANES for n in ctx.get(field, ()) if type(n) is int}
        self.default.update(p["turn"] for p in ctx.get("proposed", ()) if type(p.get("turn")) is int)
        self.anchors = {s for s in ctx.get("delivered", ()) if self._allowed(s)}
        self.default.difference_update(self.anchors)
        best_number = max(sorted(self.anchors), key=lambda n: _mass(self._match(n).overlap),
                          default=None)
        self.best = self._match(best_number) if best_number is not None else None
        self.pattern = _parts(ctx["turns"][best_number]["user"]) if best_number else ()
        self.best_weight = _mass(self.best.overlap) if self.best else 0.0
        # A name alone only supports abstention. Hard conflicts require a
        # different qualifier on the very same topic in the user's request.
        self.query_names = {n for n in names(q) if not _mutable(n)}
        self.latin = _proper_slots(q)
        self.han = {}
        if _HAN.search(q):
            # A routed witness is useful even if there was no delivered anchor.
            witnesses = self.anchors | self.default | set(ctx.get("_guard_contrast", ()))
            texts = (self.ctx["turns"][n]["user"][:1200] for n in sorted(witnesses)
                     if self._allowed(n))
            self.han = _phrase_slots(self.query_text, _normalize("\n".join(texts)))
        self.protected = set()
        self.replacement = set()
        if ctx.get("nodes"):
            self._protect_components()

    def _allowed(self, number):
        if type(number) is not int or not 0 < number <= self.ceiling or number in self.denied:
            return False
        turn = self.ctx["turns"].get(number)
        if not turn or turn.get("user_index", 0) is None:
            return False
        return eligible(number, turn, self.domain, self.now)

    def _match(self, number):
        if number not in self.cache:
            text = self.ctx["turns"][number]["user"]
            words = _stable(text)
            self.cache[number] = Match(frozenset(words & self.topics), _keys(text),
                                       _quotes(text), frozenset(names(text)),
                                       frozenset(words - self.topics))
        return self.cache[number]

    def _protect_components(self):
        # The frozen graph validator checks clocks, source IDs, old target,
        # operation, item, and transitive authorization. No guessed edge is
        # granted this privilege, even if a proposal supplied an attractive score.
        # Singleton descriptions grant no timeline protection. Retain both
        # endpoints of every pointer; cycles, bad scopes and duplicates are
        # still checked by the unchanged whole-component validator.
        linked = set()
        for row in self.ctx["nodes"]:
            for parent in row.get("target", ()) or ():
                if isinstance(parent, str):
                    linked.add(row.get("id"))
                    linked.add(parent)
        if not linked:
            return
        visible, _ = components(dict(self.ctx, nodes=[row for row in self.ctx["nodes"]
                                                     if row.get("id") in linked]))
        for component in visible:
            if len(component.nodes) < 2 or not all(map(self._allowed, component.refs)):
                continue
            matches = [self._match(n) for n in sorted(component.refs)]
            aligned = any(self.query_keys & m.identities or self.query_quotes & m.quoted
                          or m.overlap and _mass(m.overlap) >= max(1.5, 0.7 * self.best_weight)
                          for m in matches)
            if not aligned and component.refs & self.anchors:
                aligned = any(m.overlap and _mass(m.overlap) >= self.best_weight
                              for m in matches)
            if not aligned:
                continue
            self.protected.update(component.refs)
            if (any("replace" in n["op"] for n in component.nodes)
                    and any(m.identities & self.query_keys for m in matches)):
                self.replacement.update(component.refs)

    def _vote(self, number):
        if not self._allowed(number):
            return "conflict", "unavailable"
        match = self._match(number)
        if self.query_keys and match.identities:
            if self.query_keys.isdisjoint(match.identities):
                if number not in self.replacement:
                    return "conflict", "identifier_conflict"
            else:
                return "support", "identifier_match"
        if number in self.protected:
            return "support", "explicit_timeline"
        raw = self.ctx["turns"][number]["user"]
        if match.overlap and self.latin:
            observed = _proper_slots(raw)
            for topic in sorted(self.latin.keys() & observed.keys()):
                if self.latin[topic].isdisjoint(observed[topic]):
                    return "conflict", "named_modifier_conflict"
        if match.overlap and _HAN.search(self.query_phrases):
            # A different qualifier for the same noun at a clause boundary
            # is a stronger signal than a long suffix of shared common words.
            body = _PARTICLE.sub("", _normalize(raw[:1800]))
            for piece in _HAN.finditer(body):
                # A script transition inside an amount or mixed-language
                # expression is not a clause boundary.
                if piece.start() and body[piece.start() - 1].isalnum():
                    continue
                phrase = piece.group()
                if len(phrase) < 4:
                    continue
                owner, topic = phrase[:2], phrase[2:4]
                expected = self.han.get(topic, ())
                if (expected and owner not in expected and terms(owner) and not _mutable(owner)
                        and not any(prefix+topic in body for prefix in expected)):
                    return "conflict", "topic_prefix_conflict"
                # The only retrieved row sometimes names a different owner.
                # Without corroboration this is a reason to abstain, never
                # a confirmed cross-identity conflict. Require a long common
                # subject and two distinct, non-temporal qualifiers.
                if not expected and len(phrase) >= 6 and terms(owner) and not _mutable(owner):
                    start = self.query_phrases.find(phrase[2:6])
                    if start >= 2:
                        asked = self.query_phrases[start-2:start]
                        if (_HAN.fullmatch(asked) and terms(asked) and not _mutable(asked)
                                and asked != owner and asked + topic not in body):
                            return "abstain", "unsupported_topic_prefix"
        if self.query_quotes and match.quoted:
            if match.quoted & self.query_quotes:
                return "support", "quoted_topic"
            if match.overlap:
                return "abstain", "different_quoted_topic"
        if self.query_names and match.named and self.query_names.isdisjoint(match.named):
            if match.overlap:
                return "abstain", "different_qualifier"
        if not match.overlap:
            return "neutral", "no_context"
        if self.query_keys and not match.identities:
            return "abstain", "identity_unconfirmed"
        # Contrast with an actual complete witness. The same name or subject
        # without its discriminating qualifier should not displace direct proof.
        if self.best and self.best_weight >= 1.5 and match.overlap != self.best.overlap:
            if _mass(match.overlap & self.best.overlap) <= 0.70 * self.best_weight:
                # A second corroborating cue may tie a paraphrase back to the
                # anchor even if the user did not repeat the exact qualifier.
                overlap = self.best.contextual & match.contextual
                if _mass(overlap) < 1.5:
                    return "abstain", "missing_discriminator"
        if self.best and self.best_weight >= 1.5 and not self.best.overlap <= match.overlap:
            alternate = _parts(self.ctx["turns"][number]["user"])
            if _slot_disagrees(self.pattern, alternate, self.query_text):
                return "abstain", "competing_qualifier"
        if self.query_names and match.overlap <= self.query_names and self.best_weight > 1:
            return "abstain", "name_only"
        if self.best_weight and _mass(match.overlap) >= self.best_weight and _mass(match.overlap) >= 2:
            return "support", "matched_context"
        return "neutral", "no_conflict"

    def assess(self, numbers=None):
        """Retrieve per-turn reasons and, for one atomic unit, its conservative vote.

        Without numbers the dictionaries cover native lanes plus proposals.
        Consumers of batch results use the per-turn fields, not the aggregate.
        """
        selected = self.default if numbers is None else set(numbers)
        if any(type(n) is not int for n in selected):
            raise ValueError("turn numbers must be integers")
        results = {n: self._vote(n) for n in sorted(selected)}
        blockers = {n: why for n, (vote, why) in results.items() if vote == "conflict"}
        doubtful = [n for n, (vote, _) in results.items() if vote == "abstain"]
        supported = [n for n, (vote, _) in results.items() if vote == "support"]
        decision, reason = "neutral", "no_conflict"
        for target in ("conflict", "abstain", "support"):
            selected_reason = next((why for vote, why in results.values() if vote == target), None)
            if selected_reason:
                decision, reason = target, selected_reason
                break
        return dict(decision=decision, reason=reason, blockers=blockers,
                    doubtful=doubtful, supported=supported,
                    reasons={n: why for n, (_, why) in results.items()})


def build(ctx):
    return Guard(ctx)


def assess(ctx, numbers=None):
    return build(ctx).assess(numbers)
