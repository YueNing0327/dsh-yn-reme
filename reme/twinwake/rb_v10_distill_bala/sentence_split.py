"""Lossless sentence splitter with exact character offsets for RAAP-v1 substring fidelity."""
from __future__ import annotations

from dataclasses import dataclass
import re

_ABBREV_RE = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|Fig|No|Vol|Inc|Ltd|Co|U\.S|U\.K|a\.m|p\.m)\.)\s*$",
    re.IGNORECASE,
)
_ENUM_PREFIX_RE = re.compile(r"^\s*(?:\d{1,3}|[A-Za-z])\.\s*$")


@dataclass(frozen=True)
class SentenceSpan:
    idx: int
    start: int
    end: int
    text: str


def count_tokens_approx(text: str) -> int:
    """Fast deterministic token estimator for mixed EN/ZH text (zero external deps)."""
    if not text:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    non_cjk = re.sub(r"[\u4e00-\u9fff]", " ", text)
    words = len(non_cjk.split())
    return max(1, int(cjk * 1.2 + words * 1.35))


def split_sentences(text: str) -> list[SentenceSpan]:
    """Language-agnostic lossless sentence splitter preserving exact character offsets.

    Guarantees:
    - For every span s: text[s.start:s.end] == s.text
    - Strictly ordered, non-overlapping spans
    - Handles newlines/list items, Chinese (。！？) and English (. ! ?) punctuation
      while protecting decimals, abbreviations, and enumeration prefixes (1., A.).
    """
    n = len(text)
    if n == 0:
        return []

    spans: list[SentenceSpan] = []
    seg_start = 0

    def _emit(raw_start: int, raw_end: int) -> None:
        s = raw_start
        e = raw_end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s < e:
            spans.append(SentenceSpan(idx=len(spans), start=s, end=e, text=text[s:e]))

    i = 0
    while i < n:
        ch = text[i]
        if ch == "\n":
            _emit(seg_start, i)
            i += 1
            while i < n and text[i] in "\r\n":
                i += 1
            seg_start = i
            continue

        if ch in "。！？!?":
            j = i + 1
            while j < n and text[j] in "。！？!?\"'”’）)]】」":
                j += 1
            _emit(seg_start, j)
            seg_start = j
            i = j
            continue

        if ch == ".":
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[i + 1] if i + 1 < n else ""
            # Protect decimals (3.14) and ellipsis (...)
            if (prev_ch.isdigit() and next_ch.isdigit()) or next_ch == ".":
                i += 1
                continue
            # Split only if followed by whitespace, quote/closing bracket, or end of string
            if next_ch == "" or next_ch.isspace() or next_ch in "\"'”’）)]】」":
                prefix = text[seg_start : i + 1]
                if _ABBREV_RE.search(prefix) or _ENUM_PREFIX_RE.search(prefix):
                    i += 1
                    continue
                j = i + 1
                while j < n and text[j] in "\"'”’）)]】」":
                    j += 1
                _emit(seg_start, j)
                seg_start = j
                i = j
                continue

        i += 1

    if seg_start < n:
        _emit(seg_start, n)

    return spans
