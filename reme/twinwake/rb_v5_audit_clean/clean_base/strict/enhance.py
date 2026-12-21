"""Conservative, query-local proof promotion inside a pre-authorized ranking.

The search adapter owns the feature flag and fallback. Never reconstruct speakers
from display labels, or chronology from positions, paths or chunk timestamps.
"""

import re
from dataclasses import dataclass
from unicodedata import normalize


# Predicate vocabulary and grammar, not a list of expected subjects or answers.
_FIELDS = (
    r"favou?rite [a-z-]+(?: [a-z-]+)?|colou?r|model|capacity|weight|size|name|nickname|breed|"
    r"budget|price|cost|owner|manager|location|address|venue|date|time|deadline|status|version|"
    r"最喜欢的\w{1,5}?|颜色|型号|容量|重量|尺寸|名字|昵称|品种|预算|价格|费用|负责人|地点|地址|位置|日期|时间|截止日期|状态|版本"
)
_CHANGE = r"changed to |updated to |corrected to |is now |改为|改成|更正为|更新为|调整为|换成|改到"
_FIX = re.compile(r"^(?:correction|update|更正(?:一下)?|纠正|更新) *[:,] *")
_WITHDRAW = re.compile(
    r"\b(?:withdraw\w*|withdrew|retract\w*|revoke\w*|cancel\w*|expire\w*|no longer|obsolete|invalid|"
    r"disregard|superseded|outdated|incorrect|wrong|rescinded|void|deleted)\b|失效|过期|作废|撤回|撤销|取消|废止|收回|不再|说错|记错|无效"
)
_UNSAFE = re.compile(
    r"\b(?:not|never|no|old|previous\w*|former\w*|original\w*|histor\w*|past|was|were|used to|until|before|after|"
    r"yesterday|tomorrow|last|next|ago|as of|effective|valid|temporary|plan\w*|will|would|can|could|may|might|if|"
    r"going to|should|want\w*|maybe|perhaps|propos\w*|tentative|suggest\w*|examples?|unknown|pending|or|and|said|"
    r"hypothetical|considering|supposed|draft|tbd|starting|someday|uncertain|unsure|probably|possibly|expires?|"
    r"wish|hope|intend\w*|scheduled|soon|future|eventually|later|previously)\b|"
    r"n't\b|'ll\b|原来|原先|最初|原本|当初|以前|之前|曾经|历史|过去|当时|原定|旧|去年|昨天|明天|生效|有效|截至|"
    r"不|没|未|否认|计划|打算|预计|拟定|准备|将|可能|建议|如果|假设|临时|暂|待定|转述|听说|例如|或者|以及|分别|[?、]|"
    r"也许|大概|似乎|据说|考虑|好像|估计|预期|预定|预案|草案|待确认|尚待|还是|[吗呢]$|想要|希望|打算|未来|下周|下月|即将|仅限|到期"
)
_PERSONAL = re.compile(r"\b(?:my|mine|me|our|i|we|us)\b|我")
_ALIAS = (
    r"(?P<name>.+?)(?:,? (?:also known as|is also called|is also known as|aka|is nicknamed) |"
    r"(?:的)?(?:又称|又叫|也叫|别名是?|简称为?|又名|代号是))(?P<alias>.+)",
    r"(?:我说的)?(?P<alias>.+?)(?: (?:stands for|means|is short for|is an alias for) |(?:指的是|指代|是指))(?P<name>.+)",
    r"我把(?P<name>.+?)(?:叫作|叫做|称为|称作|叫)(?P<alias>.+)",
    r"我说的(?P<alias>.+?)就是(?P<name>.+)",
    r"(?P<name>.+?) *\((?:aka |also known as |简称|别名)(?P<alias>.+?)\)",
    r"(?P<alias>.+?)是(?P<name>.+?)的(?:简称|别名|代号)",
    r'''i call (?P<name>.+?) ["'](?P<alias>.+?)["']''',
    r"i call (?P<name>my [\w-]+) (?P<alias>[a-z][\w-]+)",
)


def _clean(text: str) -> str:
    text = normalize("NFKC", text).casefold().replace("’", "'")
    return " ".join(text.split()).strip(" .。!")


def _name(text: str) -> str:
    return text.strip(' "“”「」').removeprefix("the ")


