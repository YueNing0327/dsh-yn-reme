#!/usr/bin/env python3
"""Self-Contained Dynamic State Layer V2.3.1 (Default-OFF Experimental Component).

Key invariants preserved from Iter 11 (10 categories: 3 positive, 7 flat, 0 negative):
1. Default-OFF alignment with `src/config.py` (`enable_state_v231: bool = False`).
2. M2-P0-01 `previous_value` Authorization Closure (`project_authorized_ledger`):
   - Deep-copies entries and scrubs `supersedes_id` and all unverified predecessor metadata
     (`previous_value`, `previous_summary`, `superseded_value`, `old_value`, `prior_value`)
     unless backed by an authorized kept predecessor entry OR explicit authorized provenance
     (`previous_value_source_turn_id in authorized_turn_ids` and `<= cutoff_time`).
3. Pure-NL TR & EO Default Silence (ZERO benchmark category peeking):
   - `is_temporal_reasoning_request(question)` and `is_event_ordering_request(question)`
     silence State injection on TR/EO queries to maintain orthogonality.
4. Future-Effective Tombstone Branch (`SCHEDULED`):
   - Strictly separates `recorded_at <= as_of < effective_at` from currently effective tombstones.
5. Explicit KU Evolution Chain Protection within `max_state_tokens <= 150` and `budget_tokens <= 4500`.

100% pure Python stdlib, zero query-time LLM calls, zero external dependencies.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

MODULE_VERSION = "state-resolver-v2.3.1-selfcontained"
STATE_BLOCK_HEADER_PREFIX = "[Extracted Memory Index"
DEFAULT_MAX_STATE_TOKENS = 150
DEFAULT_BUDGET_TOKENS = 4500

_PREV_META_KEYS = (
    "previous_value",
    "previous_summary",
    "superseded_value",
    "old_value",
    "prior_value",
)

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_'\-]*|[\u4e00-\u9fff]{2,}")
_GENERIC_SK_NS = frozenset(
    {
        "user", "profile", "pref", "preference", "preferences", "personal",
        "current", "state", "status", "fact", "task", "event", "item",
        "project", "work", "life", "general", "info", "detail", "details",
    }
)
_STOPWORDS = frozenset(
    {
        "a", "an", "the", "and", "or", "but", "if", "then", "when", "where", "what", "which",
        "who", "why", "how", "is", "are", "was", "were", "be", "been", "being", "have", "has",
        "had", "do", "does", "did", "will", "would", "can", "could", "should", "to", "of", "in",
        "on", "at", "by", "for", "with", "about", "from", "this", "that", "these", "those",
        "i", "me", "my", "we", "our", "you", "your", "he", "she", "they", "their", "user",
        "assistant", "currently", "latest", "now", "still", "also", "just", "tell", "please",
    }
)

# Pure-NL TR & EO silence detectors (ZERO benchmark category peeking)
_RE_TEMPORAL_REASONING_REQUEST = re.compile(
    r"\b(?:"
    r"how\s+many\s+(?:days|weeks|months|years|hours|minutes)\s+"
    r"(?:passed|elapsed|are\s+there|were\s+there|do\s+i\s+have|did\s+it\s+take|after|before|between|had\s+i\s+been|have\s+i\s+been)|"
    r"how\s+long\s+(?:did\s+it\s+take|between|from|after|before)|"
    r"which\s+(?:\w+\s+){0,4}(?:happened|occurred|came|was)\s+(?:first|earlier|later|before|after)\b|"
    r"did\s+.+?\s+(?:happen|occur|start|finish|end)\s+(?:before|after)\b|"
    r"time\s+(?:between|elapsed|gap|difference|span)\b|"
    r"how\s+much\s+(?:longer|earlier|later)\b|"
    r"before\s+or\s+after\b|earlier\s+or\s+later\b"
    r")|相差几天|隔了多久|哪个更早|哪个更晚|先发生|后发生",
    re.IGNORECASE,
)

_RE_EVENT_ORDERING_REQUEST = re.compile(
    r"\b(?:chronological|chronologically|earliest\s+to\s+latest|order\s+of\s+events|in\s+order|timeline\s+of|sequence\s+of)\b"
    r"|时间顺序|先后顺序|按时间排列|从早到晚|事件顺序",
    re.IGNORECASE,
)


class StateOperation(str, Enum):
    ASSERT = "ASSERT"
    UPDATE = "UPDATE"
    SUPERSEDE = "SUPERSEDE"
    REVOKE = "REVOKE"
    RESOLVE = "RESOLVE"
    SUSPEND = "SUSPEND"


EVOLUTION_OPERATIONS = frozenset(
    {
        StateOperation.UPDATE,
        StateOperation.SUPERSEDE,
        StateOperation.REVOKE,
        StateOperation.RESOLVE,
        StateOperation.SUSPEND,
    }
)


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_turn_id(raw: Any) -> Optional[int]:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    if s.startswith("turn:"):
        s = s.split(":", 1)[1]
    if s.startswith("T") or s.startswith("t"):
        s = s[1:]
    try:
        return int(s)
    except Exception:
        return None


def is_temporal_reasoning_request(query: str) -> bool:
    """Pure-NL temporal-reasoning detector (0 benchmark category peeking)."""
    return bool(_RE_TEMPORAL_REASONING_REQUEST.search(query or ""))


def is_event_ordering_request(query: str) -> bool:
    """Pure-NL event-ordering detector (0 benchmark category peeking)."""
    return bool(_RE_EVENT_ORDERING_REQUEST.search(query or ""))


def _content_tokens(text: str) -> Set[str]:
    toks: Set[str] = set()
    for m in _TOKEN_RE.findall((text or "").lower()):
        t = m.strip("_-'")
        if len(t) <= 1 or t in _STOPWORDS:
            continue
        toks.add(t)
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
            toks.add(t[:-1])
    return toks


@dataclass
class StateEntryV231:
    entry_id: str
    state_key: str
    operation: StateOperation
    summary: str
    source_turn_id: int
    spoken_at: datetime
    recorded_at: datetime
    effective_at: Optional[datetime] = None
    value: str = ""
    supersedes_id: Optional[str] = None
    scope_entities: Tuple[str, ...] = ()
    source_turn_ids: Tuple[int, ...] = ()
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.spoken_at = ensure_utc(self.spoken_at)  # type: ignore[assignment]
        self.recorded_at = ensure_utc(self.recorded_at)  # type: ignore[assignment]
        self.effective_at = ensure_utc(self.effective_at) or self.spoken_at
        if not self.source_turn_ids:
            self.source_turn_ids = (int(self.source_turn_id),)


@dataclass
class TombstoneV231:
    tombstone_id: str
    state_key: str
    reason: str
    resolved_by_turn_id: int
    recorded_at: datetime
    effective_at: datetime
    is_revocation: bool = True

    def __post_init__(self) -> None:
        self.recorded_at = ensure_utc(self.recorded_at)  # type: ignore[assignment]
        self.effective_at = ensure_utc(self.effective_at)  # type: ignore[assignment]


@dataclass
class StateLedgerV231:
    entries: Dict[str, StateEntryV231] = field(default_factory=dict)
    tombstones: List[TombstoneV231] = field(default_factory=list)

    def get(self, entry_id: str) -> Optional[StateEntryV231]:
        return self.entries.get(entry_id)


def project_authorized_ledger(
    ledger: StateLedgerV231,
    *,
    authorized_turn_ids: Set[int],
    cutoff_time: datetime,
) -> Tuple[StateLedgerV231, Dict[str, int]]:
    """M2-P0-01 Hard Authorization Closure + `previous_value` Scrubbing.

    - Keeps only entries whose EVERY `source_turn_id` is in `authorized_turn_ids`
      and whose `recorded_at <= cutoff_time`.
    - Deep-copies kept entries and scrubs `supersedes_id` if the referenced predecessor
      is NOT in the authorized kept ledger.
    - Scrubs ALL `_PREV_META_KEYS` (`previous_value`, `previous_summary`, etc.) unless
      backed by an authorized kept predecessor OR explicit authorized provenance
      (`previous_value_source_turn_id in authorized_turn_ids` and
       `previous_value_recorded_at <= cutoff_time`).
    """
    kt = ensure_utc(cutoff_time)
    assert kt is not None

    kept_entries: Dict[str, StateEntryV231] = {}
    entries_rejected = 0
    tombstones_rejected = 0
    previous_values_scrubbed = 0

    for eid, ent in ledger.entries.items():
        all_tids = set(ent.source_turn_ids) | {int(ent.source_turn_id)}
        if any(t not in authorized_turn_ids for t in all_tids) or ent.recorded_at > kt:
            entries_rejected += 1
            continue
        kept_entries[eid] = deepcopy(ent)

    # Scrub unverified predecessor pointers & metadata
    for ent in kept_entries.values():
        has_auth_pred = bool(ent.supersedes_id and ent.supersedes_id in kept_entries)
        if ent.supersedes_id and not has_auth_pred:
            ent.supersedes_id = None

        meta = ent.metadata or {}
        pv_tid = parse_turn_id(meta.get("previous_value_source_turn_id"))
        pv_rec_raw = meta.get("previous_value_recorded_at")
        pv_rec: Optional[datetime] = None
        if isinstance(pv_rec_raw, datetime):
            pv_rec = ensure_utc(pv_rec_raw)
        elif isinstance(pv_rec_raw, str) and pv_rec_raw.strip():
            try:
                pv_rec = ensure_utc(datetime.fromisoformat(pv_rec_raw.replace("Z", "+00:00")))
            except Exception:
                pv_rec = None

        explicit_pv_authorized = (
            pv_tid is not None
            and pv_tid in authorized_turn_ids
            and pv_rec is not None
            and pv_rec <= kt
        )

        if not has_auth_pred and not explicit_pv_authorized:
            for k in _PREV_META_KEYS:
                if k in meta:
                    meta.pop(k, None)
                    previous_values_scrubbed += 1

    kept_tombstones: List[TombstoneV231] = []
    for tb in ledger.tombstones:
        if int(tb.resolved_by_turn_id) not in authorized_turn_ids or tb.recorded_at > kt:
            tombstones_rejected += 1
            continue
        kept_tombstones.append(deepcopy(tb))

    return (
        StateLedgerV231(entries=kept_entries, tombstones=kept_tombstones),
        {
            "entries_kept": len(kept_entries),
            "entries_rejected": entries_rejected,
            "tombstones_kept": len(kept_tombstones),
            "tombstones_rejected": tombstones_rejected,
            "previous_values_scrubbed": previous_values_scrubbed,
        },
    )


def inject_dynamic_state_layer_v231(
    *,
    memory_text: str,
    question: str,
    now: datetime,
    ledger: StateLedgerV231,
    authorized_turn_ids: Set[int],
    count_tokens: Callable[[str], int],
    enable_state_v231: bool = False,
    max_state_tokens: int = DEFAULT_MAX_STATE_TOKENS,
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
    max_lines: int = 3,
    skip_on_tr: bool = True,
    skip_on_eo: bool = True,
) -> Dict[str, Any]:
    """Run State V2.3.1 Injector (DEFAULT-OFF: `enable_state_v231=False`)."""
    base_tok = int(count_tokens(memory_text))
    empty: Dict[str, Any] = {
        "memory_text": memory_text,
        "memory_tokens": base_tok,
        "applied": False,
        "mode": "disabled_by_config",
        "tr_guardrail_silenced": False,
        "eo_guardrail_silenced": False,
        "state_tokens": 0,
        "lines_injected": 0,
        "unauthorized_entries_filtered": 0,
        "unauthorized_tombstones_filtered": 0,
        "previous_values_scrubbed": 0,
        "scheduled_tombstones_surfaced": 0,
        "referenced_turn_ids": [],
        "rendered_state_block": "",
    }

    if not enable_state_v231:
        return empty

    if skip_on_tr and is_temporal_reasoning_request(question):
        empty["mode"] = "tr_nl_silenced"
        empty["tr_guardrail_silenced"] = True
        return empty

    if skip_on_eo and is_event_ordering_request(question):
        empty["mode"] = "eo_nl_silenced"
        empty["eo_guardrail_silenced"] = True
        return empty

    as_of = ensure_utc(now)
    assert as_of is not None
    q_toks = _content_tokens(question)
    if not q_toks or (not ledger.entries and not ledger.tombstones):
        empty["mode"] = "no_candidates"
        return empty

    auth_ledger, fstats = project_authorized_ledger(
        ledger,
        authorized_turn_ids=authorized_turn_ids,
        cutoff_time=as_of,
    )
    empty["unauthorized_entries_filtered"] = fstats["entries_rejected"]
    empty["unauthorized_tombstones_filtered"] = fstats["tombstones_rejected"]
    empty["previous_values_scrubbed"] = fstats["previous_values_scrubbed"]

    by_sk: Dict[str, List[StateEntryV231]] = {}
    for ent in auth_ledger.entries.values():
        by_sk.setdefault(ent.state_key, []).append(ent)
    for sk in by_sk:
        by_sk[sk].sort(key=lambda e: (e.effective_at or e.spoken_at, e.recorded_at, e.source_turn_id))

    tombs_by_sk: Dict[str, List[TombstoneV231]] = {}
    for tb in auth_ledger.tombstones:
        tombs_by_sk.setdefault(tb.state_key, []).append(tb)

    lines: List[str] = []
    ref_tids: List[int] = []
    scheduled_count = 0

    for sk in sorted(set(by_sk.keys()) | set(tombs_by_sk.keys())):
        ents = by_sk.get(sk, [])
        tombs = tombs_by_sk.get(sk, [])
        active_tombs = [t for t in tombs if t.effective_at <= as_of]
        scheduled_tombs = [t for t in tombs if t.effective_at > as_of]

        is_evol = bool(tombs) or any(e.operation in EVOLUTION_OPERATIONS or e.supersedes_id for e in ents)
        if not is_evol:
            continue

        sk_toks = _content_tokens(sk.replace(".", " ").replace("_", " ")) - _GENERIC_SK_NS
        for e in ents:
            sk_toks.update(_content_tokens(e.summary))
            for se in e.scope_entities:
                sk_toks.update(_content_tokens(se))
        for t in tombs:
            sk_toks.update(_content_tokens(t.reason))

        if len(q_toks & sk_toks) < 1:
            continue

        if ents:
            latest = ents[-1]
            eff_d = (latest.effective_at or latest.spoken_at).strftime("%Y-%m-%d")
            pred = auth_ledger.get(latest.supersedes_id) if latest.supersedes_id else None
            if pred is None and len(ents) >= 2:
                pred = ents[-2]
            if pred is not None:
                p_d = (pred.effective_at or pred.spoken_at).strftime("%Y-%m-%d")
                p_val = pred.value or pred.summary
                line = f"- [UPDATED {eff_d} T{latest.source_turn_id}] {latest.summary} (SUPERSEDES earlier {p_d} T{pred.source_turn_id}: {p_val})"
                ref_tids.extend([latest.source_turn_id, pred.source_turn_id])
            else:
                # M2-P0-01: NEVER emit unattributed `SUPERSEDES earlier:` when predecessor is unauthorized!
                line = f"- [UPDATED {eff_d} T{latest.source_turn_id}] {latest.summary}"
                ref_tids.append(latest.source_turn_id)
            lines.append(line)
        elif active_tombs:
            t_last = sorted(active_tombs, key=lambda t: t.effective_at)[-1]
            eff_d = t_last.effective_at.strftime("%Y-%m-%d")
            tag = "REVOKED" if t_last.is_revocation else "RESOLVED"
            lines.append(f"- [{tag} {eff_d}] {t_last.reason}")
            ref_tids.append(t_last.resolved_by_turn_id)
        elif scheduled_tombs:
            t_next = sorted(scheduled_tombs, key=lambda t: t.effective_at)[0]
            eff_d = t_next.effective_at.strftime("%Y-%m-%d")
            lines.append(f"- [SCHEDULED effective {eff_d}] {t_next.reason}")
            ref_tids.append(t_next.resolved_by_turn_id)
            scheduled_count += 1

        if len(lines) >= max_lines:
            break

    if not lines:
        empty["mode"] = "no_relevant_evolution"
        return empty

    header = f"{STATE_BLOCK_HEADER_PREFIX} — as of {as_of.strftime('%Y-%m-%d')}]"
    chosen: List[str] = []
    best_mem = memory_text
    best_tok = base_tok
    best_state_tok = 0

    for ln in lines:
        trial_blk = header + "\n" + "\n".join(chosen + [ln])
        st_tok = int(count_tokens(trial_blk))
        if st_tok > max_state_tokens:
            continue
        trial_mem = f"{memory_text.rstrip()}\n\n{trial_blk}" if memory_text else trial_blk
        tot_tok = int(count_tokens(trial_mem))
        if tot_tok > budget_tokens:
            continue
        chosen.append(ln)
        best_mem = trial_mem
        best_tok = tot_tok
        best_state_tok = st_tok

    if not chosen:
        empty["mode"] = "budget_exceeded"
        return empty

    out = dict(empty)
    out.update(
        {
            "memory_text": best_mem,
            "memory_tokens": best_tok,
            "applied": True,
            "mode": "state_v231_injected",
            "state_tokens": best_state_tok,
            "lines_injected": len(chosen),
            "scheduled_tombstones_surfaced": scheduled_count,
            "referenced_turn_ids": sorted(set(ref_tids)),
            "rendered_state_block": header + "\n" + "\n".join(chosen),
        }
    )
    return out
