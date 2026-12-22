#!/usr/bin/env python3
"""Trigger Overlay V3 Clean: 5KB Body-Only Gatekeeper + WAIT Terminal Isolation +
ACTIONABLE Clock Filter + Dynamic Non-Terminal Auditor + Default-OFF VBA/CIR Gates.

Implements:
  - 🟢 Default-ON:
      * 5KB Body-Only Gatekeeper (`strip_metadata_headers`, `score_gatekeeper_5kb_body_only`,
        no `due_iso` fabrication from `parsed_list[0]`)
      * WAIT / PENDING / EXPIRED / CONFLICT terminal isolation (never enters `tainted_turn_ids`)
      * ACTIONABLE clock track filter (`query_clock_track`)
      * Dynamic non-terminal suppression auditor (`audit_chunk_suppression_decisions`,
        zero hardcoded constants, fault-injection testable)
  - 🟡 Default-OFF Experimental:
      * Read-side VBA post-open counter-evidence gate (`evaluate_vba_counter_evidence_gate`,
        `enable_trigger_vba_gate=False`, closes M5-P1-11 by rejecting missing/unparseable `known_at`)
      * Calendar Interval Resolution (`enable_trigger_cir=False`)
  - 🔴 Locked-Disabled:
      * `enable_resident_active_ledger=False`
      * `enable_prior_based_extraction=False`

100% pure Python stdlib, deterministic, zero network calls.
"""
from __future__ import annotations

from bisect import bisect_right, insort
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

ENGINE_VERSION = "trigger-overlay-v3.2-baseline-m6-hardened"
DEFAULT_LEAD_MINUTES = 60
DEFAULT_GRACE_MINUTES = 30
DEFAULT_GATEKEEPER_MODEL_PATH = Path(__file__).resolve().parents[1] / "weights" / "state_change_gatekeeper.json"
DEFAULT_GATEKEEPER_THRESHOLD = 0.55

_METADATA_HEADER_PATTERNS = (
    re.compile(
        r"^\s*\[\s*(?:user|assistant|system|human|ai)\s*@\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}"
        r"(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\s*\]\s*(?:\r?\n)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:user|assistant|system|human|ai)\s*\[\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}"
        r"(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\s*\]\s*[:：]\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*\[\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}"
        r"(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\s*\]\s*(?:[:：-]\s*)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:#{1,6}\s*|timestamp\s*[:：]\s*)\d{4}[-/]\d{1,2}[-/]\d{1,2}"
        r"(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?[^\n]*\r?\n",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:\[\s*(?:user|assistant|system)\s*\]\s*(?:\r?\n)?|(?:user|assistant|system)\s*[:：]\s*)",
        re.IGNORECASE,
    ),
)

