"""Zero-vocabulary cheap feature extractor (~32 dims) for sentence-level assistant pruning.

Strictly NO corpus vocabulary, NO dataset category/order/gold_answer signals.
All features are purely structural, lexical-overlap, discourse-pattern, positional,
within-block normalized, or cross-sentence interaction signals.
Optional dense embedding cosine features (when embeddings are provided) are appended
cleanly so we can benchmark Pure-CPU vs +Qwen3-Embedding-4B side by side.
"""
from __future__ import annotations

from collections import Counter
import math
import re
from typing import Sequence

from .sentence_split import SentenceSpan

_WORD_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
# Fix Bug 1: Avoid \b around digits because CJK characters are \w in Python 3 regex,
# which caused numbers adjacent to Chinese chars (e.g. "为5000元", "3号会议室") to get 0 hits.
_NUMBER_RE = re.compile(r"(?<![0-9A-Za-z])\d+(?:[.,:/-]\d+)*(?![0-9A-Za-z])")
# Fix Bug 1 & 2: CJK-safe time pattern + Chinese relative weekday/date cues
_TIME_ANCHOR_RE = re.compile(
    r"(?:(?<![0-9])\d{4}-\d{1,2}-\d{1,2}(?![0-9])"
    r"|\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b"
    r"|(?<![0-9])\d{1,2}:\d{2}(?:\s*(?:am|pm))?(?![0-9A-Za-z])"
    r"|\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|yesterday|tomorrow|next\s+week|last\s+week|last\s+month|next\s+month)\b"
    r"|\d{4}年\d{1,2}月(?:\d{1,2}[日号])?|\d{1,2}月\d{1,2}[日号]"
    r"|(?:周[一二三四五六日天]|星期[一二三四五六日天]|昨天|昨日|昨晚|今天|今日|明天|明日|前天|后天|本周|上周|下周[一二三四五六日天]?|上个月|下个月|月底|月初|上午|下午|晚上|凌晨))",
    re.IGNORECASE,
)
# Fix Bug 2: Add Chinese currency/units/quantifiers
_CURRENCY_UNIT_RE = re.compile(
    r"(?:\$|€|£|¥|%|％|"
    r"(?<![A-Za-z])(?:USD|EUR|GBP|RMB|CNY|HKD|JPY|km|kg|mg|ml|GB|MB|TB|ms|fps|Hz)(?![A-Za-z])|"
    r"(?:元|块|万元|亿元|万|亿|美元|人民币|港币|日元|欧元|折|倍|小时|分钟|秒|天|周|个月|年|公斤|克|米|公里|平米|平方米|台|套|份|件|次|号))"
)
# Fix Bug 3: Allow capitalized Latin proper nouns adjacent to CJK (e.g. "项目Alpha")
# plus quoted/book-titled proper names in CJK (《...》, 「...」, “...”)
_PROPER_NOUN_RE = re.compile(
    r"(?:(?<!^)(?<![.!?。！？]\s)(?<![A-Za-z])[A-Z][a-z]{2,}(?![A-Za-z])|"
    r"《[^》]{1,24}》|「[^」]{1,20}」|“[^”]{1,20}”)"
)

# Universal cross-sentence anaphora / continuation markers (domain-agnostic)
_ANAPHORA_RE = re.compile(
    r"^(?:it|its|they|them|their|this|that|these|those|he|she|his|her|"
    r"such|the\s+(?:above|former|latter|same|other)|"
    r"also|additionally|furthermore|moreover|besides|similarly|likewise|"
    r"in\s+addition|for\s+example|for\s+instance|specifically|namely|"
    r"它|它们|这|这个|这些|那|那个|那些|上述|前者|后者|此外|另外|同时|例如|比如)\b",
    re.IGNORECASE,
)

# Universal discourse contrast / conclusion / decision markers (domain-agnostic)
_DISCOURSE_TURN_RE = re.compile(
    r"\b(?:however|but|although|though|yet|instead|rather|nevertheless|nonetheless|"
    r"therefore|thus|hence|consequently|overall|finally|ultimately|in\s+summary|"
    r"in\s+conclusion|to\s+summarize|note\s+that|important(?:ly)?|key\s+takeaway|"
    r"recommend(?:ed|ation)?|best\s+option|bottom\s+line)\b|"
    r"(?:但是|然而|不过|因此|所以|总之|综上|总结|建议|注意|关键在于|最终)",
    re.IGNORECASE,
)

