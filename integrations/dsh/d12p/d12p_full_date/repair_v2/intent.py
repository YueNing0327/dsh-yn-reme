"""Conservative eligibility for optional extra searches, never a prompt rewrite."""
from __future__ import annotations

import re
import unicodedata

_QUESTION = re.compile(
    r"\b(?:who|what|whom|whose|which|how|where|why|when|whether)\b|"
    r"(?:多少|几[个次天周年月日点时号]|哪[个些里天年月日种位边]|何[时处人事]|什么|为啥|怎样|怎么|"
    r"是否|有没有|能不能|可不可以|记不记得|还记得|对不对|是不是|谁)")
_REQUEST = re.compile(
    r"\b(?:remind|remember|recall|compare|summarize|summarise|find|look up|tell|show|list|check)\b|"
    r"帮我|提醒|回忆|告诉|查[找看一]|找[出一]|对比|总结|列[出一]|确认|核对")
_POLAR = re.compile(
    r"^(?:am|are|is|was|were|did|do|does|have|has|had|can|could|would|will|should|may|must)\b|[吗么呢]$")

# Social language alone does not establish a request to search personal history.
# No event names, item types, dates or benchmark-specific wording.
_SOCIAL = re.compile(
    r"^(?:hi|hey|hello|thanks|thank you|morning|good (?:morning|evening|night|afternoon)|"
    r"how (?:are you|is it going)|what'?s up|please|你好|您好|嗨|在吗|在不在|在么|"
    r"早|早上好|午安|晚安|晚上好|谢谢|最近好吗|最近怎么样)[啊呀呢吗~!,.，。 ]*$")


def intention(question):
    text = unicodedata.normalize("NFKC", question).casefold().strip()
    explicit = text.endswith("?")
    sentence = text.strip(" \t\r\n!?.,。…")
    if not sentence or _SOCIAL.fullmatch(sentence):
        return False, "social_or_empty"
    if explicit or _QUESTION.search(sentence) or _REQUEST.search(sentence) or _POLAR.search(sentence):
        return True, "question_or_request"
    return False, "no_explicit_query"