_RE_BODY_TIME_CUE = re.compile(
    r"(?:\d{1,2}\s*[:：]\s*\d{2}|\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}月\d{1,2}[日号])"
    r"|\b(?:\d{1,2}\s*(?:am|pm)|today|tonight|tomorrow|next\s+week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)

_RE_COMMITMENT_CUE = re.compile(
    r"(?:提醒我|别忘了|记得|取消|完成|截止|预约|待办|不要再|暂停|改到)"
    r"|\b(?:remind\s+me|don't\s+forget|deadline|schedule|appointment|cancel(?:ed|led)?|completed|resolved|fixed|avoid|suspend|postpone)\b",
    re.IGNORECASE,
)


def strip_metadata_headers(text: str) -> Tuple[str, bool]:
    """Strip leading system metadata timestamp headers (5KB Body-Only Gatekeeper guardrail)."""
    if not text:
        return "", False
    cur = text
    stripped_any = False
    for _ in range(4):
        changed = False
        for pat in _METADATA_HEADER_PATTERNS:
            m = pat.match(cur)
            if m:
                cur = cur[m.end() :]
                stripped_any = True
                changed = True
                break
        if not changed:
            break
    return cur.strip(), stripped_any


def _sigmoid(z: float) -> float:
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


# --- Real 26-Feature Bilingual (ZH + EN) GBDT Gatekeeper (ported from exp_proactive_index, M6-P0-02) ---

_GK_RE_ZH_CHAR = re.compile(r"[\u4e00-\u9fff]")
_GK_RE_WORD = re.compile(r"[a-zA-Z0-9_']+|[\u4e00-\u9fff]")
_GK_RE_DIGIT = re.compile(r"\d")
_GK_RE_CLAUSE_SEP = re.compile(r"[,，;；。!！?？\n]")

_GK_RE_FIRST_PERSON = re.compile(
    r"(?:我|咱们|我们|自己|本人)|\b(?:i|i'm|i'll|i've|i'd|my|mine|me|we|we're|we'll|our)\b",
    re.IGNORECASE,
)

_GK_RE_COMMITMENT_MODAL = re.compile(
    r"(?:提醒我|别忘了|记得|帮我记|记住|打算|计划|准备|要去|需要|得去|必须|安排|预约|定在|约了|约在|待办)"
    r"|\b(?:remind\s+me|don't\s+forget|remember\s+to|note\s+that|need\s+to|have\s+to|must|plan\s+to|going\s+to|gonna|schedule|book|booked|appointment|deadline|todo|to-do|due|promise|commit)\b",
    re.IGNORECASE,
)

_GK_RE_ABS_TIME = re.compile(
    r"(?:\d{1,2}\s*[:：]\s*\d{2}|\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}月\d{1,2}[日号]|(?:周|星期|礼拜)[一二三四五六日天])"
    r"|\b(?:\d{1,2}\s*(?:am|pm)|monday|tuesday|wednesday|thursday|friday|saturday|sunday|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
    re.IGNORECASE,
)

_GK_RE_REL_TIME = re.compile(
    r"(?:今天|明天|后天|今晚|明早|明晚|本周|这周|这两周|下周|下个月|上个月|刚才|刚刚|稍后|一会儿|过几天|\d+\s*(?:分钟|小时|天|周|星期|个月)(?:后|内|前|里)|直到|之前|截止|期间|最近|近期)"
    r"|\b(?:today|tonight|tomorrow|yesterday|this\s+week|next\s+week|last\s+week|next\s+month|last\s+month|for\s+(?:the\s+next\s+)?\d+\s+(?:days?|weeks?|hours?|months?)|in\s+\d+\s+(?:mins?|minutes?|hours?|days?|weeks?)|by\s+(?:tomorrow|tonight|friday|monday|eod)|until|before|recently|lately|for\s+now)\b",
    re.IGNORECASE,
)

_GK_RE_OP_CONSTRAINT = re.compile(
    r"(?:先别|不要再|别再|别给我|不能吃|不能喝|不能|禁止|严禁|避开|避免|暂时|临时|暂停|停掉|冻结|上限|不超过|最多|至少|只看|只选|控制|忌口|别推荐|别提醒)"
    r"|\b(?:don't|do\s+not|avoid|stop\s+recommending|no\s+more|cannot|can't|forbid|prohibit|temporarily|temporary|pause|suspend|freeze|frozen|cap|budget\s+cap|limit|at\s+most|no\s+longer|stay\s+away\s+from|hold\s+off)\b",
    re.IGNORECASE,
)

_GK_RE_OP_SUPERSEDE = re.compile(
    r"(?:其实|说错了|记错了|搞错了|改一下|改为|改成|改到|改期|换成|换到|搬到|搬去|更新为|更新成|提高到|降到|调整为|调整到|不再住|现在住|现在在|不是.*而是|推迟到|提前到)"
    r"|\b(?:actually|correction|wrong\s+earlier|misspoke|changed?\s+to|switch(?:ed)?\s+to|moved?\s+to|updated?\s+to|raised?\s+to|lowered?\s+to|rescheduled?|postponed?|instead\s+of|rather\s+than|now\s+live|now\s+based)\b",
    re.IGNORECASE,
)

_GK_RE_OP_REVOKE_CANCEL = re.compile(
    r"(?:取消|撤销|作废|不算了|不用了|不需要了|不去了|不买了|不做了|放弃|删掉|移除|免了|算了吧|别管了|别再用了|停用)"
    r"|\b(?:cancel(?:led|ed)?|revoke(?:d)?|call\s+off|called\s+off|never\s+mind|forget\s+(?:it|about)|drop\s+(?:it|the)|scratch\s+that|no\s+longer\s+need|don't\s+need|not\s+going|abort(?:ed)?|discard)\b",
    re.IGNORECASE,
)

_GK_RE_OP_COMPLETE_RESOLVE = re.compile(
    r"(?:完成了|做完了|搞定了|提交了|发完了|买好了|买完了|办好了|处理好了|已经好了|痊愈|康复|恢复了|不疼了|解决了|解除了|解冻|修好了|清完了|结束了|已关闭|已经打过|已经交了|通过了)"
    r"|\b(?:done|finished|completed|submitted|paid|bought|booked\s+it|already\s+did|already\s+sent|already\s+filed|resolved|recovered|healed|all\s+better|back\s+to\s+normal|fixed|lifted|cleared|closed|passed|no\s+longer\s+hurts)\b",
    re.IGNORECASE,
)

_GK_RE_OP_RISK_ALERT = re.compile(
    r"(?:受伤|过敏|生病|发烧|胃不舒服|不舒服|疼|痛|骨折|拉伤|故障|宕机|告警|爆满|风险|警告|超标|缺货|延期|紧张)"
    r"|\b(?:injured|injury|allergic|allergy|sick|fever|stomach\s+hurts|hurts|pain|sprained|outage|alert|warning|risk|disk\s+full|critical|broken|down|failing)\b",
    re.IGNORECASE,
)

_GK_RE_NEGATION = re.compile(
    r"(?:不|没|没有|别|无|非|勿)|\b(?:not|no|never|don't|doesn't|didn't|can't|cannot|won't|wouldn't|shouldn't)\b",
    re.IGNORECASE,
)

_GK_RE_CONTRAST_SHIFT = re.compile(
    r"(?:不过|但是|但|现在|已经|从今天起|从现在起|以后|之前|以前|原来|原本|最近)"
    r"|\b(?:but|however|now|already|from\s+now\s+on|anymore|previously|used\s+to|earlier|before)\b",
    re.IGNORECASE,
)

_GK_RE_IMPERATIVE_ASSISTANT = re.compile(
    r"(?:提醒我|帮我记|帮我定|记住|记下来|别给我|别提醒|以后.*(?:用|别|要)|请把.*(?:改|取消|删))"
    r"|\b(?:remind\s+me|remember\s+that|please\s+note|keep\s+in\s+mind|don't\s+recommend|stop\s+reminding|from\s+now\s+on\s+please|update\s+my)\b",
    re.IGNORECASE,
)

_GK_RE_QA_SEEKING = re.compile(
    r"(?:是什么|为什么|怎么|如何|多少|哪个|哪些|谁是|能不能介绍|介绍一下|解释一下|告诉我|区别是什么|原理|推荐一下|有什么推荐|怎么样|吗[?？]?$)"
    r"|\b(?:what\s+is|what\s+are|what's|why\s+does|why\s+is|how\s+do|how\s+does|how\s+to|how\s+many|how\s+much|who\s+is|where\s+is|when\s+was|can\s+you\s+explain|tell\s+me\s+about|explain|difference\s+between|recommend\s+me|any\s+recommendations)\b",
    re.IGNORECASE,
)

_GK_RE_PURE_INTERROGATIVE_START = re.compile(
    r"^\s*(?:请问|为什么|怎么|如何|什么是|谁|哪|能否|可以.*吗|what|why|how|who|where|when|which|is\s+there|are\s+there|can\s+you|could\s+you|do\s+you\s+know|does\s+anyone)\b",
    re.IGNORECASE,
)

GATEKEEPER_FEATURE_NAMES: Tuple[str, ...] = (
    "char_len_log",
    "word_count_log",
    "has_question_mark",
    "ends_with_question",
    "is_pure_interrogative_start",
    "clause_count",
    "has_digits",
    "digit_ratio",
    "zh_char_ratio",
    "first_person_count",
    "commitment_modal_count",
    "abs_time_count",
    "rel_time_count",
    "op_constraint_count",
    "op_supersede_count",
    "op_revoke_cancel_count",
    "op_complete_resolve_count",
    "op_risk_alert_count",
    "negation_count",
    "contrast_shift_count",
    "imperative_assistant_count",
    "qa_seeking_count",
    "total_state_op_hits",
    "has_time_and_first_person",
    "has_op_and_first_person",
    "qa_without_state_op",
)


def extract_gatekeeper_features(text: str) -> List[float]:
    """Extract 26 generic bilingual structural/POS-class features in pure Python."""
    s = (text or "").strip()
    char_len = len(s)
    words = _GK_RE_WORD.findall(s)
    word_count = len(words)
    digits = len(_GK_RE_DIGIT.findall(s))
    zh_chars = len(_GK_RE_ZH_CHAR.findall(s))

    has_q = 1.0 if ("?" in s or "？" in s) else 0.0
    ends_q = 1.0 if (s.endswith("?") or s.endswith("？")) else 0.0
    interrog_start = 1.0 if _GK_RE_PURE_INTERROGATIVE_START.search(s) else 0.0
    clauses = float(len(_GK_RE_CLAUSE_SEP.findall(s)) + 1)

    fp = float(len(_GK_RE_FIRST_PERSON.findall(s)))
    commit = float(len(_GK_RE_COMMITMENT_MODAL.findall(s)))
    abs_t = float(len(_GK_RE_ABS_TIME.findall(s)))
    rel_t = float(len(_GK_RE_REL_TIME.findall(s)))
    op_con = float(len(_GK_RE_OP_CONSTRAINT.findall(s)))
    op_sup = float(len(_GK_RE_OP_SUPERSEDE.findall(s)))
    op_rev = float(len(_GK_RE_OP_REVOKE_CANCEL.findall(s)))
    op_cmp = float(len(_GK_RE_OP_COMPLETE_RESOLVE.findall(s)))
    op_rsk = float(len(_GK_RE_OP_RISK_ALERT.findall(s)))
    neg = float(len(_GK_RE_NEGATION.findall(s)))
    contrast = float(len(_GK_RE_CONTRAST_SHIFT.findall(s)))
    imp = float(len(_GK_RE_IMPERATIVE_ASSISTANT.findall(s)))
    qa = float(len(_GK_RE_QA_SEEKING.findall(s)))

    total_ops = commit + op_con + op_sup + op_rev + op_cmp + op_rsk + imp
    has_time_fp = 1.0 if ((abs_t + rel_t) > 0.0 and fp > 0.0) else 0.0
    has_op_fp = 1.0 if (total_ops > 0.0 and fp > 0.0) else 0.0
    qa_no_op = 1.0 if ((qa > 0.0 or ends_q > 0.0) and total_ops == 0.0) else 0.0

    return [
        math.log1p(char_len),
        math.log1p(word_count),
        has_q,
        ends_q,
        interrog_start,
        clauses,
        1.0 if digits > 0 else 0.0,
        digits / max(1.0, float(char_len)),
        zh_chars / max(1.0, float(char_len)),
        fp,
        commit,
        abs_t,
        rel_t,
        op_con,
        op_sup,
        op_rev,
        op_cmp,
        op_rsk,
        neg,
        contrast,
        imp,
        qa,
        total_ops,
        has_time_fp,
        has_op_fp,
        qa_no_op,
    ]


class PureJsonGBDT:
    """Zero-framework-dependency pure Python GBDT evaluator (T11 compact format; M6-P0-02)."""

    __slots__ = ("version", "features", "link", "base_score", "trees", "threshold", "metadata")

    def __init__(self, payload: Mapping[str, Any]) -> None:
        if not isinstance(payload, Mapping):
            raise ValueError("GBDT payload must be a JSON object")
        features_raw = payload.get("features")
        if not isinstance(features_raw, list) or tuple(features_raw) != GATEKEEPER_FEATURE_NAMES:
            raise ValueError(
                f"GBDT feature schema mismatch: expected {len(GATEKEEPER_FEATURE_NAMES)} canonical features"
            )
        trees_raw = payload.get("trees")
        if not isinstance(trees_raw, list) or not trees_raw:
            raise ValueError("GBDT payload must contain a non-empty `trees` list")
        declared_num = payload.get("num_trees")
        if declared_num is not None and (isinstance(declared_num, bool) or int(declared_num) != len(trees_raw)):
            raise ValueError(f"GBDT num_trees={declared_num!r} does not match len(trees)={len(trees_raw)}")

        base_raw = payload.get("base_score", 0.0)
        if isinstance(base_raw, bool):
            raise ValueError("GBDT base_score must be a finite float")
        try:
            base_score = float(base_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid GBDT base_score: {base_raw!r}") from exc
        if not math.isfinite(base_score):
            raise ValueError(f"Non-finite GBDT base_score: {base_raw!r}")

        thresh_raw = payload.get("threshold")
        if thresh_raw is None or isinstance(thresh_raw, bool):
            raise ValueError(f"GBDT payload must declare a valid numeric threshold, got {thresh_raw!r}")
        try:
            threshold = float(thresh_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid GBDT threshold: {thresh_raw!r}") from exc
        if not math.isfinite(threshold) or not (0.0 <= threshold <= 1.0):
            raise ValueError(f"GBDT threshold out of [0, 1]: {threshold!r}")

        num_feats = len(features_raw)
        validated_trees: List[List[List[Any]]] = []
        for t_idx, tree in enumerate(trees_raw):
            if not isinstance(tree, list) or not tree:
                raise ValueError(f"GBDT tree[{t_idx}] must be a non-empty list of nodes")
            t_len = len(tree)
            clean_tree: List[List[Any]] = []
            for n_idx, node in enumerate(tree):
                if not isinstance(node, list):
                    raise ValueError(f"GBDT tree[{t_idx}][{n_idx}] must be a list")
                if len(node) == 1:
                    val = node[0]
                    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                        raise ValueError(f"GBDT leaf tree[{t_idx}][{n_idx}] invalid value: {val!r}")
                    clean_tree.append([float(val)])
                elif len(node) == 4:
                    f_idx, split_v, left_i, right_i = node
                    if (
                        isinstance(f_idx, bool)
                        or not isinstance(f_idx, int)
                        or not (0 <= f_idx < num_feats)
                    ):
                        raise ValueError(f"GBDT split tree[{t_idx}][{n_idx}] invalid feature index: {f_idx!r}")
                    if (
                        isinstance(split_v, bool)
                        or not isinstance(split_v, (int, float))
                        or not math.isfinite(float(split_v))
                    ):
                        raise ValueError(f"GBDT split tree[{t_idx}][{n_idx}] invalid threshold: {split_v!r}")
                    if (
                        isinstance(left_i, bool)
                        or isinstance(right_i, bool)
                        or not isinstance(left_i, int)
                        or not isinstance(right_i, int)
                        or not (0 <= left_i < t_len)
                        or not (0 <= right_i < t_len)
                    ):
                        raise ValueError(
                            f"GBDT split tree[{t_idx}][{n_idx}] child indices out of range: ({left_i!r}, {right_i!r})"
                        )
                    clean_tree.append([f_idx, float(split_v), left_i, right_i])
                else:
                    raise ValueError(f"GBDT node tree[{t_idx}][{n_idx}] invalid arity {len(node)}")
            validated_trees.append(clean_tree)

        self.version: str = str(payload.get("version", "state-gatekeeper-gbdt-v1"))
        self.features: List[str] = list(features_raw)
        self.link: str = str(payload.get("link", "sigmoid"))
        self.base_score: float = base_score
        self.trees: List[List[List[Any]]] = validated_trees
        self.threshold: float = threshold
        self.metadata: Dict[str, Any] = dict(payload.get("metadata") or {})

    @classmethod
    def load(cls, path: str | Path) -> "PureJsonGBDT":
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"Gatekeeper GBDT weight file not found: {p}")
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError(f"Corrupted Gatekeeper GBDT JSON at {p}: {exc}") from exc
        return cls(payload)

    def predict_raw_one(self, vec: Sequence[float]) -> float:
        if len(vec) != len(self.features):
            raise ValueError(f"Expected {len(self.features)} features, got {len(vec)}")
        total = self.base_score
        for tree in self.trees:
            idx = 0
            steps = 0
            max_steps = len(tree) + 1
            while True:
                steps += 1
                if steps > max_steps:
                    raise ValueError("Cycle detected while traversing GBDT tree")
                node = tree[idx]
                if len(node) == 1:
                    total += node[0]
                    break
                if vec[node[0]] <= node[1]:
                    idx = node[2]
                else:
                    idx = node[3]
        return total

    def predict_one(self, vec: Sequence[float]) -> float:
        raw = self.predict_raw_one(vec)
        if self.link == "sigmoid":
            return _sigmoid(raw)
        if self.link == "clip01":
            return 0.0 if raw <= 0.0 else (1.0 if raw >= 1.0 else raw)
        return raw


def score_gatekeeper_5kb_body_only(
    raw_text: str,
    *,
    model_path: Optional[Path] = DEFAULT_GATEKEEPER_MODEL_PATH,
    model: Optional[PureJsonGBDT] = None,
    threshold: Optional[float] = None,
) -> Dict[str, Any]:
    """Evaluate real 28-tree 5KB Body-Only GBDT Gatekeeper strictly on header-stripped body (M6-P0-02).

    - Uses ALL 28 trees from `weights/state_change_gatekeeper.json` (or caller-supplied `PureJsonGBDT`)
      with the 26 canonical bilingual structural features.
    - Aligns default threshold with the model JSON contract (`0.55`) while allowing explicit override.
    - Fail-closed: missing weight file raises `FileNotFoundError`; corrupted/incompatible weight JSON
      raises `ValueError` (NEVER silently falls back to hardcoded heuristics).
    """
    if model is not None:
        gbdt = model
    else:
        if model_path is None:
            raise FileNotFoundError("Gatekeeper model_path is None and no PureJsonGBDT instance was supplied")
        gbdt = PureJsonGBDT.load(model_path)

    if threshold is not None:
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(float(threshold)):
            raise ValueError(f"Invalid gatekeeper threshold: {threshold!r}")
        effective_threshold = float(threshold)
        if not (0.0 <= effective_threshold <= 1.0):
            raise ValueError(f"Gatekeeper threshold out of [0, 1]: {effective_threshold!r}")
    else:
        effective_threshold = gbdt.threshold

    clean_body, stripped = strip_metadata_headers(raw_text)
    body_has_time = bool(_RE_BODY_TIME_CUE.search(clean_body))
    body_has_commitment = bool(_RE_COMMITMENT_CUE.search(clean_body))

    feats = extract_gatekeeper_features(clean_body)
    raw_logit = gbdt.predict_raw_one(feats)
    prob = gbdt.predict_one(feats)
    allow_extract = prob >= effective_threshold
    return {
        "clean_body": clean_body,
        "header_stripped": stripped,
        "body_has_time_cue": body_has_time,
        "body_has_commitment_cue": body_has_commitment,
        "raw_logit": round(raw_logit, 6),
        "gatekeeper_prob": round(prob, 6),
        "threshold": effective_threshold,
        "model_default_threshold": gbdt.threshold,
        "allow_extract": allow_extract,
        "blocked": not allow_extract,
        "model_loaded": True,
        "model_trees": len(gbdt.trees),
        "model_version": gbdt.version,
    }


class ProState(str, Enum):
    ACTIONABLE = "ACTIONABLE"
    PENDING = "PENDING"
    SUPPRESSED_WAIT = "SUPPRESSED_WAIT"
    EXPIRED = "EXPIRED"
    CONFLICT = "CONFLICT"
    RESOLVED_TOMBSTONE = "RESOLVED_TOMBSTONE"


class OverlayOp(str, Enum):
    DUE_ITEM = "DUE_ITEM"
    STATE_CONSTRAINT = "STATE_CONSTRAINT"
    CONDITIONAL_TRIGGER = "CONDITIONAL_TRIGGER"
    UPDATE = "UPDATE"
    SUPERSEDE = "SUPERSEDE"
    RESOLVE = "RESOLVE"
    REVOKE = "REVOKE"
    SUPPRESS_WAIT = "SUPPRESS_WAIT"


TERMINAL_EVIDENCE_OPS = frozenset({OverlayOp.RESOLVE, OverlayOp.REVOKE, OverlayOp.SUPERSEDE})

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]{2,}")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "have", "has", "had",
        "was", "were", "are", "is", "be", "been", "will", "would", "could", "should",
        "not", "but", "you", "your", "user", "assistant", "they", "their", "them",
        "about", "into", "over", "after", "before", "when", "what", "where", "which",
        "there", "here", "just", "some", "more", "very", "also", "then", "than",
    }
)


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_iso_timestamp(raw: Any) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return ensure_utc(raw)
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return ensure_utc(dt)
    except Exception:
        return None


