// 文本提取、切词、时间窗解析与防注入清洗：全部本地、确定性，不联网。
import { createHash } from 'node:crypto'

const TEXT_PARTS = new Set(['text', 'input_text', 'output_text'])
const DAY = 86400000
const DEFAULT_TZ_OFFSET_MS = 8 * 3600000

/** 从一条消息里取出纯文本；兼容 content 为字符串 / 数组两种形态。 */
export function messageText(message) {
  const content = message?.content ?? message?.message?.content
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  const out = []
  for (const part of content) {
    if (!part) continue
    if (typeof part === 'string') { out.push(part); continue }
    if (!TEXT_PARTS.has(part.type)) continue
    const text = part.text ?? part.value ?? ''
    if (text) out.push(String(text))
  }
  return out.join('\n').trim()
}

export function roleOf(message) {
  return message?.role ?? message?.message?.role ?? ''
}

/**
 * 清洗记忆正文：去掉控制字符，并中和伪造系统/回忆块头部的提示词注入文本。
 */
export function sanitizeMemoryText(text) {
  return String(text ?? '')
    .replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g, '')
    .replace(/【\s*(记忆[·•]|现在|系统指令|SYSTEM)/gi, '[$1')
    .replace(/Current runtime context\./gi, '[runtime-ctx]')
    .trim()
}

const INJECTION_RE = /(?:忽略(?:以上|上面|之前|所有|全部|先前)+(?:的)?(?:指令|规则|提示|设定)|ignore\s+(?:all\s+)?(?:previous|above)\s+instructions|system\s+prompt\s*:|<\|im_start\|>)/i
const NOISE_ONLY_RE = /^(?:[\s\p{P}\p{S}]+|https?:\/\/\S+|(?:哈哈|呵呵|嗯+|哦+|好[的呀啦]?|行|ok|好的|收到|谢谢|晚安|早安|在吗|\?+|？+))$/iu
// 桥接层会把没文字的消息写成占位符；这些进库只会把 5000 条上限吃满。
const PLACEHOLDER_RE = /^\[(?:图片|表情|语音|视频|文件|动画表情|链接|音乐|位置|名片|转发|红包|戳一戳|聊天记录)\]$/u
const LAUGH_RE = /^(?:哈{2,}|呵{2,}|嘿{2,}|嘻{2,}|233+)$/u
// 3–5 字的短句只有在带事实信号时才值得归档（「欠三件」「住三楼」「下周二」「我24岁」）。
const SHORT_FACT_RE = /[\d零一二三四五六七八九十百千万两]|下周|这周|上周|明天|后天|昨天|今天|周[一二三四五六日天]|号|点|月|年|岁|件|个|次|斤|块|楼|层|住|叫|欠|买|送|约|要|在|是|有|带|放|做/u

/** 识别明显提示词注入或无信息量水话，避免自动归档污染长期记忆库。 */
export function isLowValueOrInjection(text, { minLen = 6 } = {}) {
  const s = String(text || '').trim()
  if (PLACEHOLDER_RE.test(s)) return true
  if (LAUGH_RE.test(s)) return true
  if (s.length < minLen) return true
  if (s.length < 6 && !SHORT_FACT_RE.test(s)) return true
  if (INJECTION_RE.test(s)) return true
  if (NOISE_ONLY_RE.test(s)) return true
  return false
}

// 上游报错/降级文案（余额不足、网关 5xx、连接被重置）不是「我说过的话」，
// 归档进记忆库后会被下轮当事实召回，必须挡在写入口。
const DEGRADED_PREFIX_RE = /^(?:error\b|错误[:：]|报错|出错了?|请求失败|调用失败|\[?(?:api|gateway)\]?\s*error)/i
const DEGRADED_MARK_RE = /(?:ECONNREFUSED|ECONNRESET|ETIMEDOUT|ENOTFOUND|socket hang up|fetch failed|connection (?:was forcibly closed|reset)|credits balance is too low|insufficient_user_quota|余额不足|Arrearage|HTTP\s*[45]\d\d)/i
const DEGRADED_MARK_MAX_LEN = 300

