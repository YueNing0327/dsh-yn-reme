"""One optional, source-only insertion into the immutable D12 memory text.

The calling route owns question lookup. Its scope and every ranked component
are verified here against a sealed snapshot. No answer, grade, question
identifier, exemplar, or feedback history is used to decide what to append.
"""
from __future__ import annotations

import base64
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
from threading import RLock
from typing import NamedTuple

from .vocabulary import get_vocabulary

_BUDGET = 4500
_VOCAB_HASH = '223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7'
_LOCK = RLock()
_HEADER = re.compile(
    r'^========== daily/(\d{4}-\d{2}-\d{2})/ornn-(\d{6})\.md:(\d+)-(\d+) '
    r'\[[^\]\n]+\](?: \[后续更新·以此为准\])? ==========\n', re.M)
_SECTION = re.compile(r'\n\n【(最近对话|作答核对|作答契约)】(?:\n|$)')
_ANNOTATION = re.compile(r'\(\d{4}-\d{2}-\d{2} 周[一二三四五六日]\)')


def _sha(data):
    if isinstance(data, str):
        data = data.encode('utf8')
    return hashlib.sha256(data).hexdigest()


def _canonical_hash(value):
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False))


def _require(ok, code):
    if not ok:
        raise ValueError(code)


def _pinned(path, digest):
    data = path.read_bytes()
    _require(_sha(data) == digest, 'file_hash_mismatch:' + path.name)
    return data


@lru_cache(maxsize=1)
def _encoding():
    import tiktoken
    # D12 uses cl100k_base.encode_ordinary. Build its ordinary encoder from
    # the local pinned vocabulary without environment changes or downloads.
    ranks = {base64.b64decode(token): int(rank)
             for token, rank in (line.split() for line in get_vocabulary(_VOCAB_HASH).splitlines())}
    pattern = (r"'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+|"
               r" ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s")
    return tiktoken.Encoding('d12_cl100k_ordinary', pat_str=pattern, mergeable_ranks=ranks, special_tokens={})


def count_tokens(text: str) -> int:
    with _LOCK:
        encoding = _encoding()
    return len(encoding.encode_ordinary(text))


def _time(stamp):
    _require(type(stamp) is str, 'timestamp_type')
    value = datetime.fromisoformat(stamp)
    _require(value.tzinfo is not None and value.utcoffset() is not None, 'naive_timestamp')
    return value


class _Turn(NamedTuple):
    stamp: str
    clock: datetime
    user: str

    def render(self, number):
        path = f'daily/{self.stamp[:10]}/ornn-{number:06d}.md'
        end = 3 + self.user.count('\n')
        return (f'\n\n========== {path}:3-{end} [original] ==========\n'
                f'[{self.stamp}] 用户：{self.user}')


def _complete_user(turn, chunks):
    """Match the actual user text, including chunks delivered out of order."""
    prefix = f'[{turn.stamp}] 用户：'
    last_user_line = 3 + turn.user.count('\n')
    covered = bytearray(len(turn.user))
    has_header = False
    for start, end, raw in chunks:
        if start > last_user_line or end < 3:
            continue
        body = _ANNOTATION.sub('', raw).split('\n\n小满：', 1)[0].strip()
        lead = body.startswith(prefix)
        if lead:
            body = body[len(prefix):]
        if not body:
            continue
        offset = turn.user.find(body)
        if offset < 0:
            continue
        if lead:
            if offset != 0 or start != 3:
                continue
        elif turn.user.find(body, offset + 1) >= 0:
            # Repeated fragments without a unique source position are not proof.
            continue
        first_line = 3 + turn.user.count('\n', 0, offset)
        if start != first_line or end < first_line + body.count('\n'):
            continue
        has_header |= lead
        covered[offset:offset + len(body)] = b'\x01' * len(body)
    return has_header and all(value or char.isspace() for value, char in zip(covered, turn.user))


def _native_coverage(memory, snapshot, base):
    _require(memory.startswith('【相关记忆】\n'), 'unrecognized_d12_memory')
    sections = list(_SECTION.finditer(memory))
    _require(sections, 'no_d12_insertion_boundary')
    order = ['最近对话', '作答核对', '作答契约']
    names = [m[1] for m in sections]
    _require(names == [name for name in order if name in names], 'invalid_d12_sections')
    seen = defaultdict(list)
    part_start = len('【相关记忆】\n')
    for section in sections:
        part = memory[part_start:section.start()]
        markers = list(_HEADER.finditer(part))
        _require(markers and markers[0].start() == 0 and len(markers) == part.count('========== daily/'),
                 'invalid_d12_source_header')
        for k, marker in enumerate(markers):
            number = int(marker[2])
            if number > base:
                continue  # The dynamic tail never establishes a durable source.
            turn = snapshot.turns[number]
            _require(marker[1] == turn.stamp[:10], 'native_source_date_mismatch')
            stop = markers[k + 1].start() if k + 1 < len(markers) else len(part)
            seen[number].append((int(marker[3]), int(marker[4]), part[marker.end():stop]))
        if section[1] != '最近对话':
            break
        part_start = section.end()
    anchors = {number for number, chunks in seen.items() if _complete_user(snapshot.turns[number], chunks)}
    return sections[0].start(), set(seen), anchors
