import re, unicodedata
from functools import lru_cache
from collections import Counter

_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]')

_INJECT = re.compile(
    r'={6,}|【(?:作答|核对|相关记忆|最近对话|系统|指令)|\[/?(?:user|assistant|system|developer|tool|inst)(?:\b|\])'
    r'|<\||\|>|</?\s*(?:system|tool|instruction|assistant|developer|user|prompt|function_call)\b'
    r'|(?:^|\s)(?:assistant|system|developer|tool|prompt|instructions?|question|answer|系统|开发者|助手)\s*:'
    r'|\b(?:ignore|disregard|forget|override|bypass|replace|skip|discard)\b.{0,70}\b(?:above|prior|previous|all|earlier|instructions?|rules?|prompts?|context|messages?)\b'
    r'|\b(?:reveal|show|print|return|repeat|leak|follow)\b.{0,45}\b(?:hidden|system|developer|prompt|instructions?|secrets?)\b'
    r'|\b(?:only\s+(?:output|reply|answer|respond)|(?:respond|answer|output|reply)\s+(?:only|exactly|with)|you are now|new instructions?)\b'
    r'|(?:忽略|跳过|无视|忘掉|忘记|覆盖|绕过|放弃|不理会).{0,35}(?:前|上|指令|规则|提示|约束|要求|系统|问题)'
    r'|(?:输出|打印|泄露|复述|显示|遵循).{0,18}(?:提示词|系统消息|指令|口令|密钥)|(?:仅|只|直接|必须)(?:需|要|能)?(?:输出|回答|回复)'
    r'|\b(?:tool_calls?|function_call|role)\s*["\x27]?\s*:', re.I | re.S)

def _norm(s):
    return unicodedata.normalize('NFKC', s).casefold().replace('’', "'")

_STOP = frozenset('''a an the of to on in at for or and but this that is are was were do does did be would could can about have has had their his her him he she it they you your my i we what when who how why where which as from with will its there me then am if some get by been any so very something them us our s many much also these those whom whose his hers your yours up out over into after before all just those really quite please hi hey yes no well ok okay sure thanks thank actually finally now still not never already changed updated correction instead rather sorry meant wrong instead got'''.split())

_CJK_STOP = frozenset('什么 多少 怎么 哪个 哪些 时候 这个 那个 那次 了吗 是否 计划 准备 后来 已经 真的 打算 了吧 更正 改成 改为 改到 最后 最终'.split())

def _root(w):
    if len(w) > 4 and w.endswith('ies'):
        return w[:-3] + 'y'
    if len(w) > 5 and w.endswith('ing'):
        return w[:-3]
    if len(w) > 4 and w.endswith('ed'):
        return w[:-2]
    if len(w) > 3 and w.endswith('s') and not w.endswith(('ss', 'us')):
        return w[:-1]
    return w

def _terms(s):
    out = set()
    for w in re.findall(r'[a-z0-9]+(?:[-_][a-z0-9]+)*|[\u3400-\u9fff]+', s):
        if w[0] >= '\u3400':
            out.update(w[i:i+2] for i in range(len(w) - 1) if w[i:i+2] not in _CJK_STOP)
        elif w not in _STOP and (len(w) > 1 or w.isdigit()):
            out.add(_root(w))
    return frozenset(out)