# Parse an actor and a location relation separately. The same predicates bind
# the question and its evidence. Work and operational bases do not establish residence.
_EN_PLACE = {"residence": r"(?:liv|resid)(?:es?|ing)|dwell(?:s|ing)?"}
_ZH_PLACE = {"住处": r"居住|常住|定居|家住|住"}
_PLACE_NOUN = {
    "residence": r"(?:place of )?residence|home(?: address)?",
    "住处": r"住所|居所|住处|住址|居住地|常住地|家庭住址",
}
_ZH_WHERE = r"(?:哪(?:里|儿|边|个?(?:城市|地方|地区))?|何处|什么地方)"
_EN_WHERE = r"(?:where|(?:in )?(?:what|which) (?:city|town|country|area|place))"
_POSSESSIVE = {"i": "my", "we": "our"}


def _place_owner(phrase: str) -> tuple[str, str] | None:
    """Resolve a possessed location noun without inferring any owner from a name."""
    for field, nouns in _PLACE_NOUN.items():
        if field.isascii():
            if match := re.fullmatch(rf"(.+?) (?:{nouns})", phrase):
                for actor, possessive in _POSSESSIVE.items():
                    if match[1] == possessive:
                        return actor, field
                if match[1].endswith("'s"):
                    return _name(match[1][:-2]), field
            if match := re.fullmatch(rf"(?:the )?(?:{nouns}) of (.+)", phrase):
                return _name(match[1]), field
        elif match := re.fullmatch(rf"(.+?)的?(?:{nouns})", phrase):
            return _name(match[1]), field
    return None


def _place_question(query: str) -> tuple[str, str] | None:
    # English inversion leaves an auxiliary before the subject and a lexical
    # predicate after it. The predicate, not the leading "where", fixes the role.
    location = re.fullmatch(rf"{_EN_WHERE} (?:(do|does|am|is|are) )?(.+?) ([a-z]+)(?: in| at| on)?", query)
    if location:
        auxiliary, subject, action = location.groups()
        if not auxiliary or (auxiliary in {"am", "is", "are"}) == action.endswith("ing"):
            for field, verbs in _EN_PLACE.items():
                if re.fullmatch(verbs, action):
                    return _name(subject), field
    if match := re.fullmatch(r"(?:what|where)(?: is|'s) (.+)", query):
        if owner := _place_owner(match[1]):
            return owner
    if match := re.fullmatch(rf"(.+?)(?:是|在|位于)?(?:{_ZH_WHERE}|什么)", query):
        if owner := _place_owner(match[1]):
            return owner
    # A Chinese locative complement can precede or follow the verb.
    for field, verbs in _ZH_PLACE.items():
        for pattern in (
            rf"(.+?)(?:{verbs})(?:在|于)?{_ZH_WHERE}",
            rf"(.+?)(?:在|于){_ZH_WHERE}(?:{verbs})",
        ):
            if match := re.fullmatch(pattern, query):
                return _name(match[1]), field
    return None


def _place_claim(subject: str, field: str) -> str | None:
    # Keep explicit negations in the matched head for the common safety check.
    name = rf"(?:the )?{re.escape(subject)}"
    if field in _EN_PLACE:
        auxiliary = r"(?: (?:(?:am|is|are|do|does)(?: not)?|don't|doesn't|isn't|aren't)|'(?:m|re|s))? "
        modifier = r"(?:(?:currently|now) )?"
        verbal = rf"{name}{auxiliary}{modifier}(?:{_EN_PLACE[field]}) (?:at|in|on) "
        owner = _POSSESSIVE.get(subject, name + "'s")
        noun = rf"{owner} (?:current )?(?:{_PLACE_NOUN[field]}) *(?:is (?:at|in|on) |[:=] *)"
        noun = rf"(?:{noun}|{owner} (?:current )?(?:home address|place of residence) is )"
        return rf"(?:{verbal}|{noun})"
    if field in _ZH_PLACE:
        verbal = rf"(?:不|没有)?(?:{_ZH_PLACE[field]})(?:在|于)"
        noun = rf"的?(?:{_PLACE_NOUN[field]})(?:位于|是|为|在|[:=])"
        return rf"(?:现在|目前|当前)?{name}(?:目前|现在|当前)?(?:{verbal}|{noun})"
    return None