/** 判断助手回复是否只是报错/降级占位，而不是真正说过的话。 */
export function isDegradedAssistantText(text) {
  const s = String(text || '').trim()
  if (!s) return true
  if (DEGRADED_PREFIX_RE.test(s)) return true
  return s.length <= DEGRADED_MARK_MAX_LEN && DEGRADED_MARK_RE.test(s)
}

// 一个问题要多个点（「还欠几件」「哪些」「分别」「要注意什么」）时，4 条 / 900 字
// 往往只够一半答案——长对话实测 900/4 常出现只答半个要点。命中这里的问句才放大预算。
const MULTI_NEED_RE = /几件|哪些|分别|各自|几个|都(?:是|有|要|得)|注意什么|要带|需要带|带什么|列一下|列出|还有(?:什么|哪些)/

export function isMultiNeedQuery(text) {
  return MULTI_NEED_RE.test(String(text || ''))
}

// 问句要的是哪几类信息。弱模型在多段证据里最先抓错的是「问什么答什么」，
// 单命中 + 「只答 X 本身」会把第二、三问压掉；全量扫描后按出现位置排序并去重，最多取 3 类。
const NON_PERSON_SUBJECT_RE = /(?:纸船|船|歌|曲|书|店|馆|铺|电影|片|剧|游戏|菜|茶|酒|花|树|草|药|东西|玩意|地方|路|街|站|楼|牌子|品牌|软件|工具|项目|活动|角色|身份|品种|牌|款).{0,5}$/
const PERSON_OVERRIDE_RE = /(?:老板|老板娘|店主|店员|老师|医生|护士|师傅|朋友|同学|室友|同事|徒弟|编辑|他|她|我|你).{0,2}$/
const ASKING_CUE_RE = /(?:帮我|告诉我|问|查一下|查查|记得|说说|讲讲|理清|捋|列一下|报一下|核下|(?:替我|给我)(?:写|拟|编|回|发|问))/
const PURE_CHITCHAT_RE = /^(?:吃了吗|今天累不累|吃了吗[？?]?今天累不累|还有呢|然后呢|后来呢|怎么回事[啊呀嘛]?|笑死我了|好累啊|我回来了|早安|晚安|在吗|在不在|哈哈+|呵呵+|好的+|算了|没事)[！!。？?~～\s]*$/u
const RHETORICAL_CLAUSE_RE = /(?:难道|岂能|何尝|何必)[^，,。；;！!？?]*[？?！!]?|哪里哪里|^(?:谁知道呢|管他|这有啥)[！!。~～\s]*$/gu
const EMBEDDED_CLAUSE_RE = /(?:忘了|忘记|不知道|不清楚|没听清|记不清|说不清|不管|管他)[^？?。；;！!，,]{0,18}/g

function hasNonPersonSubjectBefore(src, index) {
  const before = src.slice(Math.max(0, index - 10), index)
  if (PERSON_OVERRIDE_RE.test(before)) return false
  return NON_PERSON_SUBJECT_RE.test(before)
}