def dt_to_utc_us(dt: datetime) -> int:
    u = ensure_utc(dt)
    assert u is not None
    return int(round(u.timestamp() * 1_000_000))


def utc_us_to_dt(us: int) -> datetime:
    return datetime.fromtimestamp(us / 1_000_000.0, tz=timezone.utc)


def normalize_key(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9.\u4e00-\u9fff]+", "_", (text or "").strip().lower())
    return re.sub(r"_+", "_", s).strip("_.")


def extract_content_tokens(text: str) -> Set[str]:
    toks = set()
    for m in _TOKEN_RE.findall((text or "").lower()):
        if len(m) >= 3 and m not in _STOPWORDS:
            toks.add(m)
        elif len(m) >= 2 and any("\u4e00" <= ch <= "\u9fff" for ch in m):
            toks.add(m)
    return toks


@dataclass(frozen=True)
class VisiblePriorState:
    state_key: str
    op: str
    summary: str
    turn_id: int
    source_turn_ids: Tuple[int, ...]
    known_at_utc_us: int

    def __post_init__(self) -> None:
        if self.known_at_utc_us <= 0:
            raise ValueError(f"VisiblePriorState({self.state_key}) must have known_at_utc_us > 0")
        if not self.source_turn_ids:
            raise ValueError(f"VisiblePriorState({self.state_key}) must have non-empty source_turn_ids")