# Universal LLM assistant boilerplate / filler / polite framing (domain-agnostic)
_BOILERPLATE_RE = re.compile(
    r"(?:^(?:sure|certainly|absolutely|of\s+course|great\s+question|happy\s+to\s+help|"
    r"here(?:'s|\s+is|\s+are)\s+(?:a|an|the|some)|let(?:'s|\s+us)\s+(?:break|dive|explore|look)|"
    r"i(?:'d|\s+would)\s+be\s+happy\s+to|feel\s+free\s+to|hope\s+this\s+helps|"
    r"let\s+me\s+know\s+if|if\s+you\s+(?:have|need)\s+any\s+(?:more|other|further)|"
    r"don't\s+hesitate\s+to|good\s+luck|best\s+of\s+luck)\b|"
    r"(?:希望这(?:对你有帮助|能帮到你)|如果(?:你)?还有(?:其他|任何)问题|随时告诉我|祝你|不客气))",
    re.IGNORECASE,
)

_LIST_ITEM_RE = re.compile(
    r"^\s*(?:[-*•–—]|\d{1,3}[.)、．]|[A-Za-z][.)]|#{1,4}\s|"
    r"[（(]\d{1,3}[）)]|[一二三四五六七八九十]+[、.．]|\*\*[^*]{1,60}\*\*\s*[:：])"
)
_CODE_OR_QUOTE_RE = re.compile(r"(?:```|`[^`]{2,}`|^\s*>|\"[^\"]{3,80}\"|「[^」]{2,40}」)")

_EN_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
        "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
        "he", "her", "here", "him", "his", "how", "i", "if", "in", "into", "is",
        "it", "its", "just", "me", "more", "my", "of", "on", "or", "our", "out",
        "she", "should", "so", "some", "that", "the", "their", "them", "then",
        "there", "these", "they", "this", "to", "too", "up", "us", "very", "was",
        "we", "were", "what", "when", "where", "which", "who", "will", "with",
        "would", "you", "your",
    }
)
# Fix Bug 4: Chinese high-frequency stopwords
_ZH_STOPWORDS = frozenset(
    {
        "的", "了", "是", "在", "我", "你", "他", "她", "它", "们", "有", "和", "也",
        "就", "都", "而", "及", "与", "着", "或", "这", "那", "之", "不", "很",
        "把", "被", "让", "给", "到", "从", "为", "以", "对", "于", "吗", "呢",
        "吧", "啊", "哦", "嗯", "个", "还", "但", "并", "且", "其", "该", "此",
    }
)
_ALL_STOPWORDS = _EN_STOPWORDS | _ZH_STOPWORDS

CPU_FEATURE_NAMES: list[str] = [
    # 0..5: Query lexical & number overlap
    "q_bm25",
    "q_bm25_norm",
    "q_cover",
    "q_jaccard",
    "q_exact_num_overlap",
    "q_char_bigram_sim",
    # 6..9: Same-turn user overlap
    "u_bm25",
    "u_cover",
    "u_jaccard",
    "qu_combined_score",
    # 10..15: Cross-sentence anaphora & neighborhood interactions
    "is_anaphora",
    "prev_q_score",
    "next_q_score",
    "anaphora_x_prev",
    "anaphora_x_lead",
    "neighbor_max_q",
    # 16..22: Universal discourse, factual, and format signals
    "is_discourse_turn",
    "is_boilerplate",
    "is_list_or_heading",
    "has_code_or_quote",
    "has_time_anchor",
    "has_number_or_unit",
    "proper_noun_density",
    # 23..28: Position & length
    "rel_pos",
    "is_first_sent",
    "is_last_sent",
    "dist_from_ends",
    "log_words",
    "log_block_sents",
    # 29..32: Within-block relative normalization (scale-free)
    "q_bm25_z",
    "q_bm25_rank_pct",
    "q_bm25_gap_to_max",
    "qu_z",
]

EMBED_FEATURE_NAMES: list[str] = [
    "emb_q_cos",
    "emb_q_cos_z",
    "emb_q_cos_gap",
    "emb_anaphora_x_prev_cos",
]