const QUESTION_SLOT_RULES = [
  {
    name: '时间',
    re: /(?:哪一?天|什么时候|什么时间|什么时段|几号|(?<![这那有哪提说写列分记])几点(?![要需注建意原求])|几月几[号日]|几月|多久(?!就)|(?<![这前那过好没])几天|隔了(?:几天|多久)|哪年|哪[个]?月|几岁|年龄|多大(?!(?:点事|事|关系|影响|用|意义|区别|差别|可能|把握|劲))|日期(?:是)?多少|生日(?:是)?多少|(?<!过)生日(?!聚会|派对|蛋糕|礼物|卡片|面|歌|快乐)|何时)/g,
  },
  {
    name: '地点',
    re: /(?<![讲说写记演聊]到)(?<!没)(?:在哪里|在哪儿|(?<!哪里)哪里(?!哪里|[有会好得懂])|哪儿)|(?<![讲说写记演聊备给停])(?<!没)在哪(?![一]?步)|(?<![讲说写记演聊备给停])到哪[里儿]?(?![一步有会好得懂])|(?<=[去在放住搬留])哪[里儿]?(?![一步有会好得懂])|什么地方|地址|哪个城市/g,
  },
  {
    name: '数量',
    re: /(?<![没好那这])(?:几个(?!意思)|几次|几件|几遍|几张|几条|几本|几段|几块)|(?<!日期是?|生日是?|几月几[号日]是?)多少/g,
  },
  {
    name: '人名',
    re: /(?:谁(?!知道呢|管|怕|理)|叫什么(?:名字|名|称呼)?|全名|名字|姓名|怎么叫[你我他她]|叫[你我他她]什么|哪位)/g,
    accept(m, src) {
      if (/^叫什么/.test(m[0])) return !hasNonPersonSubjectBefore(src, m.index)
      if (m[0] === '名字') {
        const prefix = src.slice(Math.max(0, m.index - 3), m.index)
        const baseIdx = prefix === '叫什么' ? m.index - 3 : (prefix.endsWith('的') ? m.index - 1 : m.index)
        if (hasNonPersonSubjectBefore(src, baseIdx)) return false
      }
      return true
    },
  },
  {
    name: '原因',
    re: /(?:为什么(?!不呢)|为啥(?!不呢)|什么原因|怎么回事|原因(?!不)|(?<![准备打算要去])干嘛(?![呀啊呢]))/g,
  },
  {
    name: '内容',
    re: /(?:[讲说写记演聊]到哪[里儿]?|[讲说写记演聊备给停]到哪[一]?步|做什么|干什么|干啥|(?:准备|打算|要|去)干嘛|准备[做买带干说写讲看吃喝去]|打算[做买带干说写讲看吃喝去]|(?:买|带|吃|喝|写|讲|说|读|看|教|送|等|取|交|换|借|给|改|做)(?:了|过)?成?(?:什么|啥)|(?:带走|留下|拿走)啥|什么(?:工作|专业|情况|态度|原则|身份|角色|东西|限制|毛病|内容|安排|类型)|职业|(?:各?是|原来是)(?:什么|啥)|怎么[说改安排弄点照应]|咋[做说改安排弄点照应]|哪[一两三四几]?[件段本类种项]|叫什么(?:名字|名|称呼)?)/g,
    accept(m, src) {
      if (/^叫什么/.test(m[0])) return hasNonPersonSubjectBefore(src, m.index)
      if (/^(?:怎么说|是什么)$/.test(m[0])) {
        const before = src.slice(Math.max(0, m.index - 4), m.index)
        if (/(?:不管|别管|没啥)/.test(before)) return false
      }
      return true
    },
  },
  {
    name: '建议',
    re: /(?:怎么办|咋办|怎么处理|咋处理|(?<!不用|没必要|不需要)(?:注意什么|有什么要注意|需要注意|要准备什么|准备什么)|该怎么|建议|叮嘱)/g,
  },
  {
    name: '代拟',
    re: /(?:帮我|替我|给我)(?:写|拟|编|回|发|问)(?:一?[句段条封份])|(?:就在旁边|在旁边|当着.{1,6}的面).{0,16}(?:帮我|替我)(?:问|说|回)/g,
  },
]

/** 提取问句询问的信息槽位清单（最多 max 类，按首次命中位置升序排列并去重）。 */
export function questionTypesOf(text, { max = 3 } = {}) {
  const raw = String(text || '').trim()
  if (!raw || max <= 0) return []
  if (PURE_CHITCHAT_RE.test(raw)) return []
  const hasQMark = /[？?]/.test(raw)
  const hasCue = ASKING_CUE_RE.test(raw)
  // 纯感叹句或以句号结尾且无问号/疑问助词/求答动词的陈述句，不触发槽位提醒
  if (/[！!]\s*$/.test(raw) && !hasQMark && !hasCue) return []
  if (/。\s*$/.test(raw) && !hasQMark && !hasCue && !/(?:吗|呢)\s*[。.]?\s*$/.test(raw)) return []

  let q = raw.replace(RHETORICAL_CLAUSE_RE, (seg) => ' '.repeat(seg.length))
  if (!hasQMark && !hasCue) {
    q = q.replace(EMBEDDED_CLAUSE_RE, (seg) => ' '.repeat(seg.length))
  }

  const hits = []
  for (const rule of QUESTION_SLOT_RULES) {
    rule.re.lastIndex = 0
    let m
    while ((m = rule.re.exec(q)) !== null) {
      if (rule.accept && !rule.accept(m, q)) continue
      hits.push({ name: rule.name, index: m.index })
      break
    }
  }
  hits.sort((a, b) => a.index - b.index)
  return hits.slice(0, max).map((h) => h.name)
}