def _question(text: str) -> tuple[str, str] | None:
    q = _clean(text).rstrip("?").strip()
    if 0 < len(q) <= 200:
        # Strip bounded request framing only for a fully parsed locative.
        place_query = re.sub(
            r"^(?:(?:(?:can|could|would|do) you )?(?:please )?(?:(?:tell|remind|show) (?:me|us)|remember|recall) "
            r"|(?:请问|麻烦|请)?(?:你)?(?:还)?(?:记得|告诉我|帮我查一下))", "", q,
        )
        framed = place_query != q
        place_query = re.sub(r"(?:[啊呀吗呢]|来着| please| again)$", "", place_query).strip()
        if (not _UNSAFE.search(place_query) and not _WITHDRAW.search(place_query)
                and not re.search(r"[;。,]|\b(?:did|had)\b", place_query)):
            simple = re.sub(r"(?:请问|现在|目前|当前|\bcurrent(?:ly)?\b|\bnow$) *", "", place_query)
            if place := _place_question(simple.strip()):
                return place
            if framed and (owner := _place_owner(simple.strip())):
                return owner
    if not q or len(q) > 200 or _UNSAFE.search(q) or _WITHDRAW.search(q) or re.search(r"[;。,]|\b(?:did|had)\b", q):
        return None
    q = re.sub(r"^(?:请问|现在|目前|当前|最新的?) *", "", q)
    q = re.sub(r"(?:现在|目前|当前|最新的?|\bcurrent(?:ly)?\b|\bnow$) *", "", q).strip()
    for pattern in (
        rf"(?:what is|what's|who is|when is) (?:the )?(?P<field>{_FIELDS}) (?:of|for) (?P<name>.+)",
        rf"(?:what|which) (?P<field>{_FIELDS}) is (?P<name>.+)",
        rf"(?:what is|what's|who is|when is) (?P<name>.+?)(?:'s)? (?P<field>{_FIELDS})",
        rf"(?P<name>.+?) *的? *(?P<field>{_FIELDS}) *(?:是|为)? *(?:什么|多少|谁|哪[里儿]|几号|哪天|几点)",
        rf"(?P<name>.+?) *是?什么(?P<field>{_FIELDS})",
        # A literal custom field is also safe if both sides delimit it explicitly.
        r"(?:what is|what's) the (?P<field>[a-z-]+(?: [a-z-]+)?) (?:of|for) (?P<name>.+)",
        r"(?P<name>.+?)的(?P<field>\w{2,8}?)(?:是|为)(?:什么|多少|谁)",
    ):
        if match := re.fullmatch(pattern, q):
            return _name(match["name"]), match["field"]
    for pattern, field in (
        (r"where is (.+?)(?: located| stored| kept)?", "location"),
        (r"(?:what is|what's) (.+?) (?:called|named)", "name"),
        (r"who is responsible for (.+)", "owner"),
        (r"(.+?)(?:放|位|存放)?在(?:哪里|哪儿|哪)", "位置"),
        (r"(.+?)叫什么(?:名字)?", "名字"),
        (r"(.+?)由谁负责", "负责人"),
        (r"谁负责(.+)", "负责人"),
        (r"what does (.+?) (?:stand for|mean|refer to)", "alias"),
        (r"(?:我说的)?(.+?)(?:是指|指的是|指|代表)(?:什么|谁)", "alias"),
    ):
        if match := re.fullmatch(pattern, q):
            return _name(match[1]), field
    return None


@dataclass(frozen=True)
class _Line:
    key: str
    text: str
    note: bool
    heading: str


def _lines(evidence: dict, base: list[str], personal: bool) -> list[_Line] | None:
    lines = []
    for key in base:
        source = getattr(evidence.get(key), "source", None)
        if not isinstance(source, dict) or source.get("source_id") != key or not source.get("utterances"):
            return None
        for utterance in source["utterances"]:
            if not isinstance(utterance, dict) or not isinstance(utterance.get("text"), str):
                return None
            role = utterance.get("speaker")
            note = role is None and str(source.get("path", "")).lower().endswith((".md", ".markdown"))
            if role != "user" and (not note or personal):
                continue
            heading = ""
            blocked_level = 0
            fenced = False
            for raw in utterance["text"].splitlines():
                row = _clean(raw)
                if row.startswith(("~~~", "```")):
                    fenced = not fenced
                    continue
                if not row or fenced or row.startswith((">", "~~")):
                    continue
                row = re.sub(r"^[-*+] +", "", row).replace("**", "")
                if note and (m := re.fullmatch(r"(#{1,6}) (.+)", row)):
                    level = len(m[1])
                    heading = _name(m[2])
                    if not blocked_level or level <= blocked_level:
                        blocked_level = level if _UNSAFE.search(heading) or _WITHDRAW.search(heading) else 0
                    continue
                if blocked_level:
                    continue
                for part in re.split(r"[。!;]|\.\s+", row):
                    text = part.strip()
                    if text and not text.endswith("?"):
                        lines.append(_Line(key, text, note, heading))
    return lines


