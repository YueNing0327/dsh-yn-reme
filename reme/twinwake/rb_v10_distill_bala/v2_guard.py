"""RB-10.1 (`v2_guard`) Pure-CPU 2-Stage Stacked-GBDT + Bala Long-Assistant Folding & Structural Guardrails.

Properties:
- 0 query-time LLM calls, 0 external ML framework dependencies (pure Python stdlib + 38.12 KB JSON weights).
- 100% exact substring fidelity (RAAP-v1): every kept segment is sliced verbatim from the original text.
- User turns, short assistant turns (<= 120 tokens), evidence cards, and anti-fabrication contracts are 100% untouched.
- Temporal anchor sentences (+/-1 sentence window), first/last boundaries, and short-next-reply tails are hard-locked.
- Pure structural `v2_guard` rules (zero dataset/category/rubric peeking).
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from typing import Callable, Sequence

from .bala_packer import PackResult, bala_pack, verify_substring_fidelity
from .features import extract_block_features, has_time_anchor
from .json_tree import PureJsonStackedGBDT
from .sentence_split import count_tokens_approx, split_sentences

DEFAULT_WEIGHTS_PATH = Path(__file__).resolve().parent / "weights" / "student_pruner_stacked_gbdt.json"
DEFAULT_SHORT_ASSISTANT_LIMIT = 120
DEFAULT_TARGET_RATIO = 0.62
MEMANCHOR_TARGET_RATIO = 0.50
ORIG_MEMCELL_MIN_HEADROOM = 85
DEFAULT_PRESSURE_THRESHOLD = 3800
MAPREDUCE_HEADER_PREFIX = "[Cross-Period Thematic Fact Timeline"

# Temporal cue detector aligned with raap_v1 (relative + absolute dates/times/durations)
_TEMPORAL_CUE_RE = re.compile(
    r"(?:\b\d{4}-\d{1,2}-\d{1,2}\b"
    r"|\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:,?\s+\d{4})?\b"
    r"|\b\d{1,2}:\d{2}(?:\s*(?:am|pm))?\b"
    r"|\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|yesterday|tomorrow|next\s+week|last\s+week|last\s+month|next\s+month|deadline|due\s+date)\b"
    r"|\d{4}年\d{1,2}月(?:\d{1,2}[日号])?|\d{1,2}月\d{1,2}[日号]"
    r"|(?:昨天|昨日|昨晚|前天|大前天|明天|明日|后天|大后天|本周|上周|下周|下个月|上个月|本月初|本月底|下月初|下月底|截止|到期|改期|改为|改成|推迟|延后|提前到))",
    re.IGNORECASE,
)

# Short user reply patterns whose referent may live in the preceding assistant tail
_SHORT_USER_REPLY_RE = re.compile(
    r"^(?:yes|yeah|yep|ok|okay|sure|sounds good|go ahead|do it|that one|the first|the second|the last|"
    r"option\s*[a-z0-9]|#[0-9]+|好的|好|行|可以|同意|就这个|第一个|第二个|最后一个|按你说的|照办)[.!。！?\s]*$",
    re.IGNORECASE,
)

# Role-header matcher for multi-turn ReMe transcripts: `[user @ ISO]`, `[assistant @ ISO]`, `[assistant]`
_TRANSCRIPT_ROLE_RE = re.compile(
    r"(?m)^(?P<header>\[(?P<role>user|assistant|system)(?:\s*@\s*[^\]]+)?\])(?P<sep>[ \t]*)"
)


@dataclass(frozen=True)
class RB10GuardPolicy:
    target_ratio: float
    allow_memcell: bool
    is_mapreduce: bool
    is_tight_no_macro: bool
    is_memanchor: bool


@dataclass(frozen=True)
class FoldStats:
    long_assistants_seen: int = 0
    long_assistants_folded: int = 0
    orig_tokens: int = 0
    new_tokens: int = 0
    saved_tokens: int = 0


def has_budget_pressure(
    *,
    estimated_total_tokens: int,
    budget: int = 4500,
    has_evicted_candidates: bool = False,
    pressure_threshold: int | None = None,
) -> bool:
    """Universal budget-pressure gate (zero benchmark/category peeking).

    Returns True only when total context approaches/exceeds the pressure threshold
    or when candidate evidence (hits, neighbors, or evidence card) was evicted/truncated
    due to budget scarcity. When the packet fits comfortably within budget with no
    evicted evidence, folding is skipped to preserve verbatim assistant details.
    """
    if has_evicted_candidates:
        return True
    thresh = (
        int(pressure_threshold)
        if pressure_threshold is not None
        else min(DEFAULT_PRESSURE_THRESHOLD, int(budget * 0.85))
    )
    return int(estimated_total_tokens) > thresh


def select_v2_guard_policy(
    *,
    is_memanchor: bool = False,
    is_mapreduce: bool = False,
    orig_headroom: int = 500,
    min_memcell_headroom: int = ORIG_MEMCELL_MIN_HEADROOM,
) -> RB10GuardPolicy:
    """Pure structural `v2_guard` policy (zero category/rubric/order peeking)."""
    is_tight_no_macro = (not is_memanchor) and (orig_headroom < min_memcell_headroom)
    target_ratio = MEMANCHOR_TARGET_RATIO if is_memanchor else DEFAULT_TARGET_RATIO
    allow_memcell = (not is_mapreduce) and (not is_tight_no_macro)
    return RB10GuardPolicy(
        target_ratio=target_ratio,
        allow_memcell=allow_memcell,
        is_mapreduce=is_mapreduce,
        is_tight_no_macro=is_tight_no_macro,
        is_memanchor=is_memanchor,
    )


def is_temporal_anchor_sentence(text: str) -> bool:
    return bool(has_time_anchor(text) or _TEMPORAL_CUE_RE.search(text))


def is_short_user_reply(text: str | None) -> bool:
    if not text:
        return False
    s = text.strip()
    if not s:
        return False
    if len(s) <= 24 and _SHORT_USER_REPLY_RE.match(s):
        return True
    return len(s.split()) <= 5 and len(s) <= 32


@lru_cache(maxsize=4)
def load_default_pruner(weights_path: str | Path | None = None) -> PureJsonStackedGBDT:
    path = Path(weights_path) if weights_path is not None else DEFAULT_WEIGHTS_PATH
    return PureJsonStackedGBDT.load(path)


def fold_long_assistant_text(
    body: str,
    *,
    question: str = "",
    same_turn_user: str = "",
    next_user_text: str | None = None,
    target_ratio: float = DEFAULT_TARGET_RATIO,
    short_limit: int = DEFAULT_SHORT_ASSISTANT_LIMIT,
    token_counter: Callable[[str], int] = count_tokens_approx,
    model: PureJsonStackedGBDT | None = None,
) -> tuple[str, bool, int, int]:
    """Fold a single long assistant text with 100% RAAP-v1 exact substring fidelity.

    Returns (output_text, was_folded, orig_tokens, new_tokens).
    Never raises on malformed input: falls back cleanly to verbatim original `body`.
    """
    if not body or not body.strip():
        return body, False, 0, 0
    try:
        orig_tok = int(token_counter(body))
        if orig_tok <= short_limit:
            return body, False, orig_tok, orig_tok
        spans = split_sentences(body)
        n_s = len(spans)
        if n_s <= 3:
            return body, False, orig_tok, orig_tok

        hard_anchors: set[int] = {0, n_s - 1}
        if is_short_user_reply(next_user_text) and n_s >= 2:
            hard_anchors.add(n_s - 2)
            hard_anchors.add(n_s - 1)

        temporal_idxs: list[int] = []
        for sp in spans:
            if is_temporal_anchor_sentence(sp.text):
                temporal_idxs.append(sp.idx)
                hard_anchors.add(sp.idx)
                if sp.idx - 1 >= 0:
                    hard_anchors.add(sp.idx - 1)
                if sp.idx + 1 < n_s:
                    hard_anchors.add(sp.idx + 1)

        pruner = model if model is not None else load_default_pruner()
        feats = extract_block_features(question, spans, same_turn_user=same_turn_user)
        scores, _ = pruner.predict_block(feats)
        target_budget = max(short_limit, int(orig_tok * target_ratio))

        pack_res: PackResult = bala_pack(
            body,
            scores,
            target_budget,
            spans=spans,
            hard_anchor_indices=sorted(hard_anchors),
            lock_boundaries=True,
            lock_time_anchors=True,
            bridge_single_gaps=True,
            novelty_weight=0.25,
            cost_exponent=0.7,
            token_counter=token_counter,
        )

        min_save = max(25, int(orig_tok * 0.15))
        if not pack_res.pruned or (orig_tok - pack_res.new_tokens) < min_save:
            return body, False, orig_tok, orig_tok
        if not pack_res.fidelity_ok or not verify_substring_fidelity(body, pack_res.segments):
            return body, False, orig_tok, orig_tok
        if any(ti not in pack_res.kept_indices for ti in temporal_idxs):
            return body, False, orig_tok, orig_tok
        if pack_res.new_tokens > target_budget:
            return body, False, orig_tok, orig_tok
        return pack_res.text, True, orig_tok, pack_res.new_tokens
    except Exception:
        tok = int(token_counter(body)) if body else 0
        return body, False, tok, tok


def fold_transcript_assistants(
    transcript_body: str,
    *,
    question: str = "",
    target_ratio: float = DEFAULT_TARGET_RATIO,
    short_limit: int = DEFAULT_SHORT_ASSISTANT_LIMIT,
    token_counter: Callable[[str], int] = count_tokens_approx,
    model: PureJsonStackedGBDT | None = None,
) -> tuple[str, FoldStats]:
    """Fold only `[assistant ...]` turns (> short_limit tokens) inside a multi-turn ReMe transcript.

    Guarantees:
    - `[user ...]` and `[system ...]` turns are 100% byte-for-byte untouched.
    - Non-transcript notes (no role headers) are 100% untouched.
    - Every folded assistant turn satisfies 100% exact substring fidelity.
    """
    if not transcript_body:
        return transcript_body, FoldStats()
    matches = list(_TRANSCRIPT_ROLE_RE.finditer(transcript_body))
    if not matches:
        return transcript_body, FoldStats()

    blocks: list[tuple[str, str, str, str, str, str]] = []
    # Each block: (role, header, sep, lead_ws, content, trail_ws)
    prefix = transcript_body[: matches[0].start()]
    for idx, m in enumerate(matches):
        role = m.group("role")
        header = m.group("header")
        sep = m.group("sep")
        body_start = m.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(transcript_body)
        raw_seg = transcript_body[body_start:body_end]
        lead_len = len(raw_seg) - len(raw_seg.lstrip())
        trail_len = len(raw_seg) - len(raw_seg.rstrip())
        lead_ws = raw_seg[:lead_len]
        trail_ws = raw_seg[len(raw_seg) - trail_len :] if trail_len > 0 else ""
        content = raw_seg.strip()
        blocks.append((role, header, sep, lead_ws, content, trail_ws))

    out_parts: list[str] = [prefix]
    seen = 0
    folded = 0
    orig_total = 0
    new_total = 0

    for i, (role, header, sep, lead_ws, content, trail_ws) in enumerate(blocks):
        if role != "assistant" or not content:
            out_parts.append(f"{header}{sep}{lead_ws}{content}{trail_ws}")
            continue

        orig_tok = int(token_counter(content))
        orig_total += orig_tok
        if orig_tok <= short_limit:
            new_total += orig_tok
            out_parts.append(f"{header}{sep}{lead_ws}{content}{trail_ws}")
            continue

        seen += 1
        same_user = blocks[i - 1][4] if (i > 0 and blocks[i - 1][0] == "user") else ""
        next_user = blocks[i + 1][4] if (i + 1 < len(blocks) and blocks[i + 1][0] == "user") else None

        new_content, did_fold, _ot, nt = fold_long_assistant_text(
            content,
            question=question,
            same_turn_user=same_user,
            next_user_text=next_user,
            target_ratio=target_ratio,
            short_limit=short_limit,
            token_counter=token_counter,
            model=model,
        )
        if did_fold:
            folded += 1
            new_total += nt
            out_parts.append(f"{header}{sep}{lead_ws}{new_content}{trail_ws}")
        else:
            new_total += orig_tok
            out_parts.append(f"{header}{sep}{lead_ws}{content}{trail_ws}")

    return "".join(out_parts), FoldStats(
        long_assistants_seen=seen,
        long_assistants_folded=folded,
        orig_tokens=orig_total,
        new_tokens=new_total,
        saved_tokens=max(0, orig_total - new_total),
    )