def tokenize_content(text: str) -> list[str]:
    toks = _WORD_RE.findall(text.lower())
    return [t for t in toks if t not in _ALL_STOPWORDS and (len(t) > 1 or "\u4e00" <= t <= "\u9fff" or t.isdigit())]


def _effective_word_count(doc_toks: Sequence[str]) -> float:
    """Scale CJK single-char tokens by 0.5 so Chinese log_words matches English word granularity."""
    cjk = sum(1 for t in doc_toks if len(t) == 1 and "\u4e00" <= t <= "\u9fff")
    other = len(doc_toks) - cjk
    return other + 0.5 * cjk


def _char_bigrams(text: str) -> set[str]:
    s = re.sub(r"\s+", " ", text.lower()).strip()
    if len(s) < 2:
        return set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _compute_bm25_scores(
    query_toks: list[str],
    doc_toks_list: list[list[str]],
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    n = len(doc_toks_list)
    if n == 0 or not query_toks:
        return [0.0] * n
    q_set = set(query_toks)
    df: Counter[str] = Counter()
    doc_lens = [len(d) for d in doc_toks_list]
    avgdl = sum(doc_lens) / max(1, n)
    avgdl = max(avgdl, 1.0)
    for d in doc_toks_list:
        for t in set(d):
            if t in q_set:
                df[t] += 1
    scores: list[float] = []
    for d, dl in zip(doc_toks_list, doc_lens):
        if dl == 0:
            scores.append(0.0)
            continue
        tf = Counter(d)
        s = 0.0
        for qt in q_set:
            f = tf.get(qt, 0)
            if f == 0:
                continue
            idf = math.log(1.0 + (n - df[qt] + 0.5) / (df[qt] + 0.5))
            s += idf * (f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avgdl))
        scores.append(s)
    return scores


def _zscores(vals: Sequence[float]) -> list[float]:
    n = len(vals)
    if n == 0:
        return []
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / n
    std = math.sqrt(var)
    if std < 1e-8:
        return [0.0] * n
    return [(v - mean) / std for v in vals]


def _rank_percentiles(vals: Sequence[float]) -> list[float]:
    n = len(vals)
    if n <= 1:
        return [1.0] * n
    order = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    for pos, idx in enumerate(order):
        ranks[idx] = pos / (n - 1)
    return ranks