def _edge(line: _Line) -> tuple[str, str] | None:
    text = line.text
    if len(text) > 160 or _UNSAFE.search(text) or _WITHDRAW.search(text):
        return None
    if line.note and _PERSONAL.search(text):
        return None
    for pattern in _ALIAS:
        if match := re.fullmatch(pattern, text):
            alias, name = _name(match["alias"]), _name(match["name"])
            if alias != name and all(re.fullmatch(r"[\w '-]{2,64}", item) for item in (alias, name)):
                return alias, name
    return None


def _predicate(subject: str, field: str) -> re.Pattern:
    """Anchor both argument and predicate. Never match a substring of another name."""
    name = re.escape(subject)
    label = re.escape(field.replace("colour", "color").replace("favourite", "favorite"))
    label = label.replace("color", "colou?r").replace("favorite", "favou?rite")
    join = r"(?:'s | +| *: *)" if field.isascii() else r" *(?:的|:)? *"
    object_ = rf"(?:the )?{name}"
    head = rf"(?:{object_}{join}{label}|(?:the )?{label} (?:of|for) {object_})"
    verbs = rf"(?:{_CHANGE}|[:=]|is |是|为|(?=不是|从.+改为|changed from ))"
    forms = [rf"{head} *{verbs}"]
    if spatial := _place_claim(subject, field):
        forms.append(spatial)
    natural = {
        "location": r" is (?:located |kept |stored )?(?:at|in|on) ",
        "name": r" is (?:called|named) ",
        "owner": r" is owned by ",
        "位置": r"(?:放|位|存放)?在",
        "地点": r"(?:的)?地点在",
        "名字": r"(?:的名字)?叫",
        "负责人": r"由(?=.+负责$)",
        "颜色": r"是(?=.{1,12}色的?$)",
    }
    if field in natural:
        forms.append(object_ + natural[field])
    if field in ("color", "colour"):
        # Without a colour word, “is expensive” is not a colour assertion.
        colours = r"(?:red|orange|yellow|green|blue|purple|pink|brown|black|white|gr[ae]y|silver|gold|teal|navy)"
        forms.append(object_ + rf" is (?=(?:(?:light |dark )?{colours}|.{{1,30}} in colou?r)$)")
    return re.compile(r"(?:" + "|".join(forms) + r") *(?P<value>.+)")


@dataclass(frozen=True)
class _Claim:
    line: _Line
    value: str
    changed: bool
    support: str | None
    replaced: str | None


def _replacement(value: str) -> tuple[str, str | None]:
    """Accept an explicit pair, not an inferred antecedent of a bare correction."""
    for pattern in (
        r"not (.+?),? but (.+)",
        r"changed from (.+?) to (.+)",
        r"不是(.+?),?而是(.+)",
        r"从(.+?)改为(.+)",
    ):
        if pair := re.fullmatch(pattern, value):
            return pair[2].strip(), pair[1].strip()
    if pair := re.fullmatch(r"(.+?), not (.+)", value):
        return pair[1].strip(), pair[2].strip()
    return value, None


def _claims(lines: list[_Line], names: dict[str, _Line | None], field: str) -> list[_Claim] | None:
    claims = []
    for name, edge in names.items():
        predicate = _predicate(name, field)
        for line in lines:
            text = line.text
            if _WITHDRAW.search(text) and (name in text or name == line.heading or field in text):
                return None
            if edge and edge.note != line.note:
                continue
            if line.note and name == line.heading and text.startswith(field):
                text = f"{name}: {text}"
            if (name not in text and field not in _EN_PLACE) or len(text) > 512:
                continue
            body = _FIX.sub("", text)
            match = predicate.fullmatch(body)
            if not match:
                continue
            head = body[: match.start("value")]
            value, replaced = _replacement(match["value"].strip())
            if _UNSAFE.search(head) or not value or not re.search(r"\w", value):
                return None
            if any(
                _UNSAFE.search(part) or re.search(r"[,|;]|\bbut\b|但是|而是|~~", part)
                for part in (value, replaced or "")
            ):
                return None
            changed = text != body or replaced is not None or bool(re.search(_CHANGE, head))
            claims.append(_Claim(line, value, changed, edge.key if edge else None, replaced))
    return claims


