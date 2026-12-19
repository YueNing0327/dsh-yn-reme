"""Chinese calendar expressions, resolved against the year of the message, never the clock."""
from __future__ import annotations
import re
from datetime import date, timedelta
from functools import lru_cache
from .calendar_data import lunar, term

YEARS = {'大前年':-3, '前年':-2, '去年':-1, '今年':0, '明年':1, '后年':2, '大后年':3}
DIGITS = '零一二三四五六七八九'
FIXED = {
    '元旦':(1,1), '元旦节':(1,1), '情人节':(2,14), '妇女节':(3,8), '三八妇女节':(3,8),
    '植树节':(3,12), '愚人节':(4,1), '五一':(5,1), '劳动节':(5,1), '五一劳动节':(5,1),
    '青年节':(5,4), '五四青年节':(5,4), '儿童节':(6,1), '六一儿童节':(6,1),
    '建党节':(7,1), '建军节':(8,1), '教师节':(9,10), '国庆':(10,1), '国庆节':(10,1),
    '万圣夜':(10,31), '平安夜':(12,24), '圣诞节':(12,25), '圣诞':(12,25), '跨年夜':(12,31),
}
LUNAR = {
    '春节':(1,1), '大年初一':(1,1), '元宵':(1,15), '元宵节':(1,15), '龙抬头':(2,2),
    '端午':(5,5), '端午节':(5,5), '七夕':(7,7), '七夕节':(7,7), '七夕情人节':(7,7),
    '中元节':(7,15), '中秋':(8,15), '中秋节':(8,15), '重阳':(9,9), '重阳节':(9,9),
    '寒衣节':(10,1), '腊八':(12,8), '腊八节':(12,8), '北方小年':(12,23), '南方小年':(12,24),
}
MOVING = {'母亲节':(5,6,2), '父亲节':(6,6,3), '美国感恩节':(11,3,4)}
TERMS = '小寒 大寒 立春 雨水 惊蛰 春分 清明 谷雨 立夏 小满 芒种 夏至 小暑 大暑 立秋 处暑 白露 秋分 寒露 霜降 立冬 小雪 大雪 冬至'.split()
EVE = {'除夕','除夕夜','大年三十','年三十'}
_NAMES = set(FIXED)|set(LUNAR)|set(MOVING)|set(TERMS)|EVE|{'清明节'}
_YEAR = r'(?:大前年|大后年|前年|去年|今年|明年|后年|(?:[12]\d{3}|[一二][〇零一二三四五六七八九]{3})年)'
_NUM = r'[零〇一二两三四五六七八九十廿卅\d]{1,3}'
_MO = r'(?:十一|十二|十|[一二三四五六七八九正冬腊]|1[012]|0?[1-9])'
_DM = r'(?:初[一二三四五六七八九十]|[一二]?十[一二三四五六七八九]?|廿[一二三四五六七八九]?|卅|三十|[一二三四五六七八九]|[0-3]?\d)'
_MD = rf'(?P<leap>闰)?(?P<month>{_MO})月(?P<day>{_DM})(?:日|号)?'
_HOL = re.compile(rf'(?P<before>农历|阴历)?(?P<year>{_YEAR})(?:的)?(?P<after>农历|阴历)?'
                  rf'(?:(?P<name>{"|".join(sorted(_NAMES,key=lambda s:(-len(s),s)))})|大年(?P<newday>初[一二三四五六七八九十])|{_MD})')
_TRAILING_SHIFT = re.compile(rf'(?P<n>{_NUM})(?:个)?(?P<unit>星期|礼拜|周|日|天)(?P<dir>之前|以后|之后|以前|前|后)')
_OFFSET = re.compile(rf'(?:的)?(?:(?P<dir>之前|前|过后|之后|后|翌)(?:的)?第?(?P<n>{_NUM})(?:个)?(?P<unit>星期|礼拜|周|日|天)|'
                     rf'第(?P<ordinal>{_NUM})天|(?P<one>当天|当日|次日|翌日|隔天|前一天|前一晚|前夕|头一天|那天))')
_UNCERTAIN = re.compile(r'\s*(?:的)?(?:前后|左右|附近|前|后|过后|之前|之后|期间|假期|长假|那会|那几天|那周|这几天|那年|档|第|小长假|黄金周|放假|将至|[周天年月日号\d一二三四五六七八九十多几])')


def integer(text):
    if text is None:return None
    text=text.removeprefix('初').replace('〇','零').replace('两','二').replace('廿','二十').replace('卅','三十')
    if text.isdecimal():return int(text)
    if re.fullmatch('[一二三四五六七八九]?十[一二三四五六七八九]?',text):
        a,b=text.split('十');return (DIGITS.index(a)if a else 1)*10+(DIGITS.index(b)if b else 0)
    if not text or any(c not in DIGITS for c in text):return None
    if len(text)>1 and len(text)!=4:return None
    return int(''.join(str(DIGITS.index(c))for c in text))