@dataclass
class OverlayRecord:
    record_id: str
    state_key: str
    op: OverlayOp
    pro_state: ProState
    summary: str
    source_turn_id: int
    recorded_at: datetime
    mentioned_at: datetime
    source_turn_ids: Set[int] = field(default_factory=set)
    max_source_known_at: Optional[datetime] = None
    inherited_prior_keys: Tuple[str, ...] = field(default_factory=tuple)
    due_at: Optional[datetime] = None
    valid_start: Optional[datetime] = None
    valid_end: Optional[datetime] = None
    valid_end_source: str = "derived"
    lead_window_minutes: int = DEFAULT_LEAD_MINUTES
    grace_window_minutes: int = DEFAULT_GRACE_MINUTES
    activation_predicate: str = ""
    resolution_predicate: str = ""
    priority: int = 50
    tainted_turn_ids: Set[int] = field(default_factory=set)
    tainted_turn_known_at_utc_us: Dict[int, int] = field(default_factory=dict)
    entity_tokens: Set[str] = field(default_factory=set)
    confirmed_at_list: List[datetime] = field(default_factory=list)
    permanently_falsified: bool = False

    def __post_init__(self) -> None:
        self.state_key = normalize_key(self.state_key)
        self.recorded_at = ensure_utc(self.recorded_at)  # type: ignore[assignment]
        self.mentioned_at = ensure_utc(self.mentioned_at)  # type: ignore[assignment]
        self.due_at = ensure_utc(self.due_at)
        self.valid_start = ensure_utc(self.valid_start)
        self.valid_end = ensure_utc(self.valid_end)

        self.source_turn_ids = {int(x) for x in self.source_turn_ids}
        self.source_turn_ids.add(int(self.source_turn_id))

        mska = ensure_utc(self.max_source_known_at) if self.max_source_known_at is not None else self.recorded_at
        assert mska is not None

        norm_tainted: Dict[int, int] = {int(k): int(v) for k, v in (self.tainted_turn_known_at_utc_us or {}).items()}
        self.tainted_turn_ids = {int(x) for x in self.tainted_turn_ids}
        self.tainted_turn_ids.add(int(self.source_turn_id))
        if int(self.source_turn_id) not in norm_tainted:
            norm_tainted[int(self.source_turn_id)] = dt_to_utc_us(self.mentioned_at)
        self.tainted_turn_known_at_utc_us = norm_tainted

        tainted_max_dt = utc_us_to_dt(max(norm_tainted.values())) if norm_tainted else self.mentioned_at
        self.max_source_known_at = max(mska, self.recorded_at, self.mentioned_at, tainted_max_dt)
        self.recorded_at = max(self.recorded_at, self.max_source_known_at)

        if not self.entity_tokens:
            self.entity_tokens = extract_content_tokens(
                f"{self.state_key.replace('_', ' ')} {self.summary} {self.activation_predicate}"
            )
        if not self.confirmed_at_list:
            self.confirmed_at_list = [self.mentioned_at]

    @property
    def effective_known_at(self) -> datetime:
        assert self.max_source_known_at is not None
        return max(self.recorded_at, self.max_source_known_at)

    @property
    def effective_known_at_utc_us(self) -> int:
        return dt_to_utc_us(self.effective_known_at)

    @property
    def max_source_turn_id(self) -> int:
        return max(self.source_turn_ids) if self.source_turn_ids else self.source_turn_id

    @property
    def has_explicit_terminal_evidence(self) -> bool:
        if self.op in (OverlayOp.RESOLVE, OverlayOp.REVOKE):
            return True
        if self.op == OverlayOp.SUPERSEDE and (
            self.pro_state == ProState.RESOLVED_TOMBSTONE or self.permanently_falsified
        ):
            return True
        return False


