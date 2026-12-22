"""General-purpose L4 context packaging, inline relative-date annotation,
status-update labeling, sibling-chunk throttling, and anti-fabrication contract.

Zero persona/benchmark literals; strictly enforces the 4,500-token hard cap.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import os
from pathlib import Path
import re

DEFAULT_BUDGET = 4500
NEIGHBOR_SEEDS = 5
MAX_NEIGHBORS_PER_SOURCE = 2
MAX_NEIGHBOR_TOKENS_PER_SOURCE = 600
MAX_TOTAL_NEIGHBOR_TOKENS = 1200
RECENT_MAX_TURNS = 2
RECENT_MAX_TOKENS = 450

ANTI_FABRICATION_CONTRACT = (
    "【作答契约】\n"
    "1. 若用户提问中的数字、日期或前提与上述记忆冲突，先明确指出并纠偏，不顺着错误前提推算。\n"
    "2. 作答时自然带出与问题紧邻的关键数字、金额、规格、对象关系及动作/未落地状态。\n"
    "3. 若记忆未记载相关细节，或已过计划/约定日期但无后续结果记录，如实说明未知或暂无后续，严禁编造。"
)


def r2_guard_enabled() -> bool:
    """Return whether extended deterministic non-standard date anchors are enabled (default True)."""
    val = os.environ.get("REME_TWINWAKE_R2_GUARD", "1").strip().lower()
    return val not in ("0", "false", "off", "no")


def rb10_pruner_enabled() -> bool:
    """Return whether RB-10.1 pure-CPU Stacked-GBDT + Bala long-assistant folding is enabled (default True)."""
    val = os.environ.get("REME_TWINWAKE_RB10_PRUNER", "1").strip().lower()
    return val not in ("0", "false", "off", "no")


def v11_knapsack_enabled() -> bool:
    """Return whether NextGen V11 pressure-gated Dynamic Knapsack v2 allocator is enabled (default True)."""
    val = os.environ.get("REME_TWINWAKE_V11_KNAPSACK", "1").strip().lower()
    return val not in ("0", "false", "off", "no")


@lru_cache(maxsize=1)
def _resolve_reme_commit() -> str:
    """Resolve current ReMe short git commit hash without spawning a subprocess."""
    try:
        git_dir = Path(__file__).resolve().parents[2] / ".git"
        if git_dir.is_file():
            ptr = git_dir.read_text(encoding="utf-8", errors="replace").strip()
            if ptr.startswith("gitdir:"):
                git_dir = (git_dir.parent / ptr[7:].strip()).resolve()
        head_file = git_dir / "HEAD"
        if not head_file.is_file():
            return "unknown"
        head = head_file.read_text(encoding="utf-8", errors="replace").strip()
        if head.startswith("ref:"):
            ref_name = head[4:].strip()
            ref_file = git_dir / ref_name
            if ref_file.is_file():
                commit = ref_file.read_text(encoding="utf-8", errors="replace").strip()
                return commit[:7] if commit else "unknown"
            packed = git_dir / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                    if not line or line.startswith("#") or line.startswith("^"):
                        continue
                    parts = line.split()
                    if len(parts) >= 2 and parts[1] == ref_name:
                        return parts[0][:7]
            return "unknown"
        return head[:7] if head else "unknown"
    except Exception:
        return "unknown"


def build_runtime_trace(
    *,
    memory_tokens: int,
    evicted_count: int,
    rb10_stats: dict,
    v11_stats: dict | None = None,
) -> dict:
    """Build concise, uniform runtime_trace metadata for retrieval/packing observability."""
    v11 = v11_stats or {}
    return {
        "reme_commit": _resolve_reme_commit(),
        "rb10_enabled": bool(rb10_stats.get("enabled", False)),
        "rb10_triggered": bool(rb10_stats.get("triggered", False)),
        "skipped_reason": rb10_stats.get("skipped_reason"),
        "memory_tokens": int(memory_tokens),
        "evicted_count": int(evicted_count),
        "folded_blocks": int(rb10_stats.get("long_assistants_folded", 0)),
        "saved_tokens": int(rb10_stats.get("saved_tokens", 0)),
        "fallback_error": rb10_stats.get("fallback_error"),
        "v11_knapsack_enabled": bool(v11.get("enabled", v11_knapsack_enabled())),
        "v11_pressure_gated": bool(v11.get("pressure_gated", False)),
        "v11_gate_reason": v11.get("gate_reason"),
        "v11_allocator_called": bool(v11.get("allocator_called", False)),
        "v11_allocator_adopted": bool(v11.get("allocator_adopted", False)),
        "v11_allocated_changed": bool(v11.get("allocated_changed", False)),
        "v11_saved_tokens": int(v11.get("saved_tokens", 0)),
        "v11_recovered_blocks": int(v11.get("recovered_blocks", 0)),
        "v11_fallback_reason": v11.get("fallback_reason"),
    }


_V11_TRANSCRIPT_ROLE_RE = re.compile(
    r"(?m)^(?P<header>\[(?P<role>user|assistant|system)(?:\s*@\s*[^\]]+)?\])(?P<sep>[ \t]*)"
)
_V11_WORD_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")


def _parse_transcript_segments(text: str) -> tuple[str, list[tuple[str, str, str, str, str, str]]] | None:
    """Split a multi-turn transcript body into (prefix, [(role, header, sep, lead_ws, content, trail_ws), ...])."""
    if not text:
        return None
    matches = list(_V11_TRANSCRIPT_ROLE_RE.finditer(text))
    if not matches:
        return None
    prefix = text[: matches[0].start()]
    blocks: list[tuple[str, str, str, str, str, str]] = []
    for idx, m in enumerate(matches):
        role = m.group("role")
        header = m.group("header")
        sep = m.group("sep")
        body_start = m.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        raw_seg = text[body_start:body_end]
        lead_len = len(raw_seg) - len(raw_seg.lstrip())
        trail_len = len(raw_seg) - len(raw_seg.rstrip())
        lead_ws = raw_seg[:lead_len]
        trail_ws = raw_seg[len(raw_seg) - trail_len :] if trail_len > 0 else ""
        content = raw_seg.strip()
        blocks.append((role, header, sep, lead_ws, content, trail_ws))
    return prefix, blocks


def _fallback_sentence_scores(query: str, spans) -> list[float]:
    """Deterministic stdlib fallback sentence scorer if Stacked-GBDT weights are unavailable."""
    q_toks = set(_V11_WORD_RE.findall((query or "").lower()))
    n = len(spans)
    out: list[float] = []
    for idx, sp in enumerate(spans):
        txt = sp.text if hasattr(sp, "text") else str(sp)
        s_toks = set(_V11_WORD_RE.findall(txt.lower()))
        overlap = (len(q_toks & s_toks) / max(1, len(q_toks))) if q_toks else 0.0
        boundary_bonus = 0.20 if (idx == 0 or idx == n - 1) else 0.0
        num_bonus = 0.10 if any(ch.isdigit() for ch in txt) else 0.0
        score = min(0.95, 0.25 + 0.55 * overlap + boundary_bonus + num_bonus)
        out.append(round(score, 5))
    return out


def _extract_numeric_rank_score(scored_obj, rank_idx: int, total: int) -> float:
    """Extract a deterministic scalar rank score from `scored[key]` or rank position."""
    if scored_obj is not None:
        raw = getattr(scored_obj, "scores", None)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return float(raw)
        if isinstance(raw, dict):
            for field in ("fused", "score", "final", "hybrid", "vector", "keyword"):
                val = raw.get(field)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    return float(val)
    return 1.0 - (float(rank_idx) / float(max(1, total)))


def _make_v11_stats(
    *,
    enabled: bool,
    gate_reason: str,
    pass1_evicted_count: int = 0,
    post_rb10_evicted_count: int = 0,
    tokens_before: int = 0,
) -> dict:
    """Create a canonical, honest V11 Knapsack v2 status dict (four-state split)."""
    return {
        "enabled": bool(enabled),
        "pressure_gated": False,
        "gate_reason": gate_reason,
        "allocator_called": False,
        "allocator_adopted": False,
        "allocated_changed": False,
        "repack_mode": None,
        "tokens_before": int(tokens_before),
        "tokens_after": int(tokens_before),
        "saved_tokens": 0,
        "compressed_orig_saved_tokens": 0,
        "recovered_blocks": 0,
        "reallocated_blocks": 0,
        "kept_slots": 0,
        "zeroed_slots": 0,
        "knapsack_selected_sents": 0,
        "temporal_locked_sents": 0,
        "fidelity_failures": 0,
        "pass1_evicted_count": int(pass1_evicted_count),
        "post_rb10_evicted_count": int(post_rb10_evicted_count),
        "fallback": False,
        "fallback_reason": None,
    }

_WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_WEEKDAY_INDEX = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

_NEGATED_DATE_BEFORE_RE = re.compile(
    r"(?:一直以为是?|原来以为是?|本以为是?|原以为是?|之前以为是?|不是|并非)[^，,。！？；\n]{0,4}$"
)
_ALREADY_ANNOTATED_RE = re.compile(r"^\s*[(（]\s*\d{4}-\d{2}-\d{2}")

_MONTH_DAY_RE = re.compile(
    r"(下个?|上个?|这个?|本)月(\d{1,2}|十[一二三四五六七八九]|二十[一二三四五六七八九]?|廿[一二三四五六七八九]?|三十|[一二三四五六七八九十])[号日]"
)
_MONTH_EDGE_RE = re.compile(r"(下个?|上个?|这个?|本)月(初|底|末)")
_WEEK_DAY_RE = re.compile(r"((?:上|下){1,2}|这|本)(?:周|星期|礼拜)([一二三四五六日天])")
_FIXED_OFFSET_SPECS = (
    (3, re.compile(r"大后天")),
    (-3, re.compile(r"大前天")),
    (-2, re.compile(r"(?<!大)前天")),
    (-1, re.compile(r"昨天|昨日|昨晚")),
    (1, re.compile(r"明天|明日|明早|明晚")),
    (2, re.compile(r"(?<![大往以然最先背午今明休退之])后天(?![气冷热亮黑晴阴雨雪堂院生性天])")),
)
_N_DAYS_LATER_RE = re.compile(
    r"(?:(?:再过|过|等)([一二三四五六七八九十两\d]{1,2})|(?<![一二三四五六七八九十两\d])([一二三四五六七八九十两\d]{1,2}))\s*天(?:后|之后|以后)"
    r"|(?:观察|等|过)?(一|两|二)(?:周|星期|礼拜)(?:后|之后|以后)"
)

# Extended deterministic non-standard relative date anchors (guarded by REME_TWINWAKE_R2_GUARD)
_REL_YEAR_OFFSETS = {
    "大前年": -3,
    "前年": -2,
    "去年": -1,
    "今年": 0,
    "明年": 1,
    "后年": 2,
    "大后年": 3,
}
_WEEKEND_DAY_RE = re.compile(
    r"((?:上|下){1,2}|这|本)周末(?:的)?(?:周|星期|礼拜)([六日天])"
)
_NATIONAL_DAY_OFFSET_RE = re.compile(
    r"(?:(大前年|大后年|前年|后年|去年|明年|今年)(?:的)?)?国庆(?:节)?(?:假期)?(?:的)?(?:第([1-7一二三四五六七])天|头一天)"
)
_NEW_YEAR_DAY_RE = re.compile(
    r"(?:(大前年|大后年|前年|后年|去年|明年|今年)(?:的)?)?元旦(?:节|当天)?"
)
_NEW_YEAR_EVE_RE = re.compile(
    r"(?:(大前年|大后年|前年|后年|去年|明年|今年)(?:的)?)?跨年(?:夜|(?!(?:预算|项目|合同|订单|账|报表|结算|计划|方案|业绩|指标|周期|度|份|龄)))"
)
_EXPLICIT_YEAR_BEFORE_RE = re.compile(r"((?:19|20)\d{2})\s*年(?:的)?$")
_AMBIGUOUS_YEAR_BEFORE_RE = re.compile(
    r"(?:[\u4e00-\u9fff\d]{1,4}年(?:前|后|底|末|初)?|每(?:逢|次|到|个|届|回|一(?:年|次)))(?:的)?$"
)
_CLAUSE_YEAR_CUE_RE = re.compile(
    r"(?:(?:大前年|大后年|前年|后年|去年|明年|今年|那年|当年|往年|历年|每年|某年)|"
    r"[\u4e00-\u9fff\d]{1,4}年(?:前|后|底|末|初)?|每(?:逢|次|到|个|届|回|一(?:年|次)))"
)
_ALREADY_ANCHORED_BEFORE_RE = re.compile(r"[(（]\s*\d{4}-\d{2}-\d{2}[^)）]{0,8}[)）]\s*(?:的)?$")

# Only calendar-date / weekday labels are computable from relative date words;
# NEVER strip clock time / duration / meeting-time slots (e.g. 会议时间, 具体时间).
_COMPUTABLE_DATE_AVOID_SPLIT_RE = re.compile(
    r"(?:[、，,；;/]+|(?<=日期)[与及和]|(?<=日子)[与及和]|(?<=星期几)[与及和]|(?<=星期)[与及和]|(?<=周几)[与及和]|(?<=几号)[与及和])"
)
_GENERIC_DATE_AVOID_TOKEN_RE = re.compile(
    r"^(?:具体|确切|准确|详细|实际|公历|阳历)?(?:的)?(?:公历|阳历|开始|结束)?(?:公历|阳历)?(?:日期|日子|星期几|星期|周几|几号)$"
)
_EVENT_DATE_AVOID_TOKEN_RE = re.compile(
    r"^(?:具体|确切|准确|详细|实际|公历|阳历)?(?:的)?(会议|截止|交付|到期|计划|约定|出发|返程|复查|复诊|举办|开会|活动|提交|归还|取件|到货|签约|付款)(?:公历|阳历)?(?:日期|日子|星期几|星期|周几|几号)$"
)
_UNSCHEDULED_EVENT_RE = re.compile(r"(?:未定|待定|尚未排期|未排期|没定|还没定|另行通知|未安排|尚未确定)")
_CLAUSE_SPLIT_RE = re.compile(r"[。！？；;\n，,]+")

_UPDATE_CUE_RE = re.compile(
    r"(?:改成|改到|改期|改为|改报|取消|推迟|延后|提前到|作废|不算数|换了|换成|换人|"
    r"其实|原来不是|记岔|搞混|弄错|最新|更新|后来|最终|已还清|还清了|结清|已取消|"
    r"不挪了|按原来说的|重新定|改主意|推掉)"
)
_TEMPLATE_PREFIX_RE = re.compile(
    r"(?:^|\n)\s*(?:\[(?:(?:user|assistant|system)\s*@\s*)?[^\]]+\]\s*)*"
    r"(?:[^：:\n]{0,16}(?:通知|公告|通告|提示|说明|提醒)|用户|我)\s*[：:]\s*"
)
_TEMPLATE_SUFFIX_RE = re.compile(
    r"(?:请(?:互相|相互)?转告|特此(?:通知|公告|说明|告知)|望周知|敬请谅解|请知悉|谢谢配合|感谢配合|恢复时间另行通知|另行通知|请提前做好准备|请注意安全)"
)
_UNDATED_ROLE_HEADER_RE = re.compile(r"^\s*\[(?:user|assistant|system)\]\s*")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_STOP_BIGRAMS = frozenset(
    "今天|明天|昨天|现在|刚才|最近|几天|时候|什么|怎么|因为|所以|如果|要是|虽然|但是|不过|而且|"
    "或者|还是|已经|一直|一下|一点|一些|一个|一起|一般|一样|肯定|可能|应该|大概|估计|觉得|感觉|"
    "知道|看到|听到|想到|记得|好像|不用|不要|不能|不会|可以|需要|准备|打算|开始|出来|出去|回来|"
    "回去|过来|过去|起来|下来|这边|那边|这里|那里|这么|那么|这样|那样|多少|几个|咱们|我们|你们|"
    "他们|她们|自己|人家|大家|别人|东西|事情|地方|问题|情况|意思|样子|用户|对了|顺便|还有|"
    "物业|通知|公告|提醒|提示|消息|安排|活动|时间|周一|周二|周三|周四|周五|周六|周日|"
    "上午|下午|晚上|临时|最新|关于|各位|业主|老师|同学".split("|")
)
_LINE_ISO_RE = re.compile(
    r"\[(?:(?:user|assistant|system)\s*@\s*)?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2}))\]"
)


def _parse_cn_int(token: str) -> int | None:
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if token.startswith("廿"):
        tail = token[1:]
        return 20 + (_CN_DIGITS.get(tail, 0) if tail else 0)
    if "十" in token:
        left, _, right = token.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(token)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return total // 12, (total % 12) + 1


def _fmt_date(d: date) -> str:
    return f"{d.isoformat()} {_WEEKDAY_NAMES[d.weekday()]}"


def _anchor_date(anchor: datetime | date | None, tz_offset_minutes: int | None = None) -> date | None:
    if anchor is None:
        return None
    if isinstance(anchor, datetime):
        if tz_offset_minutes is not None and anchor.tzinfo is not None:
            target_tz = timezone(timedelta(minutes=tz_offset_minutes))
            anchor = anchor.astimezone(target_tz)
        return anchor.date()
    return anchor


def annotate_relative_dates_with_hits(
    text: str,
    anchor: datetime | date | None,
    *,
    tz_offset_minutes: int | None = None,
) -> tuple[str, list[str]]:
    """Deterministically inline-annotate relative dates as `相对词(YYYY-MM-DD 周X)` and return derived YMD list."""
    if not text or anchor is None:
        return text, []
    base = _anchor_date(anchor, tz_offset_minutes)
    if base is None:
        return text, []
    monday = base - timedelta(days=base.weekday())
    taken: set[int] = set()
    hits: list[tuple[int, int, str, str]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(pos in taken for pos in range(start, end))

    def add_hit(start: int, end: int, target: date) -> None:
        if overlaps(start, end):
            return
        before = text[max(0, start - 12):start]
        if _NEGATED_DATE_BEFORE_RE.search(before):
            return
        if _ALREADY_ANNOTATED_RE.match(text[end:]):
            return
        taken.update(range(start, end))
        hits.append((start, end, _fmt_date(target), target.isoformat()))

    # 1) Explicit month + day (e.g. 下个月5号)
    for m in _MONTH_DAY_RE.finditer(text):
        mod, day_tok = m.group(1), m.group(2)
        day = _parse_cn_int(day_tok)
        if not day or day < 1 or day > 31:
            continue
        delta = 1 if mod.startswith("下") else (-1 if mod.startswith("上") else 0)
        yy, mm = _shift_month(base.year, base.month, delta)
        max_day = calendar.monthrange(yy, mm)[1]
        if day <= max_day:
            add_hit(m.start(), m.end(), date(yy, mm, day))

    # 2) Month edge (e.g. 下个月底 / 本月初)
    for m in _MONTH_EDGE_RE.finditer(text):
        mod, edge = m.group(1), m.group(2)
        delta = 1 if mod.startswith("下") else (-1 if mod.startswith("上") else 0)
        yy, mm = _shift_month(base.year, base.month, delta)
        dd = 1 if edge == "初" else calendar.monthrange(yy, mm)[1]
        add_hit(m.start(), m.end(), date(yy, mm, dd))

    # 3) Explicit week + weekday (e.g. 本周三 / 下周五 / 上周六)
    for m in _WEEK_DAY_RE.finditer(text):
        mod, wk = m.group(1), m.group(2)
        weeks = -len(mod) if mod.startswith("上") else (len(mod) if mod.startswith("下") else 0)
        target = monday + timedelta(days=weeks * 7 + _WEEKDAY_INDEX[wk])
        add_hit(m.start(), m.end(), target)

    # 4) Relative N days / weeks later
    for m in _N_DAYS_LATER_RE.finditer(text):
        day_tok = m.group(1) or m.group(2)
        if day_tok:
            n_days = _parse_cn_int(day_tok)
        else:
            wk_n = _parse_cn_int(m.group(3)) or 1
            n_days = wk_n * 7
        if n_days and 1 <= n_days <= 60:
            add_hit(m.start(), m.end(), base + timedelta(days=n_days))

    # 5) Fixed day offsets (昨天/昨晚/前天/明天/后天/大后天; naturally handles cross-year 12-31/01-01)
    for delta, pattern in _FIXED_OFFSET_SPECS:
        for m in pattern.finditer(text):
            add_hit(m.start(), m.end(), base + timedelta(days=delta))

    # 6) Extended deterministic non-standard anchors (single-day qualified weekends & fixed Gregorian holidays)
    if r2_guard_enabled():
        def _preceded_by_date_anchor(start: int) -> bool:
            pos = start
            while pos > 0 and text[pos - 1] in (" ", "\t", "的"):
                pos -= 1
            if pos > 0 and (pos - 1) in taken:
                return True
            before = text[max(0, start - 24):start]
            return bool(_ALREADY_ANCHORED_BEFORE_RE.search(before))

        def _explicit_year_before(start: int) -> int | None:
            before = text[max(0, start - 8):start]
            m_yr = _EXPLICIT_YEAR_BEFORE_RE.search(before)
            return int(m_yr.group(1)) if m_yr else None

        def _resolve_holiday_year(
            yr_mod: str | None,
            start: int,
            *,
            dec_rolls_next_year: bool = False,
        ) -> int | None:
            if yr_mod is not None:
                return base.year + _REL_YEAR_OFFSETS[yr_mod]
            explicit_yr = _explicit_year_before(start)
            if explicit_yr is not None:
                return explicit_yr
            before = text[max(0, start - 10):start]
            if _AMBIGUOUS_YEAR_BEFORE_RE.search(before):
                return None
            clause_prefix = _CLAUSE_SPLIT_RE.split(text[max(0, start - 16):start])[-1]
            if _CLAUSE_YEAR_CUE_RE.search(clause_prefix):
                return None
            if dec_rolls_next_year and base.month == 12:
                return base.year + 1
            return base.year

        for m in _WEEKEND_DAY_RE.finditer(text):
            mod, wk = m.group(1), m.group(2)
            weeks = -len(mod) if mod.startswith("上") else (len(mod) if mod.startswith("下") else 0)
            target = monday + timedelta(days=weeks * 7 + _WEEKDAY_INDEX[wk])
            add_hit(m.start(), m.end(), target)

        for m in _NATIONAL_DAY_OFFSET_RE.finditer(text):
            if _preceded_by_date_anchor(m.start()):
                continue
            yy = _resolve_holiday_year(m.group(1), m.start())
            if yy is None:
                continue
            day_tok = m.group(2)
            day = _parse_cn_int(day_tok) if day_tok else 1
            if day and 1 <= day <= 7:
                add_hit(m.start(), m.end(), date(yy, 10, day))

        for m in _NEW_YEAR_DAY_RE.finditer(text):
            if _preceded_by_date_anchor(m.start()):
                continue
            yy = _resolve_holiday_year(m.group(1), m.start(), dec_rolls_next_year=True)
            if yy is None:
                continue
            add_hit(m.start(), m.end(), date(yy, 1, 1))

        for m in _NEW_YEAR_EVE_RE.finditer(text):
            if _preceded_by_date_anchor(m.start()):
                continue
            yy = _resolve_holiday_year(m.group(1), m.start())
            if yy is None:
                continue
            add_hit(m.start(), m.end(), date(yy, 12, 31))

    if not hits:
        return text, []
    out = text
    derived_ymds = [ymd for _, _, _, ymd in sorted(hits, key=lambda item: item[0])]
    for start, end, tag, _ in sorted(hits, key=lambda item: item[0], reverse=True):
        out = f"{out[:end]}({tag}){out[end:]}"
    return out, derived_ymds


def annotate_relative_dates(
    text: str,
    anchor: datetime | date | None,
    *,
    tz_offset_minutes: int | None = None,
) -> str:
    """Deterministically inline-annotate relative dates as `相对词(YYYY-MM-DD 周X)`."""
    return annotate_relative_dates_with_hits(text, anchor, tz_offset_minutes=tz_offset_minutes)[0]


def annotate_entry_body_with_dates(
    body: str,
    first_time: datetime | None,
    last_time: datetime | None,
    *,
    tz_offset_minutes: int | None = None,
) -> tuple[str, list[str]]:
    """Annotate relative dates in a memory block and return (annotated_body, derived_ymds).

    For multi-timestamp transcripts, tracks `current_line_anchor_ts` across continuation lines
    within the same message until a new timestamped or undated role header appears.
    """
    if first_time is not None and first_time == last_time:
        return annotate_relative_dates_with_hits(body, first_time, tz_offset_minutes=tz_offset_minutes)
    lines = body.split("\n")
    changed = False
    all_derived: list[str] = []
    current_line_anchor_ts: datetime | None = None
    for i, line in enumerate(lines):
        m = _LINE_ISO_RE.search(line)
        if m:
            try:
                current_line_anchor_ts = datetime.fromisoformat(m.group(1))
            except ValueError:
                current_line_anchor_ts = None
        elif _UNDATED_ROLE_HEADER_RE.match(line):
            current_line_anchor_ts = None
        if current_line_anchor_ts is not None and line.strip():
            updated, derived = annotate_relative_dates_with_hits(
                line, current_line_anchor_ts, tz_offset_minutes=tz_offset_minutes
            )
            if derived:
                all_derived.extend(derived)
            if updated != line:
                lines[i] = updated
                changed = True
    return ("\n".join(lines) if changed else body), all_derived


def annotate_entry_body(
    body: str,
    first_time: datetime | None,
    last_time: datetime | None,
    *,
    tz_offset_minutes: int | None = None,
) -> str:
    """Annotate relative dates in a memory block using its deterministic timestamp."""
    return annotate_entry_body_with_dates(body, first_time, last_time, tz_offset_minutes=tz_offset_minutes)[0]


def _extract_derived_clauses(annotated_bodies: list[str]) -> tuple[list[str], list[str]]:
    """Return (clauses_with_derived_dates, all_clauses) from annotated memory bodies."""
    derived_clauses: list[str] = []
    all_clauses: list[str] = []
    for body in annotated_bodies:
        for clause in _CLAUSE_SPLIT_RE.split(body or ""):
            c = clause.strip()
            if not c:
                continue
            all_clauses.append(c)
            if re.search(r"\(\d{4}-\d{2}-\d{2}\s+周[一二三四五六日]\)", c):
                derived_clauses.append(c)
    return derived_clauses, all_clauses


def _event_has_derived_date(event_mod: str, derived_clauses: list[str], all_clauses: list[str]) -> bool:
    if any(event_mod in c and _UNSCHEDULED_EVENT_RE.search(c) for c in all_clauses):
        return False
    return any(event_mod in c and not _UNSCHEDULED_EVENT_RE.search(c) for c in derived_clauses)


def sanitize_card_avoid(
    avoid: str,
    has_computable_date: bool,
    *,
    annotated_bodies: list[str] | None = None,
) -> str:
    """Strip computable-date self-sabotage from card.avoid when dates are deterministically resolved.

    Event-qualified tokens (e.g. 具体会议日期) are stripped ONLY if the event modifier appears
    in a clause that actually produced a derived date (and is not marked unscheduled/TBD).
    """
    if not avoid or not has_computable_date:
        return avoid
    derived_clauses, all_clauses = (
        _extract_derived_clauses(annotated_bodies) if annotated_bodies is not None else (None, None)
    )
    parts = [p.strip() for p in _COMPUTABLE_DATE_AVOID_SPLIT_RE.split(avoid) if p.strip()]
    kept = []
    for p in parts:
        if _GENERIC_DATE_AVOID_TOKEN_RE.match(p):
            continue
        m_ev = _EVENT_DATE_AVOID_TOKEN_RE.match(p)
        if m_ev:
            if derived_clauses is None or _event_has_derived_date(m_ev.group(1), derived_clauses, all_clauses):
                continue
        kept.append(p)
    return "、".join(kept)


def clear_card() -> dict:
    return {
        "link": "",
        "must": [],
        "avoid": "",
        "active": False,
        "sources": {"link": [], "must": [], "avoid": []},
    }


def render_card(
    card: dict,
    displayed: set[str],
    *,
    has_computable_date: bool = False,
    annotated_bodies: list[str] | None = None,
) -> tuple[str, dict]:
    refs = card.get("sources") or {"link": [], "must": [], "avoid": []}

    def cites(ids) -> bool:
        return bool(ids) and set(ids).issubset(displayed)

    clean = clear_card()
    lines = []
    if card.get("link") and cites(refs.get("link")):
        clean["link"] = card["link"]
        clean["sources"]["link"] = list(refs["link"])
        lines.append("·眼下话头对应：" + clean["link"] + "（自然带出，别生硬复述）")

    must_items = card.get("must") or []
    must_refs = refs.get("must") or []
    paired = [(text, ids) for text, ids in zip(must_items, must_refs) if text and cites(ids)]
    if paired:
        clean["must"] = [text for text, _ in paired]
        clean["sources"]["must"] = [list(ids) for _, ids in paired]
        lines.append("·须一并说到：" + "；".join(clean["must"]))

    raw_avoid = card.get("avoid") or ""
    avoid_text = sanitize_card_avoid(raw_avoid, has_computable_date, annotated_bodies=annotated_bodies)
    if avoid_text and cites(refs.get("avoid")):
        clean["avoid"] = avoid_text
        clean["sources"]["avoid"] = list(refs["avoid"])
        lines.append("·记忆未写、勿补：" + avoid_text)

    clean["active"] = bool(lines)
    return ("\n".join(["【作答核对】", *lines]) if lines else ""), clean


def _strip_template_prefixes(text: str) -> str:
    s = _TEMPLATE_PREFIX_RE.sub("\n", text or "")
    s = _TEMPLATE_SUFFIX_RE.sub("", s)
    return s


def _content_bigrams(text: str) -> set[str]:
    cleaned = _strip_template_prefixes(text)
    out: set[str] = set()
    for run in _CJK_RUN_RE.findall(cleaned):
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _STOP_BIGRAMS:
                out.add(bg)
    return out


_NEGATED_UPDATE_BEFORE_RE = re.compile(
    r"(?:没有|并未|并没有|不会|不要|不是|并非|未曾|还没|尚未|没|未|不|别|无)\s*$"
)
_SCOPE_NOUN_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9]{1,4})(分部|分公司|支部|部门|团队|小组|校区|院区|园区|门店|厂区|车间|片区|号楼|栋|楼|会议室|教室|项目组|机房|集群|仓库|节点)"
)
_GENERIC_SCOPE_MODS = frozenset({"本", "该", "各", "总", "这", "那", "新", "旧", "原", "的"})
_NON_ENTITY_PREFIX_RE = re.compile(
    r"(?:今天|明天|昨天|本周|下周|上周|这周|周[一二三四五六日天]|上午|下午|晚上|关于|原定|之前|上次|本次|这次|这个|那个|参加|召开|举办|取消|改到|改成|开|的)+$"
)


def _has_affirmative_update_cue(text: str) -> bool:
    for m in _UPDATE_CUE_RE.finditer(text or ""):
        prefix = text[max(0, m.start() - 6) : m.start()]
        if not _NEGATED_UPDATE_BEFORE_RE.search(prefix):
            return True
    return False


def _has_ordering_evidence(prev_entry, curr_entry) -> bool:
    prev_ft = getattr(prev_entry, "first_time", None)
    curr_ft = getattr(curr_entry, "first_time", None)
    prev_turn = prev_entry.source.get("turn") if isinstance(getattr(prev_entry, "source", None), dict) else None
    curr_turn = curr_entry.source.get("turn") if isinstance(getattr(curr_entry, "source", None), dict) else None
    if prev_ft is not None and curr_ft is not None:
        if curr_ft > prev_ft:
            return True
        if curr_ft < prev_ft:
            return False
        return type(prev_turn) is int and type(curr_turn) is int and curr_turn > prev_turn
    if prev_ft is None and curr_ft is None:
        return type(prev_turn) is int and type(curr_turn) is int and curr_turn > prev_turn
    return False


def _longest_common_cjk_span(text_a: str, text_b: str) -> str:
    runs_a = _CJK_RUN_RE.findall(text_a)
    runs_b = _CJK_RUN_RE.findall(text_b)
    best = ""
    for ra in runs_a:
        for rb in runs_b:
            la, lb = len(ra), len(rb)
            if la < 3 or lb < 3:
                continue
            prev_row = [0] * (lb + 1)
            for i in range(1, la + 1):
                curr_row = [0] * (lb + 1)
                ca = ra[i - 1]
                for j in range(1, lb + 1):
                    if ca == rb[j - 1]:
                        val = prev_row[j - 1] + 1
                        curr_row[j] = val
                        if val > len(best):
                            best = ra[i - val : i]
                prev_row = curr_row
    return best


def _extract_leading_modifier(text: str, span: str) -> str:
    idx = text.find(span)
    if idx <= 0:
        return ""
    raw = text[max(0, idx - 4) : idx]
    m = re.search(r"([\u4e00-\u9fffA-Za-z0-9]{1,4})$", raw)
    if not m:
        return ""
    mod = _NON_ENTITY_PREFIX_RE.sub("", m.group(1)).strip()
    return "" if mod in _GENERIC_SCOPE_MODS else mod


def _has_conflicting_scope(prev_body: str, curr_body: str) -> bool:
    p = _strip_template_prefixes(prev_body)
    c = _strip_template_prefixes(curr_body)
    prev_scopes: dict[str, set[str]] = defaultdict(set)
    curr_scopes: dict[str, set[str]] = defaultdict(set)
    for mod, noun in _SCOPE_NOUN_RE.findall(p):
        cleaned = _NON_ENTITY_PREFIX_RE.sub("", mod).strip()
        if cleaned and cleaned not in _GENERIC_SCOPE_MODS:
            prev_scopes[noun].add(cleaned)
    for mod, noun in _SCOPE_NOUN_RE.findall(c):
        cleaned = _NON_ENTITY_PREFIX_RE.sub("", mod).strip()
        if cleaned and cleaned not in _GENERIC_SCOPE_MODS:
            curr_scopes[noun].add(cleaned)
    for noun in prev_scopes.keys() & curr_scopes.keys():
        if prev_scopes[noun].isdisjoint(curr_scopes[noun]):
            return True

    span = _longest_common_cjk_span(p, c)
    if len(span) >= 3:
        mod_p = _extract_leading_modifier(p, span)
        mod_c = _extract_leading_modifier(c, span)
        if mod_p and mod_c and mod_p != mod_c and not (set(mod_p) & set(mod_c)):
            return True
    return False


def detect_status_updates(
    ordered_keys: list[str],
    evidence: dict,
    *,
    displayed_bodies: dict[str, str] | None = None,
) -> set[str]:
    """Identify newer records that update/correct an earlier record on the same topic.

    Requires concrete chronological ordering evidence (timestamp or turn), an affirmative
    (non-negated) update cue, matching subject/scope, and genuine core content overlap
    after stripping announcement prefixes and boilerplate closing phrases.
    """
    updated_ids: set[str] = set()
    prior_records: list[tuple[str, str, set[str]]] = []
    for key in ordered_keys:
        body = displayed_bodies[key] if (displayed_bodies is not None and key in displayed_bodies) else evidence[key].body
        bgs = _content_bigrams(body)
        if prior_records and bgs and _has_affirmative_update_cue(body):
            curr_entry = evidence[key]
            for prev_key, prev_body, prev_bgs in prior_records:
                if prev_key == key or not prev_bgs:
                    continue
                if not _has_ordering_evidence(evidence[prev_key], curr_entry):
                    continue
                if _has_conflicting_scope(prev_body, body):
                    continue
                shared = bgs & prev_bgs
                union = bgs | prev_bgs
                jaccard = len(shared) / len(union) if union else 0.0
                if len(shared) >= 2 and (len(shared) >= 3 or jaccard >= 0.25):
                    updated_ids.add(key)
                    break
        prior_records.append((key, body, bgs))
    return updated_ids


def _chronological_key(entry):
    """Sort primarily by known absolute timestamp across mixed sources; turn breaks ties or orders undated records."""
    src = entry.source
    turn = src.get("turn")
    ft = entry.first_time
    if ft is not None:
        return (
            0,
            ft.timestamp(),
            turn is None,
            turn or 0,
            src["path"],
            src["start_line"],
            entry.chunk.id,
        )
    return (
        1,
        0.0,
        turn is None,
        turn or 0,
        src["path"],
        src["start_line"],
        entry.chunk.id,
    )


def select_neighbors(
    selected: list[str],
    evidence: dict,
    count_tokens_fn,
    *,
    neighbor_seeds: int = NEIGHBOR_SEEDS,
    max_per_source: int = MAX_NEIGHBORS_PER_SOURCE,
    max_tokens_per_source: int = MAX_NEIGHBOR_TOKENS_PER_SOURCE,
    max_total_tokens: int = MAX_TOTAL_NEIGHBOR_TOKENS,
):
    """Yield nearby sibling chunks with per-source count/token soft caps to prevent long-letter bloat."""
    local = defaultdict(list)
    for entry in evidence.values():
        section = entry.chunk.metadata.get("section_idx")
        if type(section) is int:
            local[(entry.source["path"], section)].append(entry)

    seen = set(selected)
    per_source_count: dict[str, int] = defaultdict(int)
    per_source_tokens: dict[str, int] = defaultdict(int)
    total_tokens = 0

    for key in selected[:neighbor_seeds]:
        anchor = evidence[key]
        path = anchor.source["path"]
        section = anchor.chunk.metadata.get("section_idx")
        if type(section) is not int:
            continue
        anchor_start = anchor.source["start_line"]
        anchor_end = anchor.source["end_line"]

        candidates = []
        for neighbor_sec in (section, section - 1, section + 1):
            for entry in local.get((path, neighbor_sec), ()):
                if entry.chunk.id in seen:
                    continue
                if entry.source["end_line"] < anchor_start:
                    line_dist = anchor_start - entry.source["end_line"]
                elif entry.source["start_line"] > anchor_end:
                    line_dist = entry.source["start_line"] - anchor_end
                else:
                    line_dist = 0
                candidates.append((abs(neighbor_sec - section), line_dist, entry.source["start_line"], entry.source["end_line"], entry.chunk.id, entry))

        candidates.sort(key=lambda item: item[:5])
        for _, _, _, _, cid, entry in candidates:
            if cid in seen:
                continue
            if per_source_count[path] >= max_per_source:
                break
            est_tokens = count_tokens_fn(entry.body) + 16
            if per_source_tokens[path] + est_tokens > max_tokens_per_source:
                continue
            if total_tokens + est_tokens > max_total_tokens:
                continue
            seen.add(cid)
            per_source_count[path] += 1
            per_source_tokens[path] += est_tokens
            total_tokens += est_tokens
            yield cid


def pack_l4_context(
    evidence: dict,
    selected: list[str],
    card: dict,
    scored: dict,
    format_score,
    count_tokens_fn,
    *,
    budget: int = DEFAULT_BUDGET,
    max_neighbors_per_source: int = MAX_NEIGHBORS_PER_SOURCE,
    max_neighbor_tokens_per_source: int = MAX_NEIGHBOR_TOKENS_PER_SOURCE,
    max_total_neighbor_tokens: int = MAX_TOTAL_NEIGHBOR_TOKENS,
    recent_max_turns: int = RECENT_MAX_TURNS,
    recent_max_tokens: int = RECENT_MAX_TOKENS,
    fallback_ids: list[str] | tuple[str, ...] | None = None,
    max_fallback_items: int = 4,
    tz_offset_minutes: int | None = None,
    query: str = "",
) -> tuple[str, dict, dict]:
    """Assemble L4 answer under strict token budget:
    1. 【相关记忆】 (chronological, inline relative-date notes, [后续更新·以此为准])
    2. 【最近对话】 (lightweight non-duplicate recent turns window)
    3. 【作答核对】 (after memories, avoiding premature closure)
    4. 【作答契约】 (general anti-fabrication contract)
    """
    primary_keys = [k for k in selected if k in evidence]
    primary_kind = "hit"
    if not primary_keys:
        if fallback_ids:
            primary_keys = [k for k in dict.fromkeys(fallback_ids) if k in evidence][:max(0, max_fallback_items)]
            primary_kind = "fallback"
        if not primary_keys:
            rb10_flag = rb10_pruner_enabled()
            v11_flag = v11_knapsack_enabled()
            empty_rb10 = {
                "enabled": rb10_flag,
                "triggered": False,
                "skipped_reason": "empty_candidates" if rb10_flag else "disabled",
                "long_assistants_seen": 0,
                "long_assistants_folded": 0,
                "saved_tokens": 0,
                "fallback_count": 0,
                "fallback_error": None,
            }
            empty_v11 = _make_v11_stats(
                enabled=v11_flag,
                gate_reason="empty_candidates" if v11_flag else "disabled",
            )
            return "", {
                "tokens": 0,
                "sections": [],
                "rb10_distill_bala": empty_rb10,
                "nextgen_v11": empty_v11,
                "runtime_trace": build_runtime_trace(
                    memory_tokens=0,
                    evicted_count=0,
                    rb10_stats=empty_rb10,
                    v11_stats=empty_v11,
                ),
            }, clear_card()

    contract_text = ANTI_FABRICATION_CONTRACT
    contract_reserve = count_tokens_fn(contract_text) + 4 if contract_text else 0

    rb10_active = rb10_pruner_enabled()
    _rb10_fold = None
    _has_budget_pressure = None
    _rb10_import_error: str | None = None
    if rb10_active:
        try:
            from .rb_v10_distill_bala import (
                fold_transcript_assistants as _rb10_fold,
                has_budget_pressure as _has_budget_pressure,
            )
        except Exception as exc:
            _rb10_fold = None
            _has_budget_pressure = None
            rb10_active = False
            _rb10_import_error = f"{type(exc).__name__}: {str(exc)[:160]}"

    def render_memory_item(item: dict, is_update: bool) -> str:
        entry = evidence[item["key"]]
        path = entry.source["path"]
        badge = " [后续更新·以此为准]" if is_update else ""
        header = f"========== {path}:{item['start']}-{item['end']} [{item['score_label']}]{badge} ==========\n"
        return header + item["body"]

    def build_answer(mem_items: list[dict], recent_items: list[dict], card_text: str, include_contract: bool) -> tuple[str, list[dict]]:
        ordered_mem = sorted(mem_items, key=lambda it: _chronological_key(evidence[it["key"]]))
        displayed_map = {it["key"]: it["body"] for it in ordered_mem}
        update_ids = detect_status_updates([it["key"] for it in ordered_mem], evidence, displayed_bodies=displayed_map)
        mem_blocks = [render_memory_item(it, it["key"] in update_ids) for it in ordered_mem]

        parts = []
        if mem_blocks:
            parts.append("【相关记忆】\n" + "\n\n".join(mem_blocks))
        if recent_items:
            recent_ordered = sorted(recent_items, key=lambda it: _chronological_key(evidence[it["key"]]))
            recent_blocks = [render_memory_item(it, False) for it in recent_ordered]
            parts.append("【最近对话】\n" + "\n\n".join(recent_blocks))
        if card_text:
            parts.append(card_text)
        if include_contract and mem_blocks and contract_text:
            parts.append(contract_text)

        sections = [
            dict(
                section=it["key"],
                source_id=it["key"],
                path=evidence[it["key"]].source["path"],
                start_line=it["start"],
                end_line=it["end"],
                kind=it["kind"],
                status=it["status"],
                updated=it["key"] in update_ids,
            )
            for it in ordered_mem
        ] + [
            dict(
                section=it["key"],
                source_id=it["key"],
                path=evidence[it["key"]].source["path"],
                start_line=it["start"],
                end_line=it["end"],
                kind="recent",
                status="packed",
            )
            for it in sorted(recent_items, key=lambda it: _chronological_key(evidence[it["key"]]))
        ]
        return "\n\n".join(parts), sections

    def _run_pack_pass(*, allow_fold: bool) -> tuple[str, list[dict], dict, int, int, dict]:
        admitted: list[dict] = []
        complete: set[str] = set()
        covered: set[tuple] = set()
        evicted_count = 0
        primary_evicted_count = 0
        pass_rb10 = {
            "enabled": rb10_active,
            "triggered": bool(allow_fold and rb10_active and _rb10_fold is not None),
            "skipped_reason": (
                None
                if allow_fold
                else (
                    "import_error"
                    if _rb10_import_error is not None
                    else ("no_budget_pressure" if rb10_active else "disabled")
                )
            ),
            "long_assistants_seen": 0,
            "long_assistants_folded": 0,
            "saved_tokens": 0,
            "fallback_count": 1 if _rb10_import_error is not None else 0,
            "fallback_error": _rb10_import_error,
        }

        def make_item(key: str, kind: str) -> dict | None:
            entry = evidence[key]
            src = entry.source
            path, start, end = src["path"], src["start_line"], src["end_line"]
            identity = (path, start, end, entry.body)
            if identity in covered:
                complete.add(key)
                return None
            score_label = format_score(scored[key].scores) if key in scored else "original"
            annotated, derived_dates = annotate_entry_body_with_dates(
                entry.body,
                entry.first_time,
                entry.last_time,
                tz_offset_minutes=tz_offset_minutes,
            )
            if allow_fold and _rb10_fold is not None and annotated:
                try:
                    folded_text, f_stats = _rb10_fold(
                        annotated,
                        question=query,
                        token_counter=count_tokens_fn,
                    )
                    if f_stats.long_assistants_seen > 0:
                        pass_rb10["long_assistants_seen"] += f_stats.long_assistants_seen
                        pass_rb10["long_assistants_folded"] += f_stats.long_assistants_folded
                        pass_rb10["saved_tokens"] += f_stats.saved_tokens
                        if f_stats.long_assistants_folded > 0:
                            annotated = folded_text
                except Exception as exc:
                    pass_rb10["fallback_count"] += 1
                    if pass_rb10["fallback_error"] is None:
                        pass_rb10["fallback_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
            return dict(
                key=key,
                kind=kind,
                status="packed",
                start=start,
                end=end,
                body=annotated,
                raw_body=entry.body,
                derived_dates=derived_dates,
                score_label=score_label,
                identity=identity,
            )

        # 1) Admit core hits (or explicit bounded fallback_ids) in ranked order, reserving space for contract.
        for key in primary_keys:
            item = make_item(key, primary_kind)
            if item is None:
                continue
            trial, _ = build_answer([*admitted, item], [], "", include_contract=True)
            if count_tokens_fn(trial) <= budget:
                admitted.append(item)
                complete.add(key)
                covered.add(item["identity"])
            else:
                evicted_count += 1
                primary_evicted_count += 1
                if not admitted:
                    # Oversized first block: retain literal prefix within budget (leaving room for contract if possible).
                    entry = evidence[key]
                    path, start, end = entry.source["path"], entry.source["start_line"], entry.source["end_line"]
                    target_budget = max(64, budget - contract_reserve - 16)
                    header = f"========== {path}:{start}-{end} [{item['score_label']}] ==========\n"
                    body_text = item["body"]
                    lo, hi = 0, len(body_text)
                    while lo < hi:
                        mid = (lo + hi + 1) // 2
                        if count_tokens_fn("【相关记忆】\n" + header + body_text[:mid]) <= target_budget:
                            lo = mid
                        else:
                            hi = mid - 1
                    excerpt = body_text[:lo]
                    stop = end if path.endswith(".jsonl") else min(end, start + excerpt.count("\n"))
                    if excerpt.strip():
                        partial = {**item, "end": stop, "body": excerpt, "status": "partial"}
                        trial_p, _ = build_answer([partial], [], "", include_contract=True)
                        if count_tokens_fn(trial_p) <= budget:
                            admitted.append(partial)
                        else:
                            trial_nc, _ = build_answer([partial], [], "", include_contract=False)
                            if count_tokens_fn(trial_nc) <= budget:
                                admitted.append(partial)

        # 2) Render evidence card (after hits, with structured event-bound computable-date avoid guard).
        has_date_hint = any(bool(it["derived_dates"]) for it in admitted)
        annotated_bodies = [it["body"] for it in admitted]
        card_text, clean_card = render_card(
            card, complete, has_computable_date=has_date_hint, annotated_bodies=annotated_bodies
        )
        if card_text:
            trial_c, _ = build_answer(admitted, [], card_text, include_contract=True)
            if count_tokens_fn(trial_c) > budget:
                evicted_count += 1
                card_text, clean_card = "", clear_card()

        # 3) Admit capped neighbor chunks without crowding out hits, card, or contract.
        for key in select_neighbors(
            selected,
            evidence,
            count_tokens_fn,
            max_per_source=max_neighbors_per_source,
            max_tokens_per_source=max_neighbor_tokens_per_source,
            max_total_tokens=max_total_neighbor_tokens,
        ):
            item = make_item(key, "neighbor")
            if item is None:
                continue
            trial_n, _ = build_answer([*admitted, item], [], card_text, include_contract=True)
            if count_tokens_fn(trial_n) <= budget:
                admitted.append(item)
                complete.add(key)
                covered.add(item["identity"])
            else:
                evicted_count += 1

        # 4) Lightweight non-duplicate recent turns window (only for normal hits, strictly within remaining budget).
        recent_items: list[dict] = []
        if admitted and primary_kind == "hit" and recent_max_turns > 0 and recent_max_tokens > 0:
            recent_candidates = [
                entry
                for cid, entry in evidence.items()
                if cid not in complete
                and (entry.source.get("turn") is not None or entry.first_time is not None)
                and (entry.source["path"], entry.source["start_line"], entry.source["end_line"], entry.body) not in covered
            ]
            recent_candidates.sort(key=_chronological_key, reverse=True)
            used_recent_tokens = 0
            for entry in recent_candidates:
                if len(recent_items) >= recent_max_turns:
                    break
                cid = entry.chunk.id
                item = make_item(cid, "recent")
                if item is None:
                    continue
                item_tokens = count_tokens_fn(item["body"]) + 16
                if used_recent_tokens + item_tokens > recent_max_tokens:
                    continue
                trial_r, _ = build_answer(admitted, [*recent_items, item], card_text, include_contract=True)
                if count_tokens_fn(trial_r) <= budget:
                    recent_items.append(item)
                    covered.add(item["identity"])
                    used_recent_tokens += item_tokens

        # 5) Final assembly + hard budget safeguard.
        include_contract = bool(admitted)
        answer, sections = build_answer(admitted, recent_items, card_text, include_contract=include_contract)
        while count_tokens_fn(answer) > budget and recent_items:
            evicted_count += 1
            recent_items.pop()
            answer, sections = build_answer(admitted, recent_items, card_text, include_contract=include_contract)
        while count_tokens_fn(answer) > budget and any(it["kind"] == "neighbor" for it in admitted):
            evicted_count += 1
            for idx in range(len(admitted) - 1, -1, -1):
                if admitted[idx]["kind"] == "neighbor":
                    admitted.pop(idx)
                    break
            answer, sections = build_answer(admitted, recent_items, card_text, include_contract=include_contract)
        if count_tokens_fn(answer) > budget and card_text:
            evicted_count += 1
            card_text, clean_card = "", clear_card()
            answer, sections = build_answer(admitted, recent_items, card_text, include_contract=include_contract)
        if count_tokens_fn(answer) > budget and include_contract:
            evicted_count += 1
            include_contract = False
            answer, sections = build_answer(admitted, recent_items, card_text, include_contract=False)

        final_toks = count_tokens_fn(answer)
        return answer, sections, clean_card, final_toks, evicted_count, primary_evicted_count, pass_rb10

    # Pass 1: Zero-perturbation verbatim pack.
    answer, sections, clean_card, final_toks, evicted_count, primary_evicted_count, rb10_stats = _run_pack_pass(
        allow_fold=False
    )
    pass1_evicted_count = evicted_count

    # Pass 2 (Budget-Pressure Gating): Trigger RB-10.1 long-assistant folding ONLY when
    # total tokens approach/exceed budget pressure threshold OR candidate evidence was evicted.
    if (
        rb10_active
        and _rb10_fold is not None
        and _has_budget_pressure is not None
        and _has_budget_pressure(
            estimated_total_tokens=final_toks,
            budget=budget,
            has_evicted_candidates=(evicted_count > 0),
        )
    ):
        answer, sections, clean_card, final_toks, evicted_count, primary_evicted_count, rb10_stats = _run_pack_pass(
            allow_fold=True
        )

    post_rb10_evicted_count = evicted_count
    v11_active = v11_knapsack_enabled()
    v11_stats = _make_v11_stats(
        enabled=v11_active,
        gate_reason="disabled" if not v11_active else "light_pressure_passthrough",
        pass1_evicted_count=pass1_evicted_count,
        post_rb10_evicted_count=post_rb10_evicted_count,
        tokens_before=final_toks,
    )
    if v11_active:
        try:
            from .nextgen_v11 import should_enable_knapsack_v2 as _v11_gate

            decision = _v11_gate(
                budget=budget,
                estimated_total_tokens=final_toks,
                has_evicted_candidates=(primary_evicted_count > 0),
                tight_headroom=max(0, budget - final_toks),
            )
            v11_stats["pressure_gated"] = bool(decision.trigger_knapsack)
            v11_stats["gate_reason"] = str(decision.reason)
        except Exception as exc:
            v11_stats["gate_reason"] = f"fallback:{type(exc).__name__}"
            v11_stats["fallback"] = True
            v11_stats["fallback_reason"] = f"{type(exc).__name__}: {str(exc)[:160]}"

        if v11_stats["pressure_gated"]:
            prev_answer = answer
            prev_sections = sections
            prev_clean_card = clean_card
            prev_tokens = final_toks
            prev_primary_ids = {
                s["source_id"]
                for s in prev_sections
                if s.get("kind") in ("hit", "fallback")
            }
            try:
                from .nextgen_v11 import dynamic_knapsack_allocator_v2 as _v11_knapsack_mod
                from .rb_v10_distill_bala.bala_packer import (
                    render_kept_spans as _render_kept_spans,
                    verify_substring_fidelity as _verify_substring_fidelity,
                )
                from .rb_v10_distill_bala.sentence_split import split_sentences as _split_sentences

                # Optional Stacked-GBDT sentence scorer (graceful stdlib fallback if weights missing).
                _v11_pruner = None
                _v11_extract_feats = None
                try:
                    from .rb_v10_distill_bala.features import extract_block_features as _v11_extract_feats
                    from .rb_v10_distill_bala.v2_guard import load_default_pruner as _load_v11_pruner

                    _v11_pruner = _load_v11_pruner()
                except Exception:
                    _v11_pruner = None
                    _v11_extract_feats = None

                # Build adaptive config matching caller budget (identical to defaults at budget=4500).
                short_limit = min(120, max(32, int(budget * 0.15))) if budget < 1200 else 120
                slot_cap_min = min(250, max(40, int(budget * 0.25))) if budget < 1200 else 250
                slot_cap_max = min(650, max(80, int(budget * 0.55))) if budget < 1200 else 650
                knapsack_cfg = _v11_knapsack_mod.DynamicBudgetConfigV2(
                    budget_tokens=budget,
                    short_assistant_limit=short_limit,
                    slot_cap_min=slot_cap_min,
                    slot_cap_max=slot_cap_max,
                )

                # Prepare full primary candidate pool (including candidates evicted in Pass 1/2).
                parsed_entries: list[dict] = []
                slots: list = []
                seen_identities: set[tuple] = set()
                next_tid = 0
                orig_slots_tokens = 0
                total_primary = len(primary_keys)

                for rank_idx, key in enumerate(primary_keys):
                    entry = evidence[key]
                    src = entry.source
                    path, start, end = src["path"], src["start_line"], src["end_line"]
                    identity = (path, start, end, entry.body)
                    if identity in seen_identities:
                        continue
                    seen_identities.add(identity)

                    score_label = format_score(scored[key].scores) if key in scored else "original"
                    annotated_raw, derived_dates = annotate_entry_body_with_dates(
                        entry.body,
                        entry.first_time,
                        entry.last_time,
                        tz_offset_minutes=tz_offset_minutes,
                    )
                    rank_score = _extract_numeric_rank_score(scored.get(key), rank_idx, total_primary)

                    parsed_tx = _parse_transcript_segments(annotated_raw)
                    has_assistant_block = bool(
                        parsed_tx is not None
                        and any(role == "assistant" and content for role, *_r, content, _tw in parsed_tx[1])
                    )

                    if has_assistant_block and parsed_tx is not None:
                        tx_prefix, tx_blocks = parsed_tx
                        block_tids: dict[int, int] = {}
                        for b_idx, (role, _hdr, _sep, _lws, content, _tws) in enumerate(tx_blocks):
                            if role != "assistant" or not content:
                                continue
                            tid = next_tid
                            next_tid += 1
                            block_tids[b_idx] = tid
                            orig_tok = int(count_tokens_fn(content))
                            orig_slots_tokens += orig_tok
                            spans = _split_sentences(content)
                            is_short = (orig_tok <= knapsack_cfg.short_assistant_limit) or (len(spans) <= 1)
                            if is_short:
                                sent_scores: list[float] = [1.0]
                                sent_tokens: list[int] = [max(1, orig_tok)]
                                slot_spans: list = []
                            else:
                                same_user = (
                                    tx_blocks[b_idx - 1][4]
                                    if (b_idx > 0 and tx_blocks[b_idx - 1][0] == "user")
                                    else ""
                                )
                                if _v11_pruner is not None and _v11_extract_feats is not None:
                                    try:
                                        feats = _v11_extract_feats(query, spans, same_turn_user=same_user)
                                        pred_scores, _ = _v11_pruner.predict_block(feats)
                                        sent_scores = [float(x) for x in pred_scores]
                                    except Exception:
                                        sent_scores = _fallback_sentence_scores(query, spans)
                                else:
                                    sent_scores = _fallback_sentence_scores(query, spans)
                                sent_tokens = [max(1, int(count_tokens_fn(sp.text))) for sp in spans]
                                slot_spans = spans
                            slots.append(
                                _v11_knapsack_mod.SlotCandidate(
                                    turn_id=tid,
                                    session_id=path,
                                    orig_text=content,
                                    orig_tokens=orig_tok,
                                    rank_score=rank_score,
                                    spans=slot_spans,
                                    scores=sent_scores,
                                    sent_tokens=sent_tokens,
                                    is_short=is_short,
                                )
                            )
                        parsed_entries.append(
                            {
                                "mode": "transcript",
                                "key": key,
                                "path": path,
                                "start": start,
                                "end": end,
                                "score_label": score_label,
                                "derived_dates": derived_dates,
                                "raw_body": entry.body,
                                "annotated_raw": annotated_raw,
                                "identity": identity,
                                "tx_prefix": tx_prefix,
                                "tx_blocks": tx_blocks,
                                "block_tids": block_tids,
                            }
                        )
                    else:
                        tid = next_tid
                        next_tid += 1
                        orig_tok = int(count_tokens_fn(annotated_raw))
                        orig_slots_tokens += orig_tok
                        spans = _split_sentences(annotated_raw)
                        is_short = (orig_tok <= knapsack_cfg.short_assistant_limit) or (len(spans) <= 1)
                        if is_short:
                            sent_scores = [1.0]
                            sent_tokens = [max(1, orig_tok)]
                            slot_spans = []
                        else:
                            if _v11_pruner is not None and _v11_extract_feats is not None:
                                try:
                                    feats = _v11_extract_feats(query, spans, same_turn_user="")
                                    pred_scores, _ = _v11_pruner.predict_block(feats)
                                    sent_scores = [float(x) for x in pred_scores]
                                except Exception:
                                    sent_scores = _fallback_sentence_scores(query, spans)
                            else:
                                sent_scores = _fallback_sentence_scores(query, spans)
                            sent_tokens = [max(1, int(count_tokens_fn(sp.text))) for sp in spans]
                            slot_spans = spans
                        slots.append(
                            _v11_knapsack_mod.SlotCandidate(
                                turn_id=tid,
                                session_id=path,
                                orig_text=annotated_raw,
                                orig_tokens=orig_tok,
                                rank_score=rank_score,
                                spans=slot_spans,
                                scores=sent_scores,
                                sent_tokens=sent_tokens,
                                is_short=is_short,
                            )
                        )
                        parsed_entries.append(
                            {
                                "mode": "note",
                                "key": key,
                                "path": path,
                                "start": start,
                                "end": end,
                                "score_label": score_label,
                                "derived_dates": derived_dates,
                                "raw_body": entry.body,
                                "annotated_raw": annotated_raw,
                                "identity": identity,
                                "tid": tid,
                            }
                        )

                # Determine protected transcript user-turn base vs available knapsack budget.
                protected_tx_keys: set[str] = set()
                fixed_base_tokens = contract_reserve + 16
                min_knapsack_floor = max(64, min(knapsack_cfg.b_asst_min, budget // 2))
                for pe in parsed_entries:
                    if pe["mode"] != "transcript":
                        continue
                    user_only_parts = [pe["tx_prefix"]]
                    for role, hdr, sep, lws, content, tws in pe["tx_blocks"]:
                        if role != "assistant":
                            user_only_parts.append(f"{hdr}{sep}{lws}{content}{tws}")
                    u_tok = int(count_tokens_fn("".join(user_only_parts))) + 24
                    if fixed_base_tokens + u_tok <= budget - min_knapsack_floor:
                        protected_tx_keys.add(pe["key"])
                        fixed_base_tokens += u_tok

                b_asst_avail = max(64, budget - fixed_base_tokens)

                def _rebuild_from_rendered(
                    rendered_by_tid: dict[int, str],
                ) -> tuple[list[dict], set[str], set[tuple], str, dict]:
                    rebuilt_items: list[dict] = []
                    rebuilt_complete: set[str] = set()
                    rebuilt_covered: set[tuple] = set()
                    for pe in parsed_entries:
                        key = pe["key"]
                        if pe["mode"] == "note":
                            tid = pe["tid"]
                            if tid not in rendered_by_tid:
                                continue
                            new_body = rendered_by_tid[tid]
                            if not new_body or not new_body.strip():
                                continue
                            is_full = new_body == pe["annotated_raw"]
                            rebuilt_items.append(
                                {
                                    "key": key,
                                    "kind": primary_kind,
                                    "status": "packed" if is_full else "partial",
                                    "start": pe["start"],
                                    "end": pe["end"],
                                    "body": new_body,
                                    "raw_body": pe["raw_body"],
                                    "derived_dates": pe["derived_dates"],
                                    "score_label": pe["score_label"],
                                    "identity": pe["identity"],
                                }
                            )
                            rebuilt_complete.add(key)
                            rebuilt_covered.add(pe["identity"])
                        else:
                            block_tids = pe["block_tids"]
                            any_asst_kept = any(
                                (tid in rendered_by_tid and bool(rendered_by_tid[tid].strip()))
                                for tid in block_tids.values()
                            )
                            if not any_asst_kept and key not in protected_tx_keys:
                                continue
                            out_parts = [pe["tx_prefix"]]
                            all_asst_unchanged = True
                            for b_idx, (role, hdr, sep, lws, content, tws) in enumerate(pe["tx_blocks"]):
                                if role != "assistant" or not content:
                                    out_parts.append(f"{hdr}{sep}{lws}{content}{tws}")
                                    continue
                                tid = block_tids.get(b_idx)
                                if tid is not None and tid in rendered_by_tid and rendered_by_tid[tid].strip():
                                    r_txt = rendered_by_tid[tid]
                                    if r_txt != content:
                                        all_asst_unchanged = False
                                    out_parts.append(f"{hdr}{sep}{lws}{r_txt}{tws}")
                                else:
                                    all_asst_unchanged = False
                            new_body = "".join(out_parts).strip()
                            if not new_body:
                                continue
                            rebuilt_items.append(
                                {
                                    "key": key,
                                    "kind": primary_kind,
                                    "status": "packed" if all_asst_unchanged else "partial",
                                    "start": pe["start"],
                                    "end": pe["end"],
                                    "body": new_body,
                                    "raw_body": pe["raw_body"],
                                    "derived_dates": pe["derived_dates"],
                                    "score_label": pe["score_label"],
                                    "identity": pe["identity"],
                                }
                            )
                            rebuilt_complete.add(key)
                            rebuilt_covered.add(pe["identity"])

                    has_date = any(bool(it["derived_dates"]) for it in rebuilt_items)
                    c_text, c_clean = render_card(
                        card,
                        rebuilt_complete,
                        has_computable_date=has_date,
                        annotated_bodies=[it["body"] for it in rebuilt_items],
                    )
                    if c_text:
                        trial_card, _ = build_answer(
                            rebuilt_items, [], c_text, include_contract=bool(rebuilt_items)
                        )
                        if count_tokens_fn(trial_card) > budget:
                            c_text, c_clean = "", clear_card()
                    return rebuilt_items, rebuilt_complete, rebuilt_covered, c_text, c_clean

                def _format_and_count(rendered_by_tid: dict[int, str]) -> tuple[str, int]:
                    items, _comp, _cov, c_text, _c_clean = _rebuild_from_rendered(rendered_by_tid)
                    ans_txt, _ = build_answer(items, [], c_text, include_contract=bool(items))
                    return ans_txt, int(count_tokens_fn(ans_txt))

                v11_stats["allocator_called"] = True
                knapsack_res = _v11_knapsack_mod.allocate_assistant_knapsack_v2(
                    slots=slots,
                    question=query,
                    b_asst_avail=b_asst_avail,
                    cfg=knapsack_cfg,
                    render_spans_fn=_render_kept_spans,
                    verify_fidelity_fn=_verify_substring_fidelity,
                    format_and_count_fn=_format_and_count,
                    target_base_budget=budget,
                    count_tokens=count_tokens_fn,
                )

                fidelity_failures = int(knapsack_res.get("fidelity_failures", 0))
                rendered_by_tid = knapsack_res.get("rendered_by_tid") or {}
                v11_stats["fidelity_failures"] = fidelity_failures
                v11_stats["repack_mode"] = str(knapsack_res.get("repack_mode", "dynamic_knapsack_v2"))
                v11_stats["kept_slots"] = len(knapsack_res.get("kept_a_tids") or [])
                v11_stats["zeroed_slots"] = len(knapsack_res.get("tier_b_zeroed_tids") or [])
                v11_stats["knapsack_selected_sents"] = int(knapsack_res.get("knapsack_selected_sents", 0))
                v11_stats["temporal_locked_sents"] = int(knapsack_res.get("temporal_locked_sents", 0))

                if fidelity_failures > 0:
                    v11_stats["fallback"] = True
                    v11_stats["fallback_reason"] = f"fidelity_failure:{fidelity_failures}"
                else:
                    k_admitted, k_complete, k_covered, k_card_text, k_clean_card = _rebuild_from_rendered(
                        rendered_by_tid
                    )
                    if not k_admitted:
                        v11_stats["fallback"] = True
                        v11_stats["fallback_reason"] = "empty_allocation"
                    else:
                        k_evicted = max(0, len(parsed_entries) - len(k_admitted))

                        # Admit capped neighbor chunks within remaining budget.
                        for n_key in select_neighbors(
                            selected,
                            evidence,
                            count_tokens_fn,
                            max_per_source=max_neighbors_per_source,
                            max_tokens_per_source=max_neighbor_tokens_per_source,
                            max_total_tokens=max_total_neighbor_tokens,
                        ):
                            n_entry = evidence[n_key]
                            n_src = n_entry.source
                            n_id = (n_src["path"], n_src["start_line"], n_src["end_line"], n_entry.body)
                            if n_id in k_covered:
                                k_complete.add(n_key)
                                continue
                            n_ann, n_dates = annotate_entry_body_with_dates(
                                n_entry.body,
                                n_entry.first_time,
                                n_entry.last_time,
                                tz_offset_minutes=tz_offset_minutes,
                            )
                            n_item = {
                                "key": n_key,
                                "kind": "neighbor",
                                "status": "packed",
                                "start": n_src["start_line"],
                                "end": n_src["end_line"],
                                "body": n_ann,
                                "raw_body": n_entry.body,
                                "derived_dates": n_dates,
                                "score_label": format_score(scored[n_key].scores) if n_key in scored else "original",
                                "identity": n_id,
                            }
                            trial_n, _ = build_answer(
                                [*k_admitted, n_item], [], k_card_text, include_contract=True
                            )
                            if count_tokens_fn(trial_n) <= budget:
                                k_admitted.append(n_item)
                                k_complete.add(n_key)
                                k_covered.add(n_id)
                            else:
                                k_evicted += 1

                        # Admit recent turns within remaining budget.
                        k_recent: list[dict] = []
                        if primary_kind == "hit" and recent_max_turns > 0 and recent_max_tokens > 0:
                            r_cands = [
                                ent
                                for cid, ent in evidence.items()
                                if cid not in k_complete
                                and (ent.source.get("turn") is not None or ent.first_time is not None)
                                and (
                                    ent.source["path"],
                                    ent.source["start_line"],
                                    ent.source["end_line"],
                                    ent.body,
                                )
                                not in k_covered
                            ]
                            r_cands.sort(key=_chronological_key, reverse=True)
                            used_r_toks = 0
                            for r_ent in r_cands:
                                if len(k_recent) >= recent_max_turns:
                                    break
                                r_cid = r_ent.chunk.id
                                r_src = r_ent.source
                                r_id = (r_src["path"], r_src["start_line"], r_src["end_line"], r_ent.body)
                                r_ann, r_dates = annotate_entry_body_with_dates(
                                    r_ent.body,
                                    r_ent.first_time,
                                    r_ent.last_time,
                                    tz_offset_minutes=tz_offset_minutes,
                                )
                                r_item = {
                                    "key": r_cid,
                                    "kind": "recent",
                                    "status": "packed",
                                    "start": r_src["start_line"],
                                    "end": r_src["end_line"],
                                    "body": r_ann,
                                    "raw_body": r_ent.body,
                                    "derived_dates": r_dates,
                                    "score_label": format_score(scored[r_cid].scores) if r_cid in scored else "original",
                                    "identity": r_id,
                                }
                                r_toks = count_tokens_fn(r_item["body"]) + 16
                                if used_r_toks + r_toks > recent_max_tokens:
                                    continue
                                trial_r, _ = build_answer(
                                    k_admitted, [*k_recent, r_item], k_card_text, include_contract=True
                                )
                                if count_tokens_fn(trial_r) <= budget:
                                    k_recent.append(r_item)
                                    k_covered.add(r_id)
                                    used_r_toks += r_toks

                        # Final assembly + strict hard budget safeguard (never exceed `budget`).
                        k_include_contract = bool(k_admitted)
                        new_answer, new_sections = build_answer(
                            k_admitted, k_recent, k_card_text, include_contract=k_include_contract
                        )
                        while count_tokens_fn(new_answer) > budget and k_recent:
                            k_evicted += 1
                            k_recent.pop()
                            new_answer, new_sections = build_answer(
                                k_admitted, k_recent, k_card_text, include_contract=k_include_contract
                            )
                        while count_tokens_fn(new_answer) > budget and any(
                            it["kind"] == "neighbor" for it in k_admitted
                        ):
                            k_evicted += 1
                            for idx in range(len(k_admitted) - 1, -1, -1):
                                if k_admitted[idx]["kind"] == "neighbor":
                                    k_admitted.pop(idx)
                                    break
                            new_answer, new_sections = build_answer(
                                k_admitted, k_recent, k_card_text, include_contract=k_include_contract
                            )
                        if count_tokens_fn(new_answer) > budget and k_card_text:
                            k_evicted += 1
                            k_card_text, k_clean_card = "", clear_card()
                            new_answer, new_sections = build_answer(
                                k_admitted, k_recent, k_card_text, include_contract=k_include_contract
                            )
                        if count_tokens_fn(new_answer) > budget and k_include_contract:
                            k_evicted += 1
                            k_include_contract = False
                            new_answer, new_sections = build_answer(
                                k_admitted, k_recent, k_card_text, include_contract=False
                            )
                        while count_tokens_fn(new_answer) > budget and len(k_admitted) > 1:
                            k_evicted += 1
                            k_admitted.pop()
                            new_answer, new_sections = build_answer(
                                k_admitted, k_recent, k_card_text, include_contract=k_include_contract
                            )

                        new_tokens = int(count_tokens_fn(new_answer))
                        if new_answer and new_tokens <= budget:
                            answer = new_answer
                            sections = new_sections
                            clean_card = k_clean_card
                            final_toks = new_tokens
                            evicted_count = k_evicted

                            new_primary_ids = {
                                s["source_id"]
                                for s in new_sections
                                if s.get("kind") in ("hit", "fallback")
                            }
                            asst_new_tok = int(knapsack_res.get("asst_new_tokens", 0))
                            v11_stats["allocator_adopted"] = True
                            v11_stats["allocated_changed"] = bool(new_answer != prev_answer)
                            v11_stats["tokens_after"] = new_tokens
                            v11_stats["saved_tokens"] = int(prev_tokens - new_tokens)
                            v11_stats["compressed_orig_saved_tokens"] = max(0, orig_slots_tokens - asst_new_tok)
                            v11_stats["recovered_blocks"] = len(new_primary_ids - prev_primary_ids)
                            v11_stats["reallocated_blocks"] = len(new_primary_ids)
                        else:
                            answer = prev_answer
                            sections = prev_sections
                            clean_card = prev_clean_card
                            final_toks = prev_tokens
                            v11_stats["fallback"] = True
                            v11_stats["fallback_reason"] = (
                                "budget_exceeded" if new_tokens > budget else "empty_answer"
                            )
            except Exception as exc:
                answer = prev_answer
                sections = prev_sections
                clean_card = prev_clean_card
                final_toks = prev_tokens
                v11_stats["fallback"] = True
                v11_stats["fallback_reason"] = f"{type(exc).__name__}: {str(exc)[:160]}"

    return answer, {
        "tokens": final_toks,
        "sections": sections,
        "rb10_distill_bala": rb10_stats,
        "nextgen_v11": v11_stats,
        "runtime_trace": build_runtime_trace(
            memory_tokens=final_toks,
            evicted_count=evicted_count,
            rb10_stats=rb10_stats,
            v11_stats=v11_stats,
        ),
    }, clean_card