def _resolve(lines: list[_Line], subject: str, field: str) -> tuple[list[str], str]:
    # One explicit edge only: no inferred abbreviations, chains or ambiguous names.
    edges = {}
    for line in lines:
        if pair := _edge(line):
            edges.setdefault(pair, line)
        if _WITHDRAW.search(line.text) and re.search(
            r"\b(?:that|it|last|previous|correction)\b|上一条|上条|刚才|前面|更正|^已?(?:过期|撤回|作废|取消)|^expired$", line.text
        ):
            return [], "uncertain"
    connected = [pair for pair in edges if subject in pair]
    names = {subject: None}
    if connected:
        pair = connected[0]
        other = pair[1] if pair[0] == subject else pair[0]
        if len(connected) > 1 or any(other in p for p in edges if p != pair):
            return [], "uncertain"
        if any(_WITHDRAW.search(line.text) and any(n in line.text for n in pair) for line in lines):
            return [], "uncertain"
        if field == "alias":
            return [edges[pair].key], "dependency"
        names[other] = edges[pair]
    claims = _claims(lines, names, field)
    if claims is None:
        return [], "uncertain"
    if not claims:
        return [], "no_signal"
    revisions = [claim for claim in claims if claim.changed]
    choices = revisions or claims
    if len({c.value for c in choices}) != 1 or len({c.value for c in claims}) > 2:
        return [], "uncertain"
    if revisions and len({c.line.note for c in claims}) > 1:
        return [], "uncertain"
    replaced = {c.replaced for c in revisions if c.replaced}
    if replaced and (len(replaced) > 1 or any(c.value not in replaced | {choices[0].value} for c in claims)):
        return [], "uncertain"
    proof = next((c for c in choices if not c.support), choices[0])
    if proof.support and proof.support != proof.line.key:
        return [proof.line.key, proof.support], "dependency"
    return [proof.line.key], "owner"


def _standalone_residence(evidence: dict, proof: list[str], subject: str, field: str) -> bool:
    """Require one direct self-contained user assertion, including the text after the value.

    The general extractor splits on sentence boundaries. Its first fragment alone
    cannot authorize a promotion when a later clause qualifies or denies it.
    """
    if len(proof) != 1:
        return False
    rows = evidence[proof[0]].source["utterances"]
    speakers = [entry["text"] for entry in rows if entry.get("speaker") == "user"]
    if len(speakers) != 1 or "\n" in speakers[0] or "\r" in speakers[0]:
        return False
    raw = normalize("NFKC", speakers[0]).replace("’", "'").strip()
    statement = " ".join(raw.rstrip(".。!").split())
    normalized = statement.casefold()
    if not normalized or _UNSAFE.search(normalized) or _WITHDRAW.search(normalized):
        return False
    match = _predicate(subject, field).fullmatch(normalized)
    if not match or len(normalized) != len(statement):
        return False
    value = statement[match.start("value"):].strip()
    # Location noun phrases only. Prefer leaving the existing order unchanged
    # to assigning a location based on an embedded story or trailing condition.
    if not re.fullmatch(r"[\w'\- ]{1,64}", value) or not any(c.isalpha() for c in value):
        return False
    if re.search(r"[\u3400-\u9fff]", value):
        if re.search(r"[的是否假没才了过]|(?:已|尚|还|曾|将|再|只|前|后|待|正)[\u3400-\u9fff]", value):
            return False
        return len(value) <= 4 or bool(re.fullmatch(r"[\w-]{1,30}[省市县区镇乡村城路街巷弄号室楼座层]", value))
    words = value.split()
    return len(words) == 1 or (
        len(words) <= 6 and all(word[0].isupper() or word[0].isdigit() for word in words)
    )


def enhance_candidates(query: str, evidence: dict, candidate_ids: list[str]) -> tuple[list[str], str]:
    """Move a supported proof to the front, keeping the rest in base order."""
    base = list(candidate_ids)
    if len(base) < 2 or len(set(base)) != len(base) or not isinstance(query, str) or not (target := _question(query)):
        return base, "unsupported"
    subject, field = target
    if not subject or subject in {"it", "this", "that", "he", "she", "they", "他", "她", "它", "这个", "那个"}:
        return base, "unsupported"
    if field in _PLACE_NOUN and subject in {"you", "你", "您", "他们", "她们", "你们"}:
        return base, "unsupported"
    lines = _lines(evidence, base, bool(_PERSONAL.search(_clean(query))))
    if lines is None:
        return base, "uncertain"
    proof, reason = _resolve(lines, subject, field)
    if not proof:
        return base, reason
    if field in _PLACE_NOUN and not _standalone_residence(evidence, proof, subject, field):
        return base, "uncertain"
    ranked = proof + [key for key in base if key not in proof]
    return ranked, reason if ranked != base else "unchanged"