@dataclass
class ColdChunkCandidate:
    chunk_id: str
    source_turn_ids: Set[int]
    text: str
    score: float
    timestamp: Optional[datetime] = None


@dataclass(frozen=True)
class ProjectedKeyState:
    state_key: str
    pro_state: ProState
    has_explicit_terminal_evidence: bool
    has_conflict: bool
    tainted_turn_ids: Tuple[int, ...]


@dataclass(frozen=True)
class ChunkSuppressionDecision:
    chunk_id: str
    decision: str
    matched_tainted_turn_ids: Tuple[int, ...]
    matched_state_keys: Tuple[str, ...]
    matched_pro_states: Tuple[str, ...]
    reason: str


@dataclass
class OverlayQueryOutput:
    due_items: List[OverlayRecord]
    actionable_states: List[OverlayRecord]
    suppressed_keys: Set[str]
    expired_keys: Set[str]
    conflict_keys: Set[str]
    resolved_keys: Set[str]
    tainted_turn_ids: Set[int]
    suppressed_chunk_ids: Set[str]
    kept_chunk_ids: List[str]
    overlay_prompt_block: str
    chunk_decisions: List[ChunkSuppressionDecision]
    projected_key_states: Dict[str, ProjectedKeyState]
    stats: Dict[str, Any]


def audit_chunk_suppression_decisions(
    chunk_decisions: Sequence[ChunkSuppressionDecision],
    projected_key_states: Mapping[str, ProjectedKeyState],
) -> Dict[str, Any]:
    """Dynamic non-terminal suppression auditor (0 hardcoded constants; closes M3-P1-01 / M4-P1-01)."""
    suppressed_total = 0
    suppressed_by_terminal = 0
    suppressed_by_non_terminal = 0
    non_terminal_violations: List[Dict[str, Any]] = []

    for dec in chunk_decisions:
        if dec.decision != "SUPPRESSED":
            continue
        suppressed_total += 1
        if not dec.matched_state_keys:
            suppressed_by_non_terminal += 1
            non_terminal_violations.append(
                {"chunk_id": dec.chunk_id, "reason": "suppressed_without_matched_state_key"}
            )
            continue

        all_valid_terminal = True
        bad_keys: List[Dict[str, Any]] = []
        for sk in dec.matched_state_keys:
            pks = projected_key_states.get(sk)
            if (
                pks is None
                or pks.pro_state != ProState.RESOLVED_TOMBSTONE
                or not pks.has_explicit_terminal_evidence
                or pks.has_conflict
            ):
                all_valid_terminal = False
                bad_keys.append(
                    {
                        "state_key": sk,
                        "pro_state": pks.pro_state.value if pks else "UNKNOWN",
                        "has_explicit_terminal_evidence": bool(pks.has_explicit_terminal_evidence) if pks else False,
                        "has_conflict": bool(pks.has_conflict) if pks else False,
                    }
                )
        if all_valid_terminal:
            suppressed_by_terminal += 1
        else:
            suppressed_by_non_terminal += 1
            non_terminal_violations.append(
                {
                    "chunk_id": dec.chunk_id,
                    "decision_reason": dec.reason,
                    "bad_keys": bad_keys,
                }
            )

    return {
        "suppressed_chunks_count": suppressed_total,
        "suppressed_chunks_by_terminal": suppressed_by_terminal,
        "suppressed_chunks_by_non_terminal": suppressed_by_non_terminal,
        "gate_passed": (suppressed_by_non_terminal == 0),
        "non_terminal_violations": non_terminal_violations,
    }


def compute_effective_window(
    rec: OverlayRecord,
    *,
    lead_override_minutes: Optional[int] = None,
    grace_override_minutes: Optional[int] = None,
) -> Optional[Tuple[datetime, datetime]]:
    if rec.valid_start is None:
        return None
    lead_m = lead_override_minutes if lead_override_minutes is not None else rec.lead_window_minutes
    trig_start = rec.valid_start - timedelta(minutes=lead_m)
    if rec.valid_end is not None and rec.valid_end_source == "explicit":
        eff_end = rec.valid_end
    elif grace_override_minutes is not None and rec.due_at is not None:
        eff_end = rec.due_at + timedelta(minutes=grace_override_minutes)
    elif rec.valid_end is not None:
        eff_end = rec.valid_end
    else:
        eff_end = rec.valid_start + timedelta(minutes=rec.grace_window_minutes)
    return trig_start, eff_end


def build_record_from_event_v3(
    ev: Mapping[str, Any],
    *,
    domain: str,
    rec_seq: int,
    batch_turn_meta: Mapping[int, Tuple[str, str]],
    batch_turn_ids: Set[int],
    batch_max_known_at: datetime,
    visible_priors: Sequence[VisiblePriorState] = (),
    key_history_turn_known_at: Optional[Dict[str, Dict[int, int]]] = None,
    enable_prior_based_extraction: bool = False,
) -> Optional[OverlayRecord]:
    """Build OverlayRecord: NO `due_iso` fabrication, prior-based extraction locked OFF by default."""
    if enable_prior_based_extraction:
        raise ValueError("enable_prior_based_extraction is locked to False in nextgen_v11_baseline")
    try:
        tid = int(ev.get("turn_id"))  # type: ignore[arg-type]
    except Exception:
        return None
    if tid not in batch_turn_meta:
        return None
    known_at_s, _ = batch_turn_meta[tid]
    mentioned_dt = parse_iso_timestamp(known_at_s)
    if mentioned_dt is None:
        return None

    raw_op = str(ev.get("op") or "STATE_CONSTRAINT").strip().upper()
    try:
        op = OverlayOp(raw_op)
    except ValueError:
        op = OverlayOp.STATE_CONSTRAINT

    raw_ps = str(ev.get("pro_state") or "ACTIONABLE").strip().upper()
    try:
        pro_state = ProState(raw_ps)
    except ValueError:
        pro_state = ProState.ACTIONABLE

    if pro_state == ProState.RESOLVED_TOMBSTONE and op not in TERMINAL_EVIDENCE_OPS:
        pro_state = ProState.ACTIONABLE

    sk = normalize_key(str(ev.get("state_key") or ev.get("resolves_state_key") or ""))
    if not sk:
        return None
    summary = str(ev.get("summary") or "").strip()[:240]
    if not summary:
        return None

    # P1-07 GUARDRAIL: Strictly parse explicit due_iso only; NEVER fabricate from parsed_list[0]!
    due_dt = parse_iso_timestamp(ev.get("due_iso")) if ev.get("due_iso") else None
    end_dt = parse_iso_timestamp(ev.get("valid_end_iso")) if ev.get("valid_end_iso") else None
    valid_start = due_dt
    valid_end = end_dt
    valid_end_source = "explicit" if end_dt is not None else "derived"
    if valid_start is not None and valid_end is None:
        valid_end = valid_start + timedelta(minutes=DEFAULT_GRACE_MINUTES)

    prov_turn_ids: Set[int] = {int(x) for x in batch_turn_ids} | {tid}
    effective_known_us = max(dt_to_utc_us(mentioned_dt), dt_to_utc_us(batch_max_known_at))
    prior_keys_used: List[str] = []
    for vp in visible_priors:
        prov_turn_ids.update(int(x) for x in vp.source_turn_ids)
        effective_known_us = max(effective_known_us, vp.known_at_utc_us)
        prior_keys_used.append(vp.state_key)

    hist_store = key_history_turn_known_at if key_history_turn_known_at is not None else {}
    sk_hist = dict(hist_store.get(sk, {}))
    sk_hist[tid] = max(sk_hist.get(tid, 0), effective_known_us)
    effective_known_us = max(effective_known_us, max(sk_hist.values()))
    hist_store.setdefault(sk, {})[tid] = sk_hist[tid]

    effective_rec_at = utc_us_to_dt(effective_known_us)
    return OverlayRecord(
        record_id=f"{domain}#r{rec_seq}",
        state_key=sk,
        op=op,
        pro_state=pro_state,
        summary=summary,
        source_turn_id=tid,
        source_turn_ids=prov_turn_ids,
        recorded_at=effective_rec_at,
        max_source_known_at=effective_rec_at,
        mentioned_at=mentioned_dt,
        inherited_prior_keys=tuple(sorted(set(prior_keys_used))),
        due_at=due_dt,
        valid_start=valid_start,
        valid_end=valid_end,
        valid_end_source=valid_end_source,
        tainted_turn_ids=set(sk_hist.keys()),
        tainted_turn_known_at_utc_us=sk_hist,
        permanently_falsified=(op in (OverlayOp.REVOKE, OverlayOp.SUPERSEDE)),
    )


