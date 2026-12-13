"""Disposable, in-memory sentence index for one caller-provided projection.

Only direct lexical and normalized feature matches contribute to ranking.
"""

import math
import re
import unicodedata
from collections import defaultdict
from fractions import Fraction


# Spans form a partition, not a stripped copy. Keep CRLF and closing quotes.
_END = re.compile(r'''\r\n|[\r\n\u2028\u2029]|(?:[。！？!?；;]+|\.(?![\w.])|…{2,})[”’」』】)）"']*''')
_TOKEN = re.compile(r'[a-zA-Z]+|[0-9]+|[^\W\d_a-zA-Z]+|[^\s]', re.UNICODE)
_FILL = set('的了是在有我你他她它们那这和与给就也还但要把被到个里吗呢啊吧么什哪怎为多几谁说是一下又可得')
_GENERIC = set('这个 那个 这次 那次 之前 后来 当时 最后 现在 今天 明天 还是 什么 多少 哪个 怎么 如何 我们 你们 他们 刚才 关于 记得 时候'.split())


def _spans(text):
    start = 0
    for m in _END.finditer(text):
        yield start, m.end()
        start = m.end()
    if start < len(text) or not text:
        yield start, len(text)


def _lex(text):
    # Latin runs, digit runs, other script unigrams + bigrams; preserve symbols.
    prev = ''
    for token in _TOKEN.findall(text):
        if token.isascii() and token.isalnum():
            yield 'w:' + token.lower()
        elif token.isalpha() or token.isdigit():
            for ch in token.casefold():
                yield 'c:' + ch
                if prev:
                    yield 'b:' + prev + ch
                prev = ch
            continue
        elif unicodedata.category(token[0]).startswith('S'):
            yield 's:' + token
        prev = ''


def _weight(term):
    if term.startswith('c:'):
        return .02 if term[2:] in _FILL else .18
    if term.startswith('b:') and term[2:] in _GENERIC:
        return .12
    return 1.25 if term.startswith('w:') else 1.


# Normalization exists only in this disposable channel. Bound numeric parsing.
_CN = '零〇一二两三四五六七八九十百千万'
_DIGITS = dict(zip('零〇一二两三四五六七八九', '001223456789'))
_NUM = rf'(?:[0-9]{{1,18}}(?:\.[0-9]{{1,9}})?|[{_CN}]{{1,10}})'
_UNITS = {
    'g': 'g 克', 'g*1000': 'kg 千克 公斤', 'g/1000': 'mg 毫克',
    'mm': 'mm 毫米', 'mm*10': 'cm 厘米 公分', 'mm*1000': 'm 米',
    'mm*1000000': 'km 公里 千米', 'ml': 'ml 毫升', 'ml*1000': 'l 升',
    's': 's 秒 秒钟', 's*60': 'min 分钟', 's*3600': 'h 小时 钟头',
    '元': '元 块钱 人民币', '元*10000': '万元', '元/10': '角',
    '%': '% 百分比', '天': '天 日夜', '周': '周 星期', '次': '次',
    '人': '人', '件': '件', '台': '台', '个': '个', '度': '度', '°c': '°c 摄氏度',
}
_UNIT = {u: spec for spec, names in _UNITS.items() for u in names.split()}
_U = '|'.join(re.escape(u) + (r'(?![a-z])' if u[-1].isascii() and u[-1].isalpha() else '')
              for u in sorted(_UNIT, key=len, reverse=True))
_QUANTITY = re.compile(rf'(?<![0-9.{_CN}])({_NUM})[ \t]*({_U})')
_NUMBER = re.compile(r'(?<![0-9.])[0-9]{1,18}(?:\.[0-9]{1,9})?(?![0-9])')
_CODE = re.compile(
    r'(?<![a-z0-9])(?:[a-z]{1,24}[ \t_./-]?)?[0-9]{1,20}'
    r'(?:[a-z]{1,10})?(?:[-_/][a-z0-9]{1,16}){0,4}(?![a-z0-9])'
)
_LABEL = re.compile(r'[《「【“『"]([^》」】”』"\r\n]{1,36})[》」】”』"]|[#@]([\w-]{1,32})')
_DATE = re.compile(rf'(?<![0-9])(?:([0-9]{{4}})(?:年|[-/.]))?({_NUM})(?:月|[-/.])({_NUM})[日号]?(?![0-9])')
_CLOCK = re.compile(rf'(?:(凌晨|早上|上午|中午|下午|晚上)[ \t]*)?({_NUM})(?:[:点时])(?:({_NUM})分?|(半))?')
_WEEK = re.compile(r'(?:星期|礼拜|周)([一二三四五六日天1-7])')


def _num(s):
    if s.isascii():
        return Fraction(s)
    if all(c in _DIGITS for c in s):
        return int(''.join(_DIGITS[c] for c in s))
    total = digit = 0
    last = 100000
    for c in s:
        if c in _DIGITS:
            digit = int(_DIGITS[c])
        else:
            scale = {'十': 10, '百': 100, '千': 1000, '万': 10000}[c]
            if scale >= last:
                return -1
            total += (digit or 1) * scale
            digit, last = 0, scale
    return total + digit