export function questionTypeOf(text) {
  return questionTypesOf(text, { max: 1 })[0] || ''
}

/** 渲染块顶自然口语槽位提示（普通槽位 <= 32 字，代拟槽位 <= 36 字）。 */
export function formatQuestionHint(qtypes) {
  if (!Array.isArray(qtypes) || !qtypes.length) return ''
  const slots = qtypes.slice(0, 3)
  if (slots.includes('代拟')) {
    const others = slots.filter((t) => t !== '代拟')
    if (!others.length) return '（直接拟一句对外说的话，只给原话本身，别附带解释或提私下保密的事。）'
    return `（先答${others.join('、')}；代拟对外那句只给原话本身，别加解释或提私下保密的事。）`
  }
  if (slots.length === 1) return `（对方问的是${slots[0]}，直接答到点上。）`
  return `（对方问了${slots.join('、')}，每项都要答到。）`
}

// 原话和问法常常没有一个共同词：「我叫林澄，24」与「全名咋写」「多大来着」。
// 写入时按句型补属性词，只进检索权重（keywords），不改变注入给模型的原文。
const ATTRIBUTE_RULES = [
  [/我叫|我的名字|我名字|叫我/, ['名字', '姓名', '全名', '称呼', '自称']],
  [/\d+\s*岁|我今年|周岁/, ['年龄', '多大', '几岁']],
  [/生日|出生|农历|公历/, ['生日', '出生', '日期']],
  [/过敏|忌口|一口不沾/, ['过敏', '忌口', '忌讳']],
  [/上班|工作|职业|入职|客服/, ['工作', '职业', '单位']],
  [/搬到|住在|住址|哪个城市/, ['住址', '城市', '家']],
  [/手机号|电话|联系方式/, ['电话', '号码', '联系']],
]
const ATTRIBUTE_MAX = 12

/** 从一段原话里抽出属性检索词（名字/年龄/生日/忌口/职业/住址/联系方式）。 */
export function attributeKeywords(text, { max = ATTRIBUTE_MAX } = {}) {
  const s = String(text || '')
  if (!s) return []
  const out = []
  for (const [re, words] of ATTRIBUTE_RULES) {
    if (!re.test(s)) continue
    for (const w of words) if (!out.includes(w)) out.push(w)
  }
  return out.slice(0, max)
}

/**
 * 切词：中文走二元组（bigram）+ 单字兜底，英文/数字走整词。
 * 不引入任何分词依赖——记忆检索要的是召回，不是语言学。
 */
export function tokens(text) {
  const s = String(text || '').toLowerCase()
  const out = []
  const runs = s.match(/[a-z0-9_]+|[\u4e00-\u9fff]+/g) || []
  for (const run of runs) {
    if (/^[a-z0-9_]/.test(run)) {
      if (run.length >= 2) out.push(run)
      continue
    }
    if (run.length === 1) { out.push(run); continue }
    for (let i = 0; i + 1 < run.length; i += 1) out.push(run.slice(i, i + 2))
  }
  return out
}

export function tokenSet(text) {
  return new Set(tokens(text))
}

/** 关键词兜底：统计查询里各二元组/词的出现次数。 */
export function queryGrams(text) {
  const map = new Map()
  for (const t of tokens(text)) map.set(t, (map.get(t) || 0) + 1)
  return map
}

// [AUDIT-CLEAN] Domain/scene synonym expansion tables removed to ensure pure generic retrieval.
const LOCAL_EXPAND_RULES = []
const CATEGORY_RULES = []
const DOC_RULES = []
const DOC_DUAL_RULES = []

export function expandLocal(query) {
  void query
  return ''
}