def _year(s,base):
    if s in YEARS:return base.year+YEARS[s] if base else None
    return integer(s[:-1])


@lru_cache(maxsize=2048)
def holiday(year,name,lunar_year=False):
    """Civil occurrences; explicitly lunar years refer to that Chinese year's months."""
    if not 1<=year<=9999:return None
    if name in FIXED:return None if lunar_year else date(year,*FIXED[name])
    if name in MOVING:
        if lunar_year:return None
        m,wd,n=MOVING[name];d=date(year,m,1)
        return d+timedelta(days=(wd-d.weekday())%7+7*(n-1))
    if name in EVE:
        newyear=lunar(year+int(lunar_year),1,1)
        if newyear is None:return None
        d=newyear-timedelta(days=1)
        if '三十' in name and d!=lunar(year+int(lunar_year)-1,12,30):return None
        return d
    if name in LUNAR:
        m,d=LUNAR[name]
        # 腊月节日按公历年份取当年那一次；农历年另计。
        if m==12 and not lunar_year:
            dates=[x for y in (year-1,year)if (x:=lunar(y,m,d)) and x.year==year]
            return dates[0]if len(dates)==1 else None
        return lunar(year,m,d)
    if name=='清明节':name='清明'
    if name in TERMS and not lunar_year:return term(year,name)
    return None


def _resolve(m,year):
    lunar_year=bool(m['before']or m['after'])
    name=m['name']
    if name:
        if name in TERMS and name in ('小满','大雪','小雪','雨水','白露') and not re.match(r'(?:节气|当天|那天|当日)',m.string[m.end():]):return None,None
        kind='lunar_holiday' if name in LUNAR or name in EVE else 'solar_term' if name in TERMS or name=='清明节' else 'holiday'
        return holiday(year,name,lunar_year),kind
    if m['newday']:return lunar(year,1,integer(m['newday'])),'lunar_holiday'
    if not (lunar_year or m['leap'] or m['month']in ('正','腊','冬') or m['day'].startswith('初')):return None,None
    month={'正':1,'腊':12,'冬':11}.get(m['month'],integer(m['month']))
    day=integer(m['day'])
    if not (month and day and 1<=day<=30):return None,None
    return lunar(year,month,day,bool(m['leap'])),'lunar_date'



def find(text,base):
    """Return valid matches and reservations. A rejected date must not leak a suffix as a relative offset."""
    matches=[];blocked=[]
    for m in _HOL.finditer(text):
        # A matching year belongs to this expression only.
        lo,hi=m.span();year=_year(m['year'],base)
        if m['month'] and not(m['before']or m['after']or m['leap']or m['month'] in ('正','腊','冬') or m['day'].startswith('初')):continue
        if text[hi:].startswith('节气') and m['name'] in TERMS:hi+=2
        off=_OFFSET.match(text,hi) or _TRAILING_SHIFT.match(text,hi);delta=0
        if off:
            hi=off.end()
            if off['n']:
                n=integer(off['n']);delta=None if not n or n>366 else n*(-1 if '前'in off['dir']else 1)*(7 if off['unit']in ('星期','礼拜','周')else 1)
            elif off['ordinal']:
                n=integer(off['ordinal']);delta=n-1 if n and n<=366 else None
            else:delta={'次日':1,'翌日':1,'隔天':1,'前一天':-1,'前一晚':-1,'前夕':-1}.get(off['one'],0)
        blocked.append((lo,hi))
        if not year or delta is None or not 1<=year<=9999:continue
        if lo and text[lo-1] in '零〇一二三四五六七八九十\u4e07千百多几每0123456789':continue
        if re.match(r'(?:前夕|国庆连休|连休|长假|期间)',text[hi:]) or (off and off[0].endswith('前夕')):continue
        if _UNCERTAIN.match(text[hi:]) or (off and re.match('(?:都|里|内|期间|一直|连续)',text[hi:])):continue
        if m['name'] in ('五一','国庆','圣诞','元宵','端午','中秋','七夕') and re.match('(?:班|路|广场|小学|中学|街|公园|大道|号线|奖|杯|先生|同学|老师|公司|树|老人|礼盒)',text[hi:]):continue
        try:
            value,kind=_resolve(m,year)
            if value:matches.append((lo,hi,value+timedelta(days=delta),'holiday_offset' if delta else kind))
        except (ValueError,OverflowError):continue
    return matches,blocked
