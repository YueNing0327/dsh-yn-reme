"""Local identity and fact support independent of retrieval lane."""
from collections import Counter
import re

from d12p_full_date.links.preliminary.terms import identifiers
from d12p_full_date.packing_v2.utility import _values, _words


_CJK = re.compile(r"[\u3400-\u9fff]+")
_PENDING = re.compile(
    r"\b(?:wonder|awaiting|undecided|still deciding|need to (?:check|ask|find)|looking into)\b"
    r"|还(?:(?:要|得|需)问|没听|在等)|我在等|等答复|听说了吗|忘记记")


def _mass(words):
    latin = sum(not _CJK.fullmatch(word) for word in words)
    characters = {c for word in words if _CJK.fullmatch(word) for c in word}
    return min(1.0, (latin + len(characters) / 2) / 2)


class Anchors:
    def __init__(self, ctx, matrix, covered, hints):
        self.query = _words(ctx["question"])
        self.words = {}
        self.values = {}
        self.keys = {}
        self.pending = set()
        frequency = Counter()
        for number in matrix.ids:
            body = ctx["turns"][number]["user"]
            if _PENDING.search(body.casefold()):
                self.pending.add(number)
            self.words[number] = _words(body)
            self.values[number] = _values(body)
            self.keys[number] = identifiers(body)
            frequency.update(self.words[number])
        self.specific = {term for term,count in frequency.items()
                         if 2 <= count <= max(3, len(self.words) // 3)
                         and len(term) >= 2 and term not in self.query}
        self.nearby = {n for n in covered if n in hints or
                       matrix.direct[matrix.position[n]] >= max(0.25, matrix.best_original - 0.10)}
        self.anchor_keys = set().union(*(self.keys[n] for n in self.nearby))
        self.original_terms = set().union(*(self.words[n] for n in covered))
        self.old_values = _values(ctx["question"]).union(*(self.values[n] for n in covered))
        self.question_keys = identifiers(ctx["question"])
        self.nearby_values = sum(bool(self.values[n]) for n in self.nearby)

    def shared(self, number, other):
        same_id = self.keys[number].intersection(self.keys[other])
        if same_id:
            return 1.0
        return _mass(self.specific.intersection(self.words[number], self.words[other]))

    def signature(self, number):
        inherited = bool(self.keys[number] & self.anchor_keys)
        mismatch = bool(not self.question_keys and len(self.anchor_keys) == 1
                        and self.keys[number] and not inherited)
        shared = max((self.shared(number, n) for n in self.nearby), default=0.0)
        return shared, inherited, mismatch