def extract_block_features(
    question: str,
    sentences: Sequence[SentenceSpan] | Sequence[str],
    same_turn_user: str = "",
    sent_q_cosines: Sequence[float] | None = None,
) -> list[list[float]]:
    """Extract per-sentence feature vectors for one assistant turn block.

    Returns a list of feature vectors of length len(CPU_FEATURE_NAMES)
    (or +len(EMBED_FEATURE_NAMES) if sent_q_cosines is provided).
    """
    texts = [s.text if isinstance(s, SentenceSpan) else str(s) for s in sentences]
    n = len(texts)
    if n == 0:
        return []

    q_toks = tokenize_content(question)
    q_set = set(q_toks)
    q_nums = set(_NUMBER_RE.findall(question))
    q_bg = _char_bigrams(question)

    u_toks = tokenize_content(same_turn_user) if same_turn_user else []
    u_set = set(u_toks)

    doc_toks = [tokenize_content(t) for t in texts]
    doc_sets = [set(d) for d in doc_toks]

    q_bm25 = _compute_bm25_scores(q_toks, doc_toks)
    u_bm25 = _compute_bm25_scores(u_toks, doc_toks) if u_toks else [0.0] * n

    max_q_bm25 = max(q_bm25) if q_bm25 else 0.0
    max_u_bm25 = max(u_bm25) if u_bm25 else 0.0
    q_bm25_norm = [v / max_q_bm25 if max_q_bm25 > 1e-8 else 0.0 for v in q_bm25]
    u_bm25_norm = [v / max_u_bm25 if max_u_bm25 > 1e-8 else 0.0 for v in u_bm25]

    q_cover = [
        len(q_set & ds) / max(1, len(q_set)) if q_set else 0.0
        for ds in doc_sets
    ]
    q_jaccard = [
        len(q_set & ds) / max(1, len(q_set | ds)) if (q_set or ds) else 0.0
        for ds in doc_sets
    ]
    u_cover = [
        len(u_set & ds) / max(1, len(u_set)) if u_set else 0.0
        for ds in doc_sets
    ]
    u_jaccard = [
        len(u_set & ds) / max(1, len(u_set | ds)) if (u_set or ds) else 0.0
        for ds in doc_sets
    ]

    qu_combined = [
        0.70 * qb + 0.30 * ub
        for qb, ub in zip(q_bm25_norm, u_bm25_norm)
    ]

    q_bm25_z = _zscores(q_bm25)
    q_bm25_rp = _rank_percentiles(q_bm25)
    qu_z = _zscores(qu_combined)

    # Track running lead sentence score (first sentence or latest heading/list intro)
    lead_scores: list[float] = []
    cur_lead = q_bm25_norm[0]
    for i, t in enumerate(texts):
        if i == 0 or _LIST_ITEM_RE.search(t) or t.endswith(":") or t.endswith("："):
            cur_lead = q_bm25_norm[i]
        lead_scores.append(cur_lead)

    # Optional embedding features
    emb_cos: list[float] | None = None
    emb_z: list[float] | None = None
    emb_max = 0.0
    if sent_q_cosines is not None:
        emb_cos = [float(c) for c in sent_q_cosines]
        emb_z = _zscores(emb_cos)
        emb_max = max(emb_cos) if emb_cos else 0.0

    log_n = math.log1p(n)
    feats: list[list[float]] = []

    for i, t in enumerate(texts):
        s_nums = set(_NUMBER_RE.findall(t))
        num_ov = len(q_nums & s_nums) / max(1, len(q_nums)) if q_nums else 0.0

        s_bg = _char_bigrams(t)
        bg_sim = len(q_bg & s_bg) / max(1, len(q_bg)) if q_bg else 0.0

        is_anaph = 1.0 if _ANAPHORA_RE.search(t) else 0.0
        prev_q = q_bm25_norm[i - 1] if i > 0 else 0.0
        next_q = q_bm25_norm[i + 1] if i + 1 < n else 0.0
        anaph_prev = is_anaph * prev_q
        anaph_lead = is_anaph * lead_scores[i]
        neigh_max = max(prev_q, next_q)

        is_turn = 1.0 if _DISCOURSE_TURN_RE.search(t) else 0.0
        is_boiler = 1.0 if _BOILERPLATE_RE.search(t) else 0.0
        is_list = 1.0 if _LIST_ITEM_RE.search(t) else 0.0
        has_code = 1.0 if _CODE_OR_QUOTE_RE.search(t) else 0.0
        has_time = 1.0 if _TIME_ANCHOR_RE.search(t) else 0.0
        has_num_unit = 1.0 if (s_nums or _CURRENCY_UNIT_RE.search(t)) else 0.0

        eff_words = max(1.0, _effective_word_count(doc_toks[i]))
        words_cnt = max(1.0, float(len(t.split())), eff_words)
        pn_cnt = len(_PROPER_NOUN_RE.findall(t))
        pn_density = min(1.0, pn_cnt / words_cnt)

        rel_pos = i / max(1, n - 1)
        is_first = 1.0 if i == 0 else 0.0
        is_last = 1.0 if i == n - 1 else 0.0
        dist_ends = min(i, n - 1 - i) / max(1, n - 1)
        log_words = math.log1p(eff_words)

        row = [
            q_bm25[i],
            q_bm25_norm[i],
            q_cover[i],
            q_jaccard[i],
            num_ov,
            bg_sim,
            u_bm25[i],
            u_cover[i],
            u_jaccard[i],
            qu_combined[i],
            is_anaph,
            prev_q,
            next_q,
            anaph_prev,
            anaph_lead,
            neigh_max,
            is_turn,
            is_boiler,
            is_list,
            has_code,
            has_time,
            has_num_unit,
            pn_density,
            rel_pos,
            is_first,
            is_last,
            dist_ends,
            log_words,
            log_n,
            q_bm25_z[i],
            q_bm25_rp[i],
            max_q_bm25 - q_bm25[i],
            qu_z[i],
        ]
        if emb_cos is not None and emb_z is not None:
            prev_emb = emb_cos[i - 1] if i > 0 else 0.0
            row.extend(
                [
                    emb_cos[i],
                    emb_z[i],
                    emb_max - emb_cos[i],
                    is_anaph * prev_emb,
                ]
            )
        feats.append(row)

    return feats


def has_time_anchor(text: str) -> bool:
    return bool(_TIME_ANCHOR_RE.search(text))