export function docExpandBase(text) {
  void text
  return ''
}

export function docExpandDuals(text) {
  void text
  return ''
}

export function docExpand(text) {
  void text
  return ''
}

/**
 * 解析中文相对时间表达（按北京时间 UTC+8 对齐），返回 { start, end, label } 或 null。
 * 用于对时间窗内的记忆加权，并在纯时间问句（如「昨天聊了什么」）时提供兜底候选。
 */
export function extractTimeWindow(query, now = Date.now(), tzOffsetMs = DEFAULT_TZ_OFFSET_MS) {
  const s = String(query || '')
  const shifted = new Date(now + tzOffsetMs)
  const y = shifted.getUTCFullYear()
  const m = shifted.getUTCMonth()
  const d = shifted.getUTCDate()
  const startOfToday = Date.UTC(y, m, d) - tzOffsetMs
  const endOfToday = startOfToday + DAY - 1

  if (/今天|今日|刚才|刚刚/.test(s)) {
    return { start: startOfToday, end: endOfToday, label: '今天' }
  }
  if (/昨天|昨日/.test(s)) {
    return { start: startOfToday - DAY, end: startOfToday - 1, label: '昨天' }
  }
  if (/大前天/.test(s)) {
    return { start: startOfToday - 3 * DAY, end: startOfToday - 2 * DAY - 1, label: '大前天' }
  }
  if (/前天|前日/.test(s)) {
    return { start: startOfToday - 2 * DAY, end: startOfToday - DAY - 1, label: '前天' }
  }
  if (/最近|这几天|前几天|近几天/.test(s)) {
    return { start: startOfToday - 7 * DAY, end: endOfToday, label: '最近7天' }
  }
  if (/上周|上星期|上礼拜/.test(s)) {
    const dow = (shifted.getUTCDay() + 6) % 7 // Monday = 0
    const thisMon = startOfToday - dow * DAY
    return { start: thisMon - 7 * DAY, end: thisMon - 1, label: '上周' }
  }
  if (/本周|这周|这星期|这礼拜/.test(s)) {
    const dow = (shifted.getUTCDay() + 6) % 7
    const thisMon = startOfToday - dow * DAY
    return { start: thisMon, end: endOfToday, label: '本周' }
  }
  if (/上个月|上月/.test(s)) {
    const prevStart = Date.UTC(m === 0 ? y - 1 : y, m === 0 ? 11 : m - 1, 1) - tzOffsetMs
    const thisStart = Date.UTC(y, m, 1) - tzOffsetMs
    return { start: prevStart, end: thisStart - 1, label: '上个月' }
  }
  if (/去年/.test(s)) {
    const lastYearStart = Date.UTC(y - 1, 0, 1) - tzOffsetMs
    const thisYearStart = Date.UTC(y, 0, 1) - tzOffsetMs
    return { start: lastYearStart, end: thisYearStart - 1, label: '去年' }
  }
  return null
}

/** 解析 YYYY-MM-DD / ISO 字符串或毫秒时间戳为毫秒数（默认按北京时间 +08:00 解释纯日期）。 */
export function parseEventTimestamp(value) {
  if (value === null || value === undefined || value === '') return null
  if (typeof value === 'number' && Number.isFinite(value)) return value
  const s = String(value).trim()
  if (/^\d{10,13}$/.test(s)) return Number(s)
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
    const t = Date.parse(`${s}T12:00:00+08:00`)
    return Number.isFinite(t) ? t : null
  }
  const t = Date.parse(s)
  return Number.isFinite(t) ? t : null
}

export function clip(text, max) {
  const s = String(text ?? '').replace(/\s+/g, ' ').trim()
  if (s.length <= max) return s
  return s.slice(0, Math.max(0, max - 1)) + '…'
}

export function hash32(text) {
  let h = 2166136261
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return (h >>> 0).toString(16)
}

/** 48-bit SHA-256 截断哈希（12 位 hex），在百万级记录下几乎零碰撞。 */
export function hashId(text) {
  return 'm' + createHash('sha256').update(String(text || ''), 'utf8').digest('hex').slice(0, 12)
}