_OVERLAP_LATIN_RE = re.compile(r"(?<![a-z0-9])[a-z0-9]{2,}(?![a-z0-9])")
_OVERLAP_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_OVERLAP_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "have", "has", "had",
        "was", "were", "are", "is", "be", "been", "will", "would", "could", "should",
        "not", "but", "you", "your", "user", "assistant", "they", "their", "them",
        "to", "of", "in", "on", "at", "by", "an", "as", "it", "we", "he", "she",
    }
)


def _extract_overlap_tokens(text: str) -> Set[str]:
    low = (text or "").lower()
    toks: Set[str] = set()
    for m in _OVERLAP_LATIN_RE.findall(low):
        if m not in _OVERLAP_STOPWORDS:
            toks.add(m)
    for m in _OVERLAP_CJK_RE.findall(low):
        toks.add(m)
        if len(m) > 2:
            for i in range(len(m) - 1):
                toks.add(m[i : i + 2])
    return toks


def has_quote_lexical_overlap(quote: str, evidence_text: str) -> bool:
    """M5-P1-12 / M6-P1-03 / M6R-P1-02: Verify VBA quote has real lexical overlap with cited turn text.

    Rejects punctuation/whitespace-only quotes and prevents bare substring false positives
    (e.g., `"oven"` matching `"woven"` or `"proven"`, `"...."` matching `"...."`).
    """
    if not isinstance(quote, str) or not isinstance(evidence_text, str):
        return False
    q_norm = re.sub(r"\s+", " ", quote.strip().lower())
    e_norm = re.sub(r"\s+", " ", evidence_text.strip().lower())
    if not q_norm or not e_norm:
        return False

    q_toks = _extract_overlap_tokens(q_norm)
    e_toks = _extract_overlap_tokens(e_norm)
    if not q_toks or not e_toks:
        return False

    # Word-boundary phrase check (only after effective tokens are confirmed non-empty)
    q_phrase = re.sub(r"^[^a-z0-9\u4e00-\u9fff]+|[^a-z0-9\u4e00-\u9fff]+$", "", q_norm)
    if len(q_phrase) >= 4:
        if re.search(r"[a-z0-9]", q_phrase):
            if re.search(r"(?<![a-z0-9])" + re.escape(q_phrase) + r"(?![a-z0-9])", e_norm):
                return True
        elif q_phrase in e_norm:
            return True

    overlap = q_toks & e_toks
    if not overlap:
        return False
    if len(q_toks) <= 2:
        return len(overlap) >= 1
    return len(overlap) >= 2 or (len(overlap) / len(q_toks) >= 0.30)


def evaluate_vba_counter_evidence_gate(
    *,
    slot: OverlayRecord,
    post_open_blocks: Sequence[Mapping[str, Any]],
    base_pos: int,
    cutoff_dt: datetime,
    nli_result: Optional[Mapping[str, Any]] = None,
    evidence_texts_by_turn: Optional[Mapping[int, str]] = None,
    enable_trigger_vba_gate: bool = False,
) -> Dict[str, Any]:
    """Read-side VBA Post-Open Counter-Evidence Gate (Default-OFF experimental component).

    Closes M5-P1-11 & M6-P1-03:
      - Blocks with missing or unparseable `known_at` are strictly REJECTED.
      - `evidence_texts_by_turn` is MANDATORY when evaluating `RESOLVED` (None -> REJECTED).
      - `evidence_turn` must satisfy `type(evidence_turn) is int` (rejects bool/float/str).
      - `quote` must have real lexical overlap with `evidence_texts_by_turn[evidence_turn]`.
    """
    if not enable_trigger_vba_gate:
        return {
            "enabled": False,
            "effective_verdict": "ACTIVE",
            "candidate_turns": [],
            "rejected_missing_known_at": 0,
            "invalid_evidence_rejected": False,
            "quote_overlap_rejected": False,
        }

    opened_turn = int(slot.source_turn_id)
    cutoff_utc = ensure_utc(cutoff_dt)
    if cutoff_utc is None:
        return {
            "enabled": True,
            "effective_verdict": "ACTIVE",
            "candidate_turns": [],
            "rejected_missing_known_at": 0,
            "invalid_evidence_rejected": True,
            "quote_overlap_rejected": False,
        }

    allowed_turns: Set[int] = set()
    rejected_missing_known_at = 0
    for blk in post_open_blocks:
        raw_tid = blk.get("turn_id")
        if type(raw_tid) is not int:
            continue
        t_id = raw_tid
        if t_id <= opened_turn or t_id > base_pos:
            continue
        k_dt = parse_iso_timestamp(blk.get("known_at"))
        # M5-P1-11 FIX: Missing or unparseable known_at MUST be rejected!
        if k_dt is None:
            rejected_missing_known_at += 1
            continue
        if k_dt > cutoff_utc:
            continue
        allowed_turns.add(t_id)

    if not allowed_turns or nli_result is None:
        return {
            "enabled": True,
            "effective_verdict": "ACTIVE",
            "candidate_turns": sorted(allowed_turns),
            "rejected_missing_known_at": rejected_missing_known_at,
            "invalid_evidence_rejected": False,
            "quote_overlap_rejected": False,
        }

    raw_v = str(nli_result.get("verdict") or "UNCERTAIN").strip().upper()
    ev_turn = nli_result.get("evidence_turn")
    quote = str(nli_result.get("quote") or "").strip()

    if raw_v != "RESOLVED":
        return {
            "enabled": True,
            "effective_verdict": "ACTIVE",
            "candidate_turns": sorted(allowed_turns),
            "rejected_missing_known_at": rejected_missing_known_at,
            "invalid_evidence_rejected": False,
            "quote_overlap_rejected": False,
        }

    # M6-P1-03: Strict `type(ev_turn) is int` (rejects bool, float, str, None)
    basic_valid = (
        type(ev_turn) is int
        and opened_turn < ev_turn <= base_pos
        and ev_turn in allowed_turns
        and bool(quote)
    )
    if not basic_valid:
        return {
            "enabled": True,
            "effective_verdict": "ACTIVE",
            "candidate_turns": sorted(allowed_turns),
            "rejected_missing_known_at": rejected_missing_known_at,
            "invalid_evidence_rejected": True,
            "quote_overlap_rejected": False,
        }

    # M6-P1-03: Mandatory evidence_texts_by_turn + real lexical overlap check (fail-closed if None)
    if evidence_texts_by_turn is None or not isinstance(evidence_texts_by_turn, Mapping):
        return {
            "enabled": True,
            "effective_verdict": "ACTIVE",
            "candidate_turns": sorted(allowed_turns),
            "rejected_missing_known_at": rejected_missing_known_at,
            "invalid_evidence_rejected": True,
            "quote_overlap_rejected": True,
        }

    assert type(ev_turn) is int
    ev_text = str(evidence_texts_by_turn.get(ev_turn) or "")
    if not has_quote_lexical_overlap(quote, ev_text):
        return {
            "enabled": True,
            "effective_verdict": "ACTIVE",
            "candidate_turns": sorted(allowed_turns),
            "rejected_missing_known_at": rejected_missing_known_at,
            "invalid_evidence_rejected": True,
            "quote_overlap_rejected": True,
        }

    return {
        "enabled": True,
        "effective_verdict": "RESOLVED",
        "candidate_turns": sorted(allowed_turns),
        "rejected_missing_known_at": rejected_missing_known_at,
        "invalid_evidence_rejected": False,
        "quote_overlap_rejected": False,
    }


