"""Pure local index features. No callbacks, I/O, generators or embedding requests.

The Bala coefficients and sentence-local PEC features follow
five-unified-1217/retrieval/layers.py. Only the host's authorized prefix is indexed.
The three workers return score arrays, never three separate sets of raw records.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from math import log
import re
import unicodedata

import numpy as np


_SPLIT = re.compile(r'[。！？!?；;\n]+')
_HAN = re.compile(r'[\u3400-\u9fff]+')
_LITERAL = re.compile(
    r'\d{1,4}(?:[-./:：]\d{1,4}){1,2}|[零〇一二三四五六七八九十百千万两半\d]{1,8}'
    r'(?:年|月|[日号]|天|周|星期|小时|分钟|点|岁|次|件|元|块|%|公里)|'
    r'(?:周|星期|礼拜)[一二三四五六日天]|[上本这下](?:周|个月|月|旬)|'
    r'今[天早晚]|昨[天晚]|明[天早晚]|前天|后天|去年|今年|明年|'
    r'[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*|[《“「【][^》”」】\n]{2,32}[》”」】]')
_SERIAL = re.compile(r'(?<![a-z0-9_@./-])[a-z0-9]+(?:[-_./][a-z0-9]+)*(?![a-z0-9_-]|[./][a-z0-9])')
_UNITS = re.compile(r'\d+(?:am|pm|st|nd|rd|th|kg|km|h|min|m|cm|ml|usd|gb)|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}')
_HANDLE = re.compile(r'(?:用户名|账号|昵称|网名|叫做|代号|名字|\b(?:handle|alias|nickname|account|named))\s*(?:是|为|is\b)?[\s:="\x27]*$')
_LABEL = re.compile(r'(?:编号|单号|订单|工单|票号|编码|申请单|回执|发票|预约|合同|批次|序列号|追踪码|'
                    r'\b(?:order|booking|ticket|shipment|invoice|code|serial|tracking|contract|ref|case|receipt)\b)'
                    r'(?:号|号码|编号|\s*(?:id|no\.?|number))?\s*(?:是|为|is\b)?\s*[:#=\-]?\s*$')
_KINDS = tuple(re.compile(s) for s in (
    r'维修单|报修单|维修|报修|\brepair\b', r'预订单|预约单|预订|预约|\b(?:booking|reservation)\b',
    r'快递单|运单|快递|物流|\b(?:parcel|tracking|shipment)\b', r'发票|\binvoice\b',
    r'合同|\bcontract\b', r'退款单|\brefund\b', r'工单号?|\b(?:work order|ticket)\b'))
_STATE = re.compile(r'取消|改到|改成|更正|不再|延期|之前|原来|决定|后来|现在|实际|最终|结果|作废|'
                    r'\b(?:cancelled|canceled|changed|instead|finally|correction|moved|rescheduled|later)\b')


def norm(text):
    return unicodedata.normalize('NFKC', text).casefold()


def literals(text):
    """Keep a literal spelling for the query budget. Normalize only the lookup key."""
    result = {}
    for span in _HAN.findall(text):
        for i in range(len(span) - 2):
            term = span[i:i+3]
            result[norm(term)] = term
    for literal in _LITERAL.findall(text):
        result['=' + norm(literal)] = literal
    return result


def address(text):
    """Examine the complete utterance, including material before any colon."""
    s = norm(text)
    codes = set()
    for match in _SERIAL.finditer(s):
        token = match[0]
        before = s[max(0, match.start()-42):match.start()]
        if not any(c.isdigit() for c in token) or _UNITS.fullmatch(token):
            continue
        if _HANDLE.search(before):
            continue
        if ((token.isdecimal() and len(token) >= 3 and _LABEL.search(before)) or
                (any(c.isalpha() for c in token) and len(token) >= 2)):
            codes.add(token)
    kinds = {i for i, pattern in enumerate(_KINDS) if pattern.search(s)}
    # A repair appointment/work order is one kind, but a separate booking
    # bearing an identical serial cannot authenticate a repair claim.
    if 0 in kinds and not re.search(r'预订|预约单|\b(?:booking|reservation)\b', s):
        kinds.discard(1)
    if len(kinds) > 1:
        kinds.discard(6)  # generic ticket marker, not an independent namespace
    return frozenset(codes), frozenset(kinds)


def _weight(n, freq):
    return max(0., min(7., log((n + 2) / (freq + 1)))) if freq else 0.


class Features:
    """Prefix-local lexical postings, sentence owners and full business identifiers."""
    def __init__(self, texts, terms):
        self.words, self.sentences, self.identities = [], [], []
        self.term_post = defaultdict(list)
        self.cue_post = defaultdict(list)
        self.owner, self.status = [], []
        self.serial_kinds = defaultdict(set)
        self.serial_count = Counter()
        self.multiple = set()
        for i, text in enumerate(texts):
            words = terms(norm(text))
            self.words.append(words)
            for word in words:
                self.term_post[word].append(i)
            self.status.append(bool(_STATE.search(norm(text))))
            codes, kinds = address(text)
            self.identities.append((codes, kinds))
            if len(codes) > 1:
                self.multiple.update(codes)
            for code in codes:
                self.serial_kinds[code].update(kinds)
                self.serial_count[code] += 1
            sentences = []
            for sentence in _SPLIT.split(text):
                if not sentence.strip():
                    continue
                spans = literals(sentence)
                pos = len(self.owner)
                self.owner.append(i)
                sentences.append((spans, terms(norm(sentence))))
                for span in spans:
                    self.cue_post[span].append(pos)
            self.sentences.append(sentences)
        self.size = len(self.words)
        self.status = np.asarray(self.status, dtype=np.float32)
        self.term_weight = {k: min(6., _weight(self.size, len(v))) for k, v in self.term_post.items()}

    def weight(self, key):
        return _weight(self.size, len(self.cue_post.get(key, ())))

    def lexical(self, terms, check):
        score = np.zeros(self.size, dtype=np.float32)
        denominator = 0.
        for term in sorted(terms):
            check()
            mass = self.term_weight.get(term, 0.)
            if mass:
                score[self.term_post[term]] += mass
                denominator += mass
        return score / max(denominator, 1.e-5)

    def sentence_scores(self, keys, check):
        matches = np.zeros(len(self.owner), dtype=np.float32)
        for key in sorted(keys):
            check()
            weight = self.weight(key)
            if weight:
                matches[self.cue_post[key]] += weight * (1.6 if key.startswith('=') else 1.)
        out = np.zeros(self.size, dtype=np.float32)
        np.maximum.at(out, self.owner, matches)
        return out

    def expand(self, seeds, direct, words, check):
        """One clearly linked, delivered sentence. Numeric coincidences do not link it."""
        choices = []
        for i in seeds:
            for fields, tokens in self.sentences[i]:
                check()
                shared = [t for t in direct & fields.keys() if not t.startswith('=') and self.weight(t) >= 3.]
                common = [t for t in words & tokens if self.term_weight.get(t, 0.) >= 4.]
                if shared or len(common) >= 2:
                    weight = sum(self.weight(t) for t in sorted(shared))
                    weight += .6 * sum(self.term_weight[t] for t in sorted(common))
                    choices.append((weight, fields))
        choices.sort(key=lambda item: -item[0])
        if not choices or len(choices) > 1 and choices[0][0] < 1.35 * choices[1][0]:
            return ()
        fields = choices[0][1]
        terms = [t for t in fields.keys() - direct if len(t) <= 24 and
                 2 <= len(self.cue_post[t]) <= max(5, .04 * self.size)]
        terms.sort(key=lambda t: (-(1.25 if t.startswith('=') else 1.) * self.weight(t), t))
        return tuple((t, fields[t]) for t in terms[:4])


def _dot(matrix, vector, check):
    out = np.empty(len(matrix), dtype=np.float32)
    for i in range(0, len(matrix), 512):
        check()
        out[i:i+512] = np.einsum('ij,j->i', matrix[i:i+512], vector, optimize=False)
    return out


def original(index, query, words, check):
    dense = _dot(index.v, query, check)
    lexical = index.features.lexical(words, check)
    context = _dot(index.cv, query, check)
    return dense, context, lexical


def pec(index, query, direct, expansion, seeds, terms, check):
    cues = index.features
    anchored = query
    if seeds:
        mixed = .74 * query + .26 * index.v[list(seeds)]
        mixed /= np.linalg.norm(mixed, axis=1, keepdims=True)
        anchored = mixed.mean(axis=0)
        anchored /= np.linalg.norm(anchored)
    keys = frozenset(t for t, _ in expansion)
    words = set().union(*(terms(norm(span)) for _, span in expansion))
    return (_dot(index.v, anchored, check), cues.lexical(words, check),
            cues.sentence_scores(direct, check), cues.sentence_scores(keys, check))


def exact(index, question, delivered, words, check):
    """Full-code equality is a mask in the same index, with no third pointer list."""
    features = index.features
    named, kinds = address(question)
    if len(named) > 1:
        return None
    # Select among already delivered anchors by non-overlapping question coverage.
    # An unresolved tie must not let a different lane carry either number in.
    ranked = {}
    q = norm(question)
    for i in delivered:
        check()
        codes, _ = features.identities[i]
        if len(codes) != 1 or named and codes != named:
            continue
        shared = words & features.words[i]
        occupied = set()
        for span in sorted(shared):
            if span in codes:
                continue
            start = q.find(span)
            while start >= 0:
                occupied.update(range(start, start + len(span)))
                start = q.find(span, start + 1)
        if len(occupied) >= 3:
            one = next(iter(codes))
            ranked[one] = max(len(occupied), ranked.get(one, 0))
    target = next(iter(named), None)
    if not target and ranked:
        order = sorted(ranked, key=lambda k: (-ranked[k], k))
        if len(order) == 1 or ranked[order[1]] < .87 * ranked[order[0]]:
            target = order[0]
    if target:
        categories = (features.serial_kinds.get(target, set()) | kinds) - {6}
        if (len(target) > 56 or target in features.multiple or
                features.serial_count.get(target, 0) > 24 or len(categories) > 1):
            return None
    ok = np.zeros(features.size, dtype=bool)
    for i, (codes, _) in enumerate(features.identities):
        if i % 256 == 0:
            check()
        ok[i] = not codes if not target else codes == {target}
    return ok, bool(target)


def _calibrate(score, ok):
    sample = score[ok]
    n = len(sample)
    mid, hi = n // 2, min(n - 1, int(n * .985))
    levels = np.partition(sample, (mid, hi))
    floor, tail, peak = float(levels[mid]), float(levels[hi]), float(levels.max())
    span = .54 * (tail - floor) + .46 * (peak - floor)
    if span <= 1.e-7:
        return np.zeros_like(score)
    return np.clip((score - floor) / span, 0., 1.65)


def bala(index, base, follow, words, ok):
    """Calibrate inside the common eligible prefix, before emitting any pointers."""
    dense, context, lexical = base
    loc = np.maximum(lexical[index.pair], lexical[index.follow])
    den = np.maximum(dense[index.pair], dense[index.follow])
    prior = .46*dense + .24*context + .13*lexical + .06*loc + .025*den
    sem = _calibrate(.72*dense + .22*context + .06*den, ok)
    sparse = _calibrate(.84*lexical + .16*loc, ok)
    support = sum(t in index.features.term_post for t in words) / max(1, len(words))
    mix = .24 + .16*support
    joint = (1-mix)*sem + mix*sparse + .12*np.minimum(sem, sparse)
    if follow is None:
        return .56*_calibrate(prior, ok) + .44*joint, (dense, joint)
    anchored, link, direct, indirect = follow
    direct, indirect = _calibrate(direct, ok), _calibrate(indirect, ok)
    prior += .14*anchored + .07*link
    semantic = .50*anchored + .38*context + .12*den
    related = _calibrate(.52*link + .23*lexical + .20*loc + .10*dense + .035*index.features.status, ok)
    fusion = .38*_calibrate(semantic, ok) + .34*related + .28*joint
    score = .56*_calibrate(prior, ok) + .44*joint + .13*fusion
    score += .19*direct + .12*np.minimum(indirect, sem + sparse)
    return score, (dense, joint + .33*direct, semantic, fusion + .30*indirect + .16*direct)
