"""Local, literal notes. No model, inferred aliases or calendar reinterpretation."""
from __future__ import annotations

import re
import unicodedata

from .records import LOCAL_ID_PREFIX, Snapshot, digest


# Deliberately narrow: only a repeated, explicit subject followed by a
# declarative action can refer back to an earlier note. No fuzzy edits.
_DECLARATION = re.compile(
    r"(?P<replace>整体替换为|全部改为|完全改为|\b(?:has been |was |is )?replaced by\b)"
    r"|(?P<drop>全部作废|整项作废|\bvoided in full\b)"
    r"|(?P<cancel>已取消|取消了|取消|作废|已撤销|\b(?:(?:has been|was|is) )?cancel(?:l?ed)\b)"
    r"|(?P<edit>已改为|已改到|改为|改成|改到|更新为|调整为|调整到|变更为|推迟到|延期至|提前到|延至|"
    r"\b(?:(?:has been|was|is) )?(?:changed|rescheduled|moved|postponed|updated) (?:to|for)\b|\bis now\b)"
    r"|(?P<confirm>再次确认|确认不变|保持不变|仍定在|\b(?:is |was |has been )?confirmed\b)"
    r"|(?P<add>另外补充|新增了|补充[:：]|\badditional detail:)"
    r"|(?P<new>原定于|原定在|原定|定于|定在|订在|约在|安排在|计划在|设为|是|(?<!\d)[:：=]|"
    r"\b(?:(?:was|is) )?(?:scheduled|set|booked) for\b|\b(?:is|was)\b)",
    re.IGNORECASE)
_UNSAFE = re.compile(
    r"[?？]|[吗呢吧嘛]\s*$|假设|如果|假如|不一定|可能|考虑|暂定|是否|能否|不要|不想|别再|不再提|"
    r"举例|示例|例如|据说|也许|打算|不取消|没取消|未取消|没改|未改|不改|并非|取消不了|"
    r"还是|或者|不实|不确定|不对|不是|误传|听说|帮我写|说法|能不能|要不要|"
    r"\b(?:if|unless|maybe|might|possibly|perhaps|example|suppose|whether|not|never|tentative|"
    r"could|would|or|hypothetical|rumou?r|incorrect|false)\b", re.IGNORECASE)
_UNSPECIFIC = re.compile(
    r"^(?:这|那|此|其|它|他|她|你看|我的那个|上面|前面|之前那|上次那|"
    r"the (?:previous|last)|this\b|that\b|it\b|my (?:last|previous))", re.I)
_SINGLE = re.compile(r"[\r\n；;。！？!?]|(?:\.\s+)")
_ALNUM = re.compile(r"(?<![a-z0-9])[a-z]{1,12}[-_#]?[0-9]{2,}[a-z0-9]*(?![a-z0-9])", re.I)
_TITLED = re.compile(r"^(?:《[^》]{2,}》|「[^」]{2,}」|“[^”]{2,}”)$")
_USER_PREFIX = re.compile(r"^(?:请将|请把|我把|我将|把|将)\s*")


def _subject(text):
    sentence = text.strip().rstrip("。.!！")
    if (not sentence or len(sentence) > 512 or _UNSAFE.search(sentence)
            or _SINGLE.search(sentence) or "://" in sentence):
        return None
    found = _DECLARATION.search(sentence)
    if not found:
        return None
    action = found.lastgroup
    head = sentence[:found.start()].strip().rstrip("，, ")
    if action != "new":
        head = _USER_PREFIX.sub("", head)
    tail = sentence[found.end():].strip()
    if action in {"cancel", "drop", "confirm"} and tail not in {"", "了"}:
        return None
    if (not head or len(head) > 80 or _UNSPECIFIC.search(head)
            or re.search(r"[,，、|【】{}\[\]<>]|(?:\band\b)", head, re.I)
            or (action in {"new", "edit", "replace", "add"} and not tail)):
        return None
    # Multiple actions in a single statement are not assigned an automatic edge.
    if any(other.lastgroup not in {"new"} for other in _DECLARATION.finditer(tail)):
        return None
    normalized = " ".join(unicodedata.normalize("NFKC", head).casefold().split())
    codes = _ALNUM.findall(normalized)
    if not (len(codes) == 1 or _TITLED.fullmatch(normalized)
            or len(re.findall(r"[\u3400-\u9fff]", normalized)) >= 4
            or len(re.findall(r"[^\W\d_]{2,}", normalized)) >= 2):
        return None
    return head, normalized, action, len(codes) == 1 and bool(re.search("[-_#]",codes[0]))


def extract(snapshot):
    result = []
    active = {}
    exclusions = iter(sorted(snapshot.denied))
    gap = next(exclusions, None)
    for n, row in snapshot.turns.items():
        # Never synthesize continuity through a known withdrawal.
        while gap is not None and gap < n:
            active.clear()
            gap = next(exclusions, None)
        text = row["user"]
        snippet = text.strip()[:256]
        # Fields are slices of an actual user statement. Full verbatim text
        # remains in turns and is the only thing a render can add.
        title = snippet.splitlines()[0].strip()[:80] or snippet[:80]
        operation, target = "new", None
        identity = LOCAL_ID_PREFIX + digest(snapshot.bindings[n])
        candidate = _subject(text)
        if candidate:
            title, normalized, indicated, keyed = candidate
            # No cross-session soft links. Exact alphanumeric references can
            # cross sessions only when the entire named subject repeats.
            scope = None if keyed else row["session"]
            reference = (scope, normalized)
            previous = active.get(reference)
            if indicated == "new":
                # Two independent announcements with the same heading are
                # ambiguous. Do not attach the next change to either one.
                active[reference] = (identity, title, snapshot.known[n]) if reference not in active else None
            elif previous and previous[2] <= snapshot.known[n]:
                target, title, _ = previous
                operation = indicated
                if indicated in {"cancel","drop"}:
                    active.pop(reference)
                else:
                    active[reference] = (identity, title, snapshot.known[n])
        result.append(dict(domain=snapshot.domain,id=identity,item=title,text=snippet,
                           publish_seq=n,known_at=row.get("known_at",row["time"]),
                           source_ids=[n],target=[target],op=[operation],src=[[n]]))
    return result


def extract_records(packet):
    """Emit current, source-bound note candidates derived solely from user text."""
    snapshot = Snapshot(packet)
    records = extract(snapshot)
    snapshot.check_live(packet)
    return records