def resolve_cir_calendar_window(
    *,
    due_at: Optional[datetime],
    enable_trigger_cir: bool = False,
) -> Dict[str, Any]:
    """Calendar Interval Resolution hook (Default-OFF experimental component)."""
    if not enable_trigger_cir or due_at is None:
        return {"enabled": False, "cir_applied": False, "normalized_due_iso": None}
    dt = ensure_utc(due_at)
    assert dt is not None
    return {"enabled": True, "cir_applied": True, "normalized_due_iso": dt.isoformat()}


class StateOverlayEngineV3:
    """Clean State Overlay + WAIT Terminal Isolation + ACTIONABLE Clock Filter + Dynamic Audit."""

    def __init__(self) -> None:
        self.records: List[OverlayRecord] = []
        self._by_key: Dict[str, List[OverlayRecord]] = {}
        self._clock_index: List[Tuple[float, str]] = []
        self._by_id: Dict[str, OverlayRecord] = {}

    def add_record(self, rec: OverlayRecord) -> None:
        self.records.append(rec)
        self._by_id[rec.record_id] = rec
        self._by_key.setdefault(rec.state_key, []).append(rec)
        if rec.valid_start is not None:
            trig_start = (rec.valid_start - timedelta(minutes=rec.lead_window_minutes)).timestamp()
            insort(self._clock_index, (trig_start, rec.record_id))

    def add_records(self, recs: Iterable[OverlayRecord]) -> None:
        for r in recs:
            self.add_record(r)

    def _project_key_at(
        self,
        state_key: str,
        *,
        now_ts: datetime,
        base_pos: int,
        knowledge_time: Optional[datetime] = None,
        lead_override_minutes: Optional[int] = None,
        grace_override_minutes: Optional[int] = None,
    ) -> Tuple[Optional[OverlayRecord], ProState, Set[int], Set[str], bool]:
        kt = ensure_utc(knowledge_time) or now_ts
        kt_us = dt_to_utc_us(kt)
        recs = [
            r
            for r in self._by_key.get(state_key, ())
            if r.effective_known_at <= kt
            and r.max_source_turn_id <= base_pos
            and all(v <= kt_us for v in r.tainted_turn_known_at_utc_us.values())
        ]
        if not recs:
            return None, ProState.PENDING, set(), set(), False

        recs.sort(key=lambda r: (r.source_turn_id, r.effective_known_at, r.record_id))
        tainted: Set[int] = set()
        tokens: Set[str] = set()
        for r in recs:
            for t_id in r.tainted_turn_ids:
                t_kn = r.tainted_turn_known_at_utc_us.get(t_id, r.effective_known_at_utc_us)
                if t_id <= base_pos and t_kn <= kt_us:
                    tainted.add(t_id)
            tokens.update(r.entity_tokens)

        latest = recs[-1]
        max_confirmed = max(
            (dt for r in recs[:-1] for dt in r.confirmed_at_list),
            default=latest.mentioned_at,
        )
        if latest.op in TERMINAL_EVIDENCE_OPS and latest.mentioned_at < max_confirmed:
            return latest, ProState.CONFLICT, tainted, tokens, True
        if latest.has_explicit_terminal_evidence:
            return latest, ProState.RESOLVED_TOMBSTONE, tainted, tokens, False
        if latest.op == OverlayOp.SUPPRESS_WAIT or latest.pro_state == ProState.SUPPRESSED_WAIT:
            return latest, ProState.SUPPRESSED_WAIT, tainted, tokens, False
        if latest.pro_state == ProState.CONFLICT:
            return latest, ProState.CONFLICT, tainted, tokens, True

        win = compute_effective_window(
            latest,
            lead_override_minutes=lead_override_minutes,
            grace_override_minutes=grace_override_minutes,
        )
        if win is not None and now_ts >= win[1]:
            return latest, ProState.EXPIRED, tainted, tokens, False

        if latest.pro_state == ProState.RESOLVED_TOMBSTONE and not latest.has_explicit_terminal_evidence:
            return latest, ProState.EXPIRED, tainted, tokens, False
        return latest, latest.pro_state, tainted, tokens, False

    def query_clock_track(
        self,
        *,
        now_ts: datetime,
        base_pos: int,
        knowledge_time: Optional[datetime] = None,
        top_k: int = 3,
        lead_override_minutes: Optional[int] = None,
        grace_override_minutes: Optional[int] = None,
    ) -> List[OverlayRecord]:
        """ACTIONABLE clock track filter: strictly filters to ACTIONABLE records in [trig_start, eff_end)."""
        now = ensure_utc(now_ts)
        assert now is not None
        kt = ensure_utc(knowledge_time) or now
        extra_lead = max(0, (lead_override_minutes or 0))
        now_epoch = (now + timedelta(minutes=extra_lead)).timestamp()
        hi = bisect_right(self._clock_index, (now_epoch, "\uffff"))

        seen_keys: Set[str] = set()
        candidates: List[Tuple[float, int, OverlayRecord]] = []
        for idx in range(hi):
            _, rec_id = self._clock_index[idx]
            rec = self._by_id[rec_id]
            if rec.effective_known_at > kt or rec.max_source_turn_id > base_pos:
                continue
            if rec.state_key in seen_keys:
                continue
            seen_keys.add(rec.state_key)

            latest, eff_state, _, _, has_conflict = self._project_key_at(
                rec.state_key,
                now_ts=now,
                base_pos=base_pos,
                knowledge_time=kt,
                lead_override_minutes=lead_override_minutes,
                grace_override_minutes=grace_override_minutes,
            )
            if latest is None or has_conflict or eff_state != ProState.ACTIONABLE:
                continue
            win = compute_effective_window(
                latest,
                lead_override_minutes=lead_override_minutes,
                grace_override_minutes=grace_override_minutes,
            )
            if win is None or not (win[0] <= now < win[1]):
                continue
            due_anchor = latest.due_at or latest.valid_start
            assert due_anchor is not None
            urgency = abs((due_anchor - now).total_seconds())
            candidates.append((urgency, -latest.priority, latest))

        candidates.sort(key=lambda x: (x[0], x[1], x[2].record_id))
        return [c[2] for c in candidates[:top_k]]

    def resolve_for_query(
        self,
        *,
        query_text: str,
        now_ts: datetime,
        base_pos: int,
        cold_chunks: List[ColdChunkCandidate],
        knowledge_time: Optional[datetime] = None,
        is_historical_query: bool = False,
        max_due_items: int = 3,
        max_state_items: int = 3,
        enable_tombstone_suppression: bool = True,
        enable_resident_active_ledger: bool = False,
        _inject_faulty_non_terminal_suppression_key: Optional[str] = None,
    ) -> OverlayQueryOutput:
        if enable_resident_active_ledger:
            raise ValueError("enable_resident_active_ledger is locked to False in nextgen_v11_baseline")

        now = ensure_utc(now_ts)
        assert now is not None
        kt = ensure_utc(knowledge_time) or now
        q_tokens = extract_content_tokens(query_text)

        due_items = self.query_clock_track(now_ts=now, base_pos=base_pos, knowledge_time=kt, top_k=max_due_items)
        due_keys = {r.state_key for r in due_items}

        suppressed_keys: Set[str] = set()
        expired_keys: Set[str] = set()
        conflict_keys: Set[str] = set()
        resolved_keys: Set[str] = set()
        tainted_turns: Set[int] = set()
        tainted_turn_to_keys: Dict[int, Set[str]] = {}
        projected_key_states: Dict[str, ProjectedKeyState] = {}
        actionable_candidates: List[Tuple[int, int, OverlayRecord]] = []

        for sk in sorted(self._by_key.keys()):
            latest, eff_state, sk_tainted, sk_tokens, has_conflict = self._project_key_at(
                sk, now_ts=now, base_pos=base_pos, knowledge_time=kt
            )
            if latest is None:
                continue

            projected_key_states[sk] = ProjectedKeyState(
                state_key=sk,
                pro_state=eff_state,
                has_explicit_terminal_evidence=latest.has_explicit_terminal_evidence,
                has_conflict=has_conflict,
                tainted_turn_ids=tuple(sorted(sk_tainted)),
            )

            # WAIT / PENDING / EXPIRED / CONFLICT NEVER enter tainted_turns!
            if eff_state == ProState.RESOLVED_TOMBSTONE and not has_conflict and latest.has_explicit_terminal_evidence:
                resolved_keys.add(sk)
                if enable_tombstone_suppression:
                    tainted_turns.update(sk_tainted)
                    for tid in sk_tainted:
                        tainted_turn_to_keys.setdefault(tid, set()).add(sk)
                continue

            # Fault-injection hook strictly for negative unit testing of dynamic audit
            if (
                _inject_faulty_non_terminal_suppression_key is not None
                and sk == normalize_key(_inject_faulty_non_terminal_suppression_key)
                and enable_tombstone_suppression
            ):
                tainted_turns.update(sk_tainted)
                for tid in sk_tainted:
                    tainted_turn_to_keys.setdefault(tid, set()).add(sk)

            if eff_state == ProState.SUPPRESSED_WAIT:
                suppressed_keys.add(sk)
                continue
            if eff_state == ProState.EXPIRED:
                expired_keys.add(sk)
                continue
            if eff_state == ProState.CONFLICT or has_conflict:
                conflict_keys.add(sk)
                continue
            if eff_state == ProState.PENDING or sk in due_keys:
                continue

            if eff_state == ProState.ACTIONABLE and latest.op != OverlayOp.DUE_ITEM:
                overlap = len(q_tokens & sk_tokens)
                if overlap >= 1:
                    actionable_candidates.append((overlap, latest.priority, latest))

        actionable_candidates.sort(key=lambda x: (-x[0], -x[1], -x[2].source_turn_id, x[2].record_id))
        actionable_states = [x[2] for x in actionable_candidates[:max_state_items]]

        suppressed_chunk_ids: Set[str] = set()
        kept_chunk_ids: List[str] = []
        chunk_decisions: List[ChunkSuppressionDecision] = []

        for ch in cold_chunks:
            if is_historical_query or not enable_tombstone_suppression:
                kept_chunk_ids.append(ch.chunk_id)
                chunk_decisions.append(
                    ChunkSuppressionDecision(
                        chunk_id=ch.chunk_id,
                        decision="EXEMPT_HISTORICAL" if is_historical_query else "KEPT",
                        matched_tainted_turn_ids=(),
                        matched_state_keys=(),
                        matched_pro_states=(),
                        reason="historical_query_exempt" if is_historical_query else "suppression_disabled",
                    )
                )
                continue

            hit_tainted = sorted(ch.source_turn_ids & tainted_turns)
            if hit_tainted:
                matched_keys = sorted({sk for tid in hit_tainted for sk in tainted_turn_to_keys.get(tid, set())})
                matched_states = tuple(
                    projected_key_states[sk].pro_state.value if sk in projected_key_states else "UNKNOWN"
                    for sk in matched_keys
                )
                suppressed_chunk_ids.add(ch.chunk_id)
                chunk_decisions.append(
                    ChunkSuppressionDecision(
                        chunk_id=ch.chunk_id,
                        decision="SUPPRESSED",
                        matched_tainted_turn_ids=tuple(hit_tainted),
                        matched_state_keys=tuple(matched_keys),
                        matched_pro_states=matched_states,
                        reason="tainted_turn_match",
                    )
                )
            else:
                kept_chunk_ids.append(ch.chunk_id)
                chunk_decisions.append(
                    ChunkSuppressionDecision(
                        chunk_id=ch.chunk_id,
                        decision="KEPT",
                        matched_tainted_turn_ids=(),
                        matched_state_keys=(),
                        matched_pro_states=(),
                        reason="untainted",
                    )
                )

        gate_audit = audit_chunk_suppression_decisions(chunk_decisions, projected_key_states)

        lines: List[str] = []
        if due_items:
            lines.append("[DUE / TIME-ACTIVE COMMITMENTS]")
            for r in due_items:
                due_s = (r.due_at or r.valid_start).strftime("%Y-%m-%d %H:%M")  # type: ignore[union-attr]
                lines.append(f"- [DUE {due_s}] {r.summary}")
        if actionable_states:
            lines.append("[ACTIVE STATE / CONSTRAINTS]")
            for r in actionable_states:
                lines.append(f"- [ACTIVE since {r.mentioned_at.strftime('%Y-%m-%d %H:%M')}] {r.summary}")

        return OverlayQueryOutput(
            due_items=due_items,
            actionable_states=actionable_states,
            suppressed_keys=suppressed_keys,
            expired_keys=expired_keys,
            conflict_keys=conflict_keys,
            resolved_keys=resolved_keys,
            tainted_turn_ids=tainted_turns,
            suppressed_chunk_ids=suppressed_chunk_ids,
            kept_chunk_ids=kept_chunk_ids,
            overlay_prompt_block="\n".join(lines),
            chunk_decisions=chunk_decisions,
            projected_key_states=projected_key_states,
            stats={
                "due_count": len(due_items),
                "actionable_count": len(actionable_states),
                "suppressed_wait_keys_count": len(suppressed_keys),
                "expired_keys_count": len(expired_keys),
                "conflict_keys_count": len(conflict_keys),
                "resolved_keys_count": len(resolved_keys),
                "suppressed_chunks_count": gate_audit["suppressed_chunks_count"],
                "suppressed_chunks_by_terminal": gate_audit["suppressed_chunks_by_terminal"],
                "suppressed_chunks_by_non_terminal": gate_audit["suppressed_chunks_by_non_terminal"],
                "gate_passed": gate_audit["gate_passed"],
            },
        )
