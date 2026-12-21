"""Zero-Model, Zero-Dirty-Wordlist Bilingual Macro/Micro/Macro-Light Budget Router.

Architecture:
1. Heavy `macro` (<= 1,100 tok dual-date skeleton):
   - Admitted strictly for explicit macro grammar queries (`ORDERING_GRAMMAR_RE` /
     `SYNTHESIS_GRAMMAR_RE`) after passing abstention and proper-noun guards.
2. Precision `macro_light` Channel (<= 600 tok dual-date skeleton):
   - For non-ordering/non-synthesis queries that pass abstention, proper-noun,
     specific-date, and state/time-edge guards, match universal EN/ZH closed-class
     cross-session grammar (`CROSS_SESSION_LIGHT_GRAMMAR_RE`), and show cross-session
     dispersion (`s_hit >= 3` and `len(skel_matched) >= 2`).
   - Leaves >= 3,800 tokens for verbatim user quotes + lossless assistant pruning.

Pure local, deterministic, zero external API calls, zero domain/topic wordlists, EN/ZH bilingual.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import re
from typing import Any, Mapping, Sequence

# ---------------------------------------------------------------------------
# Hard Budget Constants
# ---------------------------------------------------------------------------
TOTAL_BUDGET_TOKENS = 4500
SKELETON_MAX_BUDGET_TOKENS = 1100
LIGHT_SKELETON_MAX_BUDGET_TOKENS = 600
MACRO_MIN_RAW_BUDGET_TOKENS = 3100
DEFAULT_SEP_RESERVE_TOKENS = 100

SKELETON_ANTI_HALLUCINATION_CONTRACT = (
    "## Chronological User Event Skeleton (Index Only — Verify Details in Verbatim Quotes)\n"
    "> Scope: Verified user-stated events up to {now_date}. "
    "Format: #N [Chat: YYYY-MM-DD | Event: YYYY-MM-DD] (Session, Turns) [Status] Fact.\n"
    "> Grounding Rule: This timeline is a compressed index of recorded user history, NOT exhaustive. "
    "If the specific entity or event asked by the user does not appear in EITHER this timeline OR "
    "the verbatim quotes below, explicitly state that it is not mentioned in the history; "
    "NEVER guess or substitute a different topic."
)

# ---------------------------------------------------------------------------
# Signal 1: Universal Bilingual Macro-Intent Grammar (Closed-Class Only)
# ---------------------------------------------------------------------------
ORDERING_GRAMMAR_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:chronological(?:ly)?|timeline"
    r"|in\s+(?:what\s+)?(?:chronological\s+)?order"
    r"|order\s+in\s+which"
    r"|sequence\s+(?:of|in\s+which)"
    r"|from\s+(?:earliest|first)\s+to\s+(?:latest|last)"
    r"|put\s+.{0,45}\bin\s+(?:chronological\s+)?order"
    r"|arrange\s+.{0,45}\b(?:chronologically|in\s+(?:chronological\s+)?order)"
    r"|sort\s+.{0,45}\b(?:chronologically|by\s+(?:date|time)|in\s+order)"
    r"|list\s+.{0,45}\bin\s+(?:chronological\s+)?order"
    r"|rank\s+.{0,45}\b(?:chronologically|from\s+earliest)"
    r"|order\s+(?:the\s+)?(?:following|these)\s+(?:events?|items?|activities|milestones|occurrences)"
    r")\b"
    r"|(?:先后顺序|时间顺序|按时间(?:排序|排列|先后)|时间线|从早到晚|从先到后"
    r"|按发生(?:时间|先后)?(?:顺序|排序|排列)|排一下顺序|排出(?:先后|时间)?顺序"
    r"|哪个先发生.{0,12}哪个后|按先后(?:排序|排列|列出))"
    r")"
)

SYNTHESIS_GRAMMAR_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:summarize|summarise|summary|overview|recap|rundown"
    r"|brief\s+me\s+on|walk\s+me\s+through"
    r"|trace\s+the\s+(?:history|evolution|progression|journey|arc)"
    r"|how\s+(?:has|have|did)\s+.{1,45}\b(?:evolv|chang|develop|progress)\w*\s+over\s+time"
    r"|throughout\s+(?:our|the)\s+(?:conversations?|history|chats?|discussions?|sessions?)"
    r"|across\s+(?:all\s+)?(?:our|the)\s+(?:conversations?|history|chats?|sessions?)"
    r"|all\s+(?:the\s+)?(?:times|stages|steps|milestones|changes|decisions|events|updates)\b"
    r"|give\s+me\s+a\s+(?:full|complete|comprehensive|brief|high[- ]level|detailed)\s+(?:summary|overview|recap|rundown)"
    r")\b"
    r"|(?:总结|概括|汇总|梳理一下|回顾一下|复盘一下|全过程|整个过程"
    r"|演进(?:过程|脉络)?|发展脉络|变化历程|一路以来|历次"
    r"|所有(?:的)?(?:变化|决定|阶段|经历|安排|事件|进展|计划|讨论))"
    r")"
)

# Universal closed-class cross-session reasoning grammar (for `macro_light` <= 600 tok)
CROSS_SESSION_LIGHT_GRAMMAR_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:across|throughout)\s+(?:all\s+)?(?:our|the|my)\s+(?:conversations?|history|chats?|discussions?|sessions?|messages?)\b"
    r"|\bacross\s+all\s+(?:sessions?|conversations?|messages?|chats?)\b"
    r"|\b(?:evolv|progress|chang)\w*\s+from\s+(?:my\s+)?(?:initial|original|first|earlier)\b"
    r"|\b(?:considering|given)\s+(?:my|the)\s+.{1,80}\band\b"
    r"|(?:结合|综合|对比|纵观).{0,20}(?:多次|历次|之前|不同|所有).{0,10}(?:对话|聊天|记录|会话|消息)"
    r")"
)

# Universal closed-class guard for temporal arithmetic / state-update / contradiction edge queries
# Prevents `macro_light` from touching precise temporal-calc, latest-state-lock, or contradiction queries.
_STATE_TIME_EDGE_GUARD_RE = re.compile(
    r"(?i)(?:"
    r"\bhow\s+(?:many\s+(?:days|weeks|months|years)|long\s+(?:ago|before|after|since|between))\b"
    r"|\b(?:contradict\w*|inconsisten\w*|conflict(?:s|ing)?\s+between|discrepanc\w*)\b"
    r"|\b(?:current(?:ly)?|latest|most\s+recent|as\s+of\s+now|updated?\s+to)\s+(?:status|state|address|number|price|plan|decision|choice)\b"
    r"|(?:隔了多久|相差几天|矛盾|冲突|不一致|最新(?:状态|决定|地址|计划))"
    r")"
)

# ---------------------------------------------------------------------------
# Closed-Class Stopwords & Generic Task Instruction Words (Zero Domain Words)
# ---------------------------------------------------------------------------
_EN_CLOSED_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
        "can", "could", "did", "do", "does", "done", "for", "from", "had", "has",
        "have", "he", "her", "here", "him", "his", "how", "i", "if", "in", "into",
        "is", "it", "its", "just", "me", "more", "most", "my", "no", "not", "of",
        "on", "or", "our", "out", "over", "she", "should", "so", "some", "than",
        "that", "the", "their", "them", "then", "there", "these", "they", "this",
        "those", "through", "to", "too", "up", "us", "very", "was", "we", "were",
        "what", "when", "where", "which", "who", "whom", "whose", "why", "will",
        "with", "would", "you", "your", "yours", "about", "across", "after",
        "before", "between", "during", "throughout", "under", "within", "without",
        "only", "exactly", "never", "always", "also", "even", "still", "already",
        "yet", "both", "each", "either", "neither", "must", "may", "might",
        "please", "include", "including", "without", "other", "different", "various",
        "aspects", "aspect", "related", "brought", "bring", "ways", "way",
        "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "summarize", "summarise", "summary", "overview", "recap", "rundown",
        "brief", "walk", "trace", "list", "put", "arrange", "sort", "rank",
        "order", "chronological", "chronologically", "timeline", "sequence",
        "earliest", "latest", "first", "last", "following", "give", "tell",
        "provide", "describe", "explain", "show", "detail", "detailed", "full",
        "complete", "comprehensive", "main", "key", "all", "every", "whole",
        "entire", "history", "conversation", "conversations", "chat", "chats",
        "discussion", "discussions", "session", "sessions", "message", "messages",
        "event", "events", "time", "times", "stage", "stages", "step", "steps",
        "milestone", "milestones", "change", "changes", "changed", "decision",
        "decisions", "update", "updates", "plan", "plans", "evolution",
        "evolve", "evolved", "progression", "progress", "develop", "development",
        "mention", "mentioned", "discussed", "talked", "said", "happened",
        "occurred", "previously", "earlier", "later", "so", "far",
    }
)

# Closed-class uppercase emphasis words (separated from genuine acronyms like NASA/GDPR/UEFA)
_EN_UPPER_EMPHASIS_WORDS = frozenset(
    {
        "ONLY", "EXACTLY", "NEVER", "ALWAYS", "MUST", "EACH", "EVERY",
        "WITHOUT", "NONE", "BOTH", "ALL", "NOT", "AND", "OR", "STRICTLY",
    }
)

_EN_CALENDAR_WORDS = frozenset(
    {
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        "january", "february", "march", "april", "may", "june", "july", "august",
        "september", "october", "november", "december",
        "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    }
)

_ZH_STRIP_PHRASES = (
    "总结一下", "概括一下", "汇总一下", "梳理一下", "回顾一下", "复盘一下",
    "按时间顺序", "按发生顺序", "按先后顺序", "排一下顺序", "先后顺序", "时间顺序",
    "从早到晚", "从先到后", "时间线", "全过程", "整个过程", "演进过程", "演进脉络",
    "发展脉络", "变化历程", "一路以来", "聊天记录", "对话历史", "对话记录", "历史记录",
    "所有关于", "所有的", "全部的", "关于我", "请帮我", "帮我", "请你", "请问",
    "总结", "概括", "汇总", "梳理", "回顾", "复盘", "排序", "排列", "列出",
    "历次", "所有", "全部", "整个", "关于", "一下", "我们", "我的", "自己",
    "曾经", "之前", "以前", "过去", "目前", "迄今", "为止", "发生", "提到",
    "讨论", "聊过", "说过", "决定", "变化", "阶段", "经历", "安排", "计划",
    "事件", "事情", "进展", "情况", "内容", "里程碑", "哪些", "什么", "怎么", "如何",
    "以及", "还有", "或者", "并且", "因为", "所以", "如果", "但是", "还是",
)

_ZH_STOP_CHARS = frozenset("的了呢吗吧啊呀哦嗯我你他她它在是有和与或把被让给向从到对为以之这那哪各每都也就还再很太更最")

_WORD_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?:[.?!\n]+|\s{2,})")
_CAP_WORD_RE = re.compile(r"\b([A-Z][a-zA-Z0-9_-]{1,})\b")
_SPECIFIC_DATE_MENTION_RE = re.compile(
    r"(?i)(?:\b(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\b"
    r"|\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2}\b"
    r"|\d{1,2}\s*月\s*\d{1,2}\s*[日号])"
)


def generic_tokenize(text: str) -> list[str]:
    """Universal, zero-lexicon bilingual tokenizer (ASCII alnum + CJK unigrams/bigrams)."""
    if not text:
        return []
    lower = text.lower()
    tokens: list[str] = _WORD_RE.findall(lower)
    for run in _CJK_RUN_RE.findall(lower):
        if len(run) == 1:
            tokens.append(run)
        else:
            for ch in run:
                tokens.append(ch)
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
    return tokens


def _light_en_stem(word: str) -> str:
    """Minimal pure-morphological English stemmer for lexical overlap matching."""
    w = word.lower()
    if len(w) <= 3:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("ing") and len(w) > 5:
        return w[:-3]
    if w.endswith("ed") and len(w) > 4:
        return w[:-2]
    if w.endswith("es") and len(w) > 4:
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


@dataclass(frozen=True)
class QueryContentTerms:
    """Extracted non-stopword content terms & proper-noun signals from a query."""

    en_terms: tuple[str, ...]
    zh_terms: tuple[str, ...]
    proper_nouns: tuple[str, ...]

    @property
    def all_terms(self) -> tuple[str, ...]:
        return self.en_terms + self.zh_terms

    @property
    def is_empty(self) -> bool:
        return not (self.en_terms or self.zh_terms)


def extract_query_content_terms(question: str) -> QueryContentTerms:
    """Extract content terms (stripping closed-class stopwords & generic task verbs)."""
    if not question:
        return QueryContentTerms((), (), ())

    en_seen: set[str] = set()
    en_terms: list[str] = []
    for raw_w in _WORD_RE.findall(question.lower()):
        if len(raw_w) <= 1 and not raw_w.isdigit():
            continue
        if raw_w in _EN_CLOSED_STOPWORDS or raw_w in _EN_CALENDAR_WORDS:
            continue
        if raw_w not in en_seen:
            en_seen.add(raw_w)
            en_terms.append(raw_w)

    proper_seen: set[str] = set()
    proper_nouns: list[str] = []
    for sent in _SENTENCE_SPLIT_RE.split(question):
        s_strip = sent.strip()
        if not s_strip:
            continue
        first_m = re.match(r"^\s*[\"'(\[]*[A-Za-z0-9_-]+", s_strip)
        rest = s_strip[first_m.end() :] if first_m else s_strip
        for m in _CAP_WORD_RE.finditer(rest):
            tok = m.group(1)
            low = tok.lower()
            if low in _EN_CLOSED_STOPWORDS or low in _EN_CALENDAR_WORDS or low == "i":
                continue
            # Separate closed-class uppercase emphasis words from genuine acronyms (e.g. NASA, GDPR)
            if tok in _EN_UPPER_EMPHASIS_WORDS:
                continue
            if low not in proper_seen:
                proper_seen.add(low)
                proper_nouns.append(low)

    zh_cleaned = question
    for phrase in _ZH_STRIP_PHRASES:
        zh_cleaned = zh_cleaned.replace(phrase, " ")

    zh_seen: set[str] = set()
    zh_terms: list[str] = []
    for run in _CJK_RUN_RE.findall(zh_cleaned):
        trimmed = run
        while trimmed and trimmed[0] in _ZH_STOP_CHARS:
            trimmed = trimmed[1:]
        while trimmed and trimmed[-1] in _ZH_STOP_CHARS:
            trimmed = trimmed[:-1]
        if not trimmed:
            continue
        if len(trimmed) >= 2:
            if trimmed not in zh_seen:
                zh_seen.add(trimmed)
                zh_terms.append(trimmed)
            if len(trimmed) > 2:
                for i in range(len(trimmed) - 1):
                    bg = trimmed[i : i + 2]
                    if bg not in zh_seen and not all(c in _ZH_STOP_CHARS for c in bg):
                        zh_seen.add(bg)
                        zh_terms.append(bg)
        else:
            if trimmed not in _ZH_STOP_CHARS and trimmed not in zh_seen:
                zh_seen.add(trimmed)
                zh_terms.append(trimmed)

    return QueryContentTerms(
        en_terms=tuple(en_terms),
        zh_terms=tuple(zh_terms),
        proper_nouns=tuple(proper_nouns),
    )


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _date_to_ordinal_ms(date_str: Any) -> int | None:
    if date_str is None:
        return None
    if isinstance(date_str, (int, float)):
        val = float(date_str)
        return int(round(val * 1000.0)) if abs(val) < 1e11 else int(round(val))
    if isinstance(date_str, datetime):
        dt = date_str if date_str.tzinfo is not None else date_str.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000.0))
    if isinstance(date_str, str):
        s = date_str.strip()
        if not s or s.lower() == "unknown":
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        if re.fullmatch(r"\d{4}", s):
            s = f"{s}-01-01"
        elif re.fullmatch(r"\d{4}-\d{2}", s):
            s = f"{s}-01"
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(round(dt.timestamp() * 1000.0))
        except ValueError:
            return None
    return None


def _entry_effective_ts_ms(entry: Any) -> int | None:
    ev = _field(entry, "event_date")
    if ev and str(ev).strip().lower() != "unknown":
        ms = _date_to_ordinal_ms(ev)
        if ms is not None:
            return ms
    for k in ("chat_date", "spoken_at", "known_at"):
        ms = _date_to_ordinal_ms(_field(entry, k))
        if ms is not None:
            return ms
    return None


def _entry_text(entry: Any) -> str:
    topic = str(_field(entry, "topic_key", "") or "")
    fact = str(_field(entry, "fact", "") or "")
    return f"{topic} {fact}".strip()


def _candidate_text(cand: Any) -> str:
    if isinstance(cand, str):
        return cand
    for k in ("raw_text", "text", "full_text", "user", "content"):
        v = _field(cand, k)
        if v:
            return str(v)
    return ""


def _candidate_session(cand: Any) -> str:
    for k in ("session_id", "session"):
        v = _field(cand, k)
        if v:
            return str(v)
    return ""


def _candidate_ts_ms(cand: Any) -> int | None:
    for k in ("timestamp_ms", "session_timestamp", "known_at", "time", "chat_date"):
        v = _field(cand, k)
        if v is not None:
            ms = _date_to_ordinal_ms(v)
            if ms is not None:
                return ms
    return None


def _match_terms_in_text(q_terms: QueryContentTerms, text: str) -> set[str]:
    if not text or q_terms.is_empty:
        return set()
    lower = text.lower()
    matched: set[str] = set()

    if q_terms.en_terms:
        doc_words = set(_WORD_RE.findall(lower))
        doc_stems = {_light_en_stem(w) for w in doc_words}
        for t in q_terms.en_terms:
            if t in doc_words or _light_en_stem(t) in doc_stems:
                matched.add(t)

    if q_terms.zh_terms:
        for t in q_terms.zh_terms:
            if t in lower:
                matched.add(t)

    return matched


def _bm25_scores(
    query_tokens: Sequence[str],
    docs_tokens: Sequence[Sequence[str]],
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    n_docs = len(docs_tokens)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs
    doc_lens = [len(d) for d in docs_tokens]
    avg_dl = sum(doc_lens) / float(n_docs) if n_docs else 0.0
    if avg_dl <= 0.0:
        return [0.0] * n_docs

    term_freqs = [Counter(d) for d in docs_tokens]
    doc_freqs: dict[str, int] = {}
    for tf in term_freqs:
        for term in tf:
            doc_freqs[term] = doc_freqs.get(term, 0) + 1

    idfs: dict[str, float] = {}
    for term in set(query_tokens):
        df = doc_freqs.get(term, 0)
        if df > 0:
            idfs[term] = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
    if not idfs:
        return [0.0] * n_docs

    scores = [0.0] * n_docs
    for i, tf_map in enumerate(term_freqs):
        dl = doc_lens[i]
        if dl == 0:
            continue
        norm = k1 * (1.0 - b + b * (dl / avg_dl))
        s = 0.0
        for term, idf in idfs.items():
            tf = tf_map.get(term, 0)
            if tf > 0:
                s += idf * (tf * (k1 + 1.0)) / (tf + norm)
        scores[i] = s
    return scores


def _compute_bucket_entropy(hit_timestamps: Sequence[int], min_ts: int, max_ts: int, num_buckets: int = 5) -> float:
    if not hit_timestamps or max_ts <= min_ts or num_buckets <= 1:
        return 0.0
    span = float(max_ts - min_ts)
    counts = [0] * num_buckets
    for ts in hit_timestamps:
        pos = max(0.0, min(1.0, (ts - min_ts) / span))
        b = min(num_buckets - 1, int(pos * num_buckets))
        counts[b] += 1
    total = float(sum(counts))
    if total <= 0.0:
        return 0.0
    entropy = 0.0
    for c in counts:
        if c > 0:
            p = c / total
            entropy -= p * math.log(p)
    return entropy / math.log(float(num_buckets))


@dataclass(frozen=True)
class BudgetRouteDecision:
    mode: str  # "micro" | "macro" | "macro_light"
    skeleton_budget: int
    raw_budget: int
    total_budget: int
    reasons: tuple[str, ...]
    abstention_shield_triggered: bool = False
    ordering_grammar_hit: bool = False
    synthesis_grammar_hit: bool = False
    s_hit: int = 0
    r_span: float = 0.0
    h_norm: float = 0.0
    query_content_terms: tuple[str, ...] = ()
    skeleton_matched_terms: tuple[str, ...] = ()
    raw_matched_terms: tuple[str, ...] = ()
    unmatched_proper_nouns: tuple[str, ...] = ()
    diagnostics: dict[str, Any] = field(default_factory=dict)


def compute_dynamic_raw_budget(
    actual_skeleton_tokens: int,
    *,
    sep_tokens: int = DEFAULT_SEP_RESERVE_TOKENS,
    total_budget: int = TOTAL_BUDGET_TOKENS,
    max_skeleton_budget: int = SKELETON_MAX_BUDGET_TOKENS,
) -> int:
    if actual_skeleton_tokens < 0:
        raise ValueError(f"actual_skeleton_tokens must be >= 0, got {actual_skeleton_tokens}")
    if actual_skeleton_tokens > max_skeleton_budget:
        raise ValueError(
            f"actual_skeleton_tokens ({actual_skeleton_tokens}) exceeds max_skeleton_budget ({max_skeleton_budget})"
        )
    if sep_tokens < 0:
        raise ValueError(f"sep_tokens must be >= 0, got {sep_tokens}")
    raw_budget = total_budget - actual_skeleton_tokens - sep_tokens
    if raw_budget < 0:
        raise ValueError(
            f"Negative raw budget ({raw_budget}) from total={total_budget}, skel={actual_skeleton_tokens}, sep={sep_tokens}"
        )
    return raw_budget


def route_macro_micro(
    question: str,
    skeleton_entries: Sequence[Any],
    upstream_candidates: Sequence[Any] = (),
    *,
    total_budget: int = TOTAL_BUDGET_TOKENS,
    max_skeleton_budget: int = SKELETON_MAX_BUDGET_TOKENS,
    light_skeleton_budget: int = LIGHT_SKELETON_MAX_BUDGET_TOKENS,
    sep_reserve_tokens: int = DEFAULT_SEP_RESERVE_TOKENS,
) -> BudgetRouteDecision:
    """Zero-model, zero-dirty-wordlist bilingual router v3-Precision (MICRO / MACRO / MACRO_LIGHT)."""
    q = (question or "").strip()
    ordering_hit = bool(ORDERING_GRAMMAR_RE.search(q))
    synthesis_hit = bool(SYNTHESIS_GRAMMAR_RE.search(q))
    q_terms = extract_query_content_terms(q)

    active_entries = [
        e for e in (skeleton_entries or ())
        if _field(e, "authorized", True) and not _field(e, "revoked", False)
    ]
    distinct_sessions = {str(_field(e, "session_id", "")) for e in active_entries if _field(e, "session_id")}

    # Step 1: Prerequisite check — short history needs no skeleton
    if len(active_entries) < 3 or len(distinct_sessions) < 2:
        return BudgetRouteDecision(
            mode="micro",
            skeleton_budget=0,
            raw_budget=total_budget,
            total_budget=total_budget,
            reasons=("short_history_prerequisite_micro",),
            ordering_grammar_hit=ordering_hit,
            synthesis_grammar_hit=synthesis_hit,
            query_content_terms=q_terms.all_terms,
            diagnostics={"n_entries": len(active_entries), "n_sessions": len(distinct_sessions)},
        )

    top_upstream = list(upstream_candidates or ())[:30]
    skel_texts = [_entry_text(e) for e in active_entries]
    raw_texts = [_candidate_text(c) for c in top_upstream]

    skel_matched: set[str] = set()
    for txt in skel_texts:
        skel_matched |= _match_terms_in_text(q_terms, txt)

    raw_matched: set[str] = set()
    raw_top1_hits = 0
    for txt in raw_texts:
        m = _match_terms_in_text(q_terms, txt)
        raw_matched |= m
        if len(m) > raw_top1_hits:
            raw_top1_hits = len(m)

    all_matched = skel_matched | raw_matched
    unmatched_proper = tuple(p for p in q_terms.proper_nouns if p not in all_matched)

    q_bm25_tokens = generic_tokenize(" ".join(q_terms.all_terms)) if not q_terms.is_empty else generic_tokenize(q)
    skel_docs_tokens = [generic_tokenize(t) for t in skel_texts]
    skel_bm25 = _bm25_scores(q_bm25_tokens, skel_docs_tokens)

    all_ts = [ts for e in active_entries if (ts := _entry_effective_ts_ms(e)) is not None]
    min_hist_ts = min(all_ts) if all_ts else 0
    max_hist_ts = max(all_ts) if all_ts else 0

    hit_sessions: set[str] = set()
    hit_timestamps: list[int] = []
    for e, sc in zip(active_entries, skel_bm25):
        if sc > 0.0:
            sid = str(_field(e, "session_id", ""))
            if sid:
                hit_sessions.add(sid)
            ts = _entry_effective_ts_ms(e)
            if ts is not None:
                hit_timestamps.append(ts)

    upstream_hit_sessions: set[str] = set()
    upstream_hit_ts: list[int] = []
    if top_upstream and not q_terms.is_empty:
        raw_docs_tokens = [generic_tokenize(t) for t in raw_texts]
        raw_bm25 = _bm25_scores(q_bm25_tokens, raw_docs_tokens)
        top_raw_bm25 = max(raw_bm25) if raw_bm25 else 0.0
        for c, sc in zip(top_upstream, raw_bm25):
            if sc > 0.0 and sc >= top_raw_bm25 * 0.45:
                sid = _candidate_session(c)
                if sid:
                    upstream_hit_sessions.add(sid)
                ts = _candidate_ts_ms(c)
                if ts is not None:
                    upstream_hit_ts.append(ts)

    combined_hit_sessions = hit_sessions | upstream_hit_sessions
    combined_hit_ts = hit_timestamps if hit_timestamps else upstream_hit_ts

    s_hit = len(combined_hit_sessions)
    if combined_hit_ts and max_hist_ts > min_hist_ts:
        r_span = (max(combined_hit_ts) - min(combined_hit_ts)) / float(max_hist_ts - min_hist_ts)
    else:
        r_span = 0.0
    h_norm = _compute_bucket_entropy(combined_hit_ts, min_hist_ts, max_hist_ts, num_buckets=5)

    diag = {
        "n_entries": len(active_entries),
        "n_sessions": len(distinct_sessions),
        "skel_hit_sessions": len(hit_sessions),
        "upstream_hit_sessions": len(upstream_hit_sessions),
        "raw_top1_hits": raw_top1_hits,
    }

    # ------------------------------------------------------------------
    # Step 2: Abstention & Micro-Lock Hard Guard
    # ------------------------------------------------------------------
    is_open_global_synthesis = (synthesis_hit or ordering_hit) and q_terms.is_empty

    if not is_open_global_synthesis and not q_terms.is_empty:
        zero_hit_everywhere = (len(skel_matched) == 0 and len(raw_matched) == 0)

        all_proper_missing = (
            bool(q_terms.proper_nouns)
            and len(unmatched_proper) == len(q_terms.proper_nouns)
            and len(skel_matched) == 0
            and (not ordering_hit or len(raw_matched) == 0)
        )

        weak_disguised_synthesis = (
            (synthesis_hit or ordering_hit)
            and len(skel_matched) == 0
            and raw_top1_hits == 0
        )

        zh_core_phrases = [t for t in q_terms.zh_terms if len(t) >= 2]
        zh_unmatched_core = [t for t in zh_core_phrases if t not in all_matched]
        zh_specific_entity_missing = (
            bool(zh_core_phrases)
            and (synthesis_hit or ordering_hit)
            and (len(zh_unmatched_core) / float(len(zh_core_phrases))) >= 0.65
            and len(skel_matched) == 0
        )

        if zero_hit_everywhere or all_proper_missing or weak_disguised_synthesis or zh_specific_entity_missing:
            reasons = ["ABSTENTION_SHIELD_ABORT"]
            if zero_hit_everywhere:
                reasons.append("zero_hit_skeleton_and_raw")
            if all_proper_missing:
                reasons.append("all_proper_nouns_unmatched")
            if weak_disguised_synthesis:
                reasons.append("disguised_macro_zero_hit")
            if zh_specific_entity_missing:
                reasons.append("zh_core_entity_unmatched")
            return BudgetRouteDecision(
                mode="micro",
                skeleton_budget=0,
                raw_budget=total_budget,
                total_budget=total_budget,
                reasons=tuple(reasons),
                abstention_shield_triggered=True,
                ordering_grammar_hit=ordering_hit,
                synthesis_grammar_hit=synthesis_hit,
                s_hit=s_hit,
                r_span=round(r_span, 4),
                h_norm=round(h_norm, 4),
                query_content_terms=q_terms.all_terms,
                skeleton_matched_terms=tuple(sorted(skel_matched)),
                raw_matched_terms=tuple(sorted(raw_matched)),
                unmatched_proper_nouns=unmatched_proper,
                diagnostics=diag,
            )

    # Single-point spike Micro-Lock: no macro grammar AND hits concentrated in <= 2 sessions
    if not ordering_hit and not synthesis_hit and s_hit <= 2:
        return BudgetRouteDecision(
            mode="micro",
            skeleton_budget=0,
            raw_budget=total_budget,
            total_budget=total_budget,
            reasons=("single_point_micro_lock",),
            abstention_shield_triggered=False,
            ordering_grammar_hit=False,
            synthesis_grammar_hit=False,
            s_hit=s_hit,
            r_span=round(r_span, 4),
            h_norm=round(h_norm, 4),
            query_content_terms=q_terms.all_terms,
            skeleton_matched_terms=tuple(sorted(skel_matched)),
            raw_matched_terms=tuple(sorted(raw_matched)),
            unmatched_proper_nouns=unmatched_proper,
            diagnostics=diag,
        )

    # ------------------------------------------------------------------
    # Step 3a: Heavy Macro Channel Admission (Explicit Ordering / Synthesis Grammar)
    # ------------------------------------------------------------------
    macro_reasons: list[str] = []
    if ordering_hit:
        macro_reasons.append("cond_a_ordering_grammar")
    if synthesis_hit:
        macro_reasons.append("cond_a_synthesis_grammar")

    if macro_reasons:
        skel_cap = min(max_skeleton_budget, total_budget - MACRO_MIN_RAW_BUDGET_TOKENS - sep_reserve_tokens)
        skel_cap = max(0, skel_cap)
        initial_raw = compute_dynamic_raw_budget(
            skel_cap,
            sep_tokens=sep_reserve_tokens,
            total_budget=total_budget,
            max_skeleton_budget=max_skeleton_budget,
        )
        return BudgetRouteDecision(
            mode="macro",
            skeleton_budget=skel_cap,
            raw_budget=initial_raw,
            total_budget=total_budget,
            reasons=tuple(macro_reasons),
            abstention_shield_triggered=False,
            ordering_grammar_hit=ordering_hit,
            synthesis_grammar_hit=synthesis_hit,
            s_hit=s_hit,
            r_span=round(r_span, 4),
            h_norm=round(h_norm, 4),
            query_content_terms=q_terms.all_terms,
            skeleton_matched_terms=tuple(sorted(skel_matched)),
            raw_matched_terms=tuple(sorted(raw_matched)),
            unmatched_proper_nouns=unmatched_proper,
            diagnostics=diag,
        )

    # ------------------------------------------------------------------
    # Step 3b: Precision Macro-Light Channel (<= 600 tok full-semantic skeleton)
    #          Guarded against abstention, specific dates, and state/conflict edges.
    # ------------------------------------------------------------------
    has_specific_date = bool(_SPECIFIC_DATE_MENTION_RE.search(q))
    has_state_time_edge = bool(_STATE_TIME_EDGE_GUARD_RE.search(q))
    if (
        not unmatched_proper
        and not has_specific_date
        and not has_state_time_edge
        and CROSS_SESSION_LIGHT_GRAMMAR_RE.search(q)
        and s_hit >= 3
        and len(skel_matched) >= 2
    ):
        light_cap = min(
            light_skeleton_budget,
            max_skeleton_budget,
            total_budget - MACRO_MIN_RAW_BUDGET_TOKENS - sep_reserve_tokens,
        )
        light_cap = max(0, light_cap)
        initial_raw = compute_dynamic_raw_budget(
            light_cap,
            sep_tokens=sep_reserve_tokens,
            total_budget=total_budget,
            max_skeleton_budget=max_skeleton_budget,
        )
        return BudgetRouteDecision(
            mode="macro_light",
            skeleton_budget=light_cap,
            raw_budget=initial_raw,
            total_budget=total_budget,
            reasons=("cond_c_cross_session_light_skeleton",),
            abstention_shield_triggered=False,
            ordering_grammar_hit=ordering_hit,
            synthesis_grammar_hit=synthesis_hit,
            s_hit=s_hit,
            r_span=round(r_span, 4),
            h_norm=round(h_norm, 4),
            query_content_terms=q_terms.all_terms,
            skeleton_matched_terms=tuple(sorted(skel_matched)),
            raw_matched_terms=tuple(sorted(raw_matched)),
            unmatched_proper_nouns=unmatched_proper,
            diagnostics=diag,
        )

    # ------------------------------------------------------------------
    # Step 4: Default Fallback -> MICRO
    # ------------------------------------------------------------------
    return BudgetRouteDecision(
        mode="micro",
        skeleton_budget=0,
        raw_budget=total_budget,
        total_budget=total_budget,
        reasons=("default_micro_fallback",),
        abstention_shield_triggered=False,
        ordering_grammar_hit=ordering_hit,
        synthesis_grammar_hit=synthesis_hit,
        s_hit=s_hit,
        r_span=round(r_span, 4),
        h_norm=round(h_norm, 4),
        query_content_terms=q_terms.all_terms,
        skeleton_matched_terms=tuple(sorted(skel_matched)),
        raw_matched_terms=tuple(sorted(raw_matched)),
        unmatched_proper_nouns=unmatched_proper,
        diagnostics=diag,
    )