def _features(text, start=0):
    # Explicit alignment survives width folds and one-to-many compatibility forms.
    chars, pos = [], []
    for i, c in enumerate(text, start):
        for x in unicodedata.normalize('NFKC', c).casefold():
            chars.append('-' if x in '‐‑–—−' else x)
            pos.append(i)
    norm = ''.join(chars)

    def hit(m, key):
        return key, pos[m.start()], pos[m.end() - 1] + 1

    for m in _LABEL.finditer(norm):
        label = (m[1] or m[2]).strip()
        if label:
            yield hit(m, 'tag:' + label)
    for m in _CODE.finditer(norm):
        if re.search('[a-z]', m[0]) and not _QUANTITY.fullmatch(m[0]):
            yield hit(m, 'code:' + re.sub('[^a-z0-9]', '', m[0]))
    for m in _NUMBER.finditer(norm):
        yield hit(m, 'num:' + str(_num(m[0])))
    for m in _QUANTITY.finditer(norm):
        n = _num(m[1])
        if n < 0:
            continue
        unit, _, scale = _UNIT[m[2]].partition('*')
        unit, _, div = unit.partition('/')
        value = Fraction(n) * int(scale or 1) / int(div or 1)
        yield hit(m, f'qty:{value}:{unit}')
    for m in _DATE.finditer(norm):
        mo, day = _num(m[2]), _num(m[3])
        if mo in range(1, 13) and day in range(1, 32):
            yield hit(m, f'date:{int(mo):02}-{int(day):02}')
            if m[1]:
                yield hit(m, 'year:' + m[1])
    for m in _CLOCK.finditer(norm):
        h, minute = _num(m[2]), _num(m[3]) if m[3] else (30 if m[4] else 0)
        if h in range(24) and minute in range(60):
            if m[1] in ('中午', '下午', '晚上') and 1 <= h < 12:
                h += 12
            yield hit(m, f'time:{int(h):02}:{int(minute):02}')
    for m in _WEEK.finditer(norm):
        yield hit(m, 'week:' + ('7' if m[1] in '日天' else str(_num(m[1]))))


def build(doc):
    """Index one authorized projection. No persistence, I/O or caller object mutation."""
    messages, spans, seen = [], [], set()
    lex, sparse = defaultdict(list), defaultdict(list)
    for mi, turn in enumerate(doc['turns']):
        mid, role, text = turn['id'], turn['role'], turn['text']
        if not isinstance(mid, str) or not re.fullmatch('[a-zA-Z0-9_-]+', mid) or mid in seen:
            raise ValueError('invalid or duplicate message id')
        if not isinstance(text, str) or role not in ('user', 'assistant', 'system', 'tool'):
            raise ValueError('invalid role or text')
        seen.add(mid)
        first = len(spans)
        for lo, hi in _spans(text):
            sid = len(spans)
            spans.append([mi, lo, hi])
            piece = text[lo:hi]
            for term in dict.fromkeys(_lex(piece)):
                lex[term].append(sid)
            for term, start, end in _features(piece, lo):
                sparse[term].append([sid, start, end])
        messages.append(dict(id=mid, role=role, text=text, sentences=[first, len(spans)]))
    return dict(
        format='index11/1', doc=doc['id'], messages=messages, spans=spans,
        lex=dict(lex), sparse=dict(sparse), links=[],
    )


def _direct(index, query, extended):
    messages, spans = index['messages'], index['spans']
    scores = defaultdict(float)
    strong = set()

    def add(hits, weight, signal):
        if not hits:
            return
        df = len({spans[s][0] for s in hits})
        gain = weight * math.log1p((len(messages) + .5) / df)
        for sid in hits:
            scores[sid] += gain
            if signal:
                strong.add(sid)

    for term in dict.fromkeys(_lex(query)):
        weight = _weight(term)
        add(index['lex'].get(term), weight, weight >= 1 or len(query.strip()) == 1)
    if extended:
        for key in dict.fromkeys(k for k, _, _ in _features(query)):
            hits = index.get('sparse', {}).get(key, ())
            add({s for s, _, _ in hits}, .6 if key.startswith('num:') else 3., True)
    result = {}
    for sid in strong:
        mi, lo, hi = spans[sid]
        score = scores[sid] / (1 + .12 * math.log1p((hi - lo) / 32))
        result[mi] = max(score, result.get(mi, 0))
    return result


def search(index, query, *, mode, limit=6, seeds=None):
    """Rank direct matches by best sentence, breaking ties in projection order.

    Supplied seeds must include a known message. They are excluded from the
    results and never contribute a score to another message.
    """
    if mode not in ('base', 'features'):
        raise ValueError('unknown search mode')
    if limit <= 0:
        return []
    messages = index['messages']
    excluded = set(seeds) if seeds is not None else set()
    if seeds is not None and not any(m['id'] in excluded for m in messages):
        return []
    scores = _direct(index, query, mode == 'features')
    candidates = (i for i in scores if messages[i]['id'] not in excluded)
    ranked = sorted(candidates, key=lambda i: (-scores[i], i))
    return [messages[i]['id'] for i in ranked[:limit]]


def explain(index, mid):
    """Positions are code-point offsets into the original message, never normalized text."""
    messages, spans = index['messages'], index['spans']
    msg = next((m for m in messages if m['id'] == mid), None)
    if msg is None:
        return {}

    def anchor(sid):
        mi, lo, hi = spans[sid]
        m = messages[mi]
        return dict(sid=sid, id=m['id'], role=m['role'], ordinal=mi, start=lo, end=hi,
                    text=m['text'][lo:hi])

    sentences = {s: dict(anchor(s), features=[]) for s in range(*msg['sentences'])}
    for term, postings in index.get('sparse', {}).items():
        for sid, lo, hi in postings:
            if sid in sentences:
                sentences[sid]['features'].append(dict(key=term, start=lo, end=hi,
                                                       text=msg['text'][lo:hi]))
    return dict(doc=index['doc'], id=mid, role=msg['role'], sentences=list(sentences.values()), hints=[])
