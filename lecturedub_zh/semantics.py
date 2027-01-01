"""Bilingual checks of explicit facts. These never consume a TTS transcript."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
from itertools import pairwise
import math
import re

from .notation import (
    CARDINAL,
    ORDINAL,
    UNITS,
    _GREEK,
    _INTERVAL,
    _TENS,
    ambiguous_entries,
    arithmetic,
    formulas,
    linear_fractions,
    number,
    signed_sequence,
    technical_spans,
    verbal_math,
    ungroup,
    without_code,
)


# Longest phrases win. The same relation may swap operands in a fluent translation.
_RELATIONS = {
    "<=": (
        "<=",
        "≤",
        "less than or equal to",
        "not greater than",
        "no more than",
        "at most",
        "小于或等于",
        "小于等于",
        "不大于",
        "不超过",
        "最多",
        "至多",
    ),
    ">=": (
        ">=",
        "≥",
        "greater than or equal to",
        "not less than",
        "no less than",
        "no fewer than",
        "no smaller than",
        "at least",
        "大于或等于",
        "大于等于",
        "不小于",
        "不少于",
        "至少",
        "不低于",
    ),
    "<": ("<", "less than", "smaller than", "fewer than", "小于", "低于", "少于", "不到"),
    ">": (">", "greater than", "larger than", "more than", "大于", "高于", "多于", "超过", "不止"),
    "!=": (
        "!=",
        "≠",
        "does not equal",
        "isn't equal to",
        "isn’t equal to",
        "not equal to",
        "不等于",
        "不相等",
        "不等",
    ),
    "=": ("==", "=", "equals", "is equal to", "等于"),
}
_REL_VALUE = {phrase: op for op, names in _RELATIONS.items() for phrase in names}
_RELATION = re.compile(
    "|".join(
        r"(?<![A-Za-z])" + re.escape(p) + r"(?![A-Za-z])"
        if p[0].isascii() and p[0].isalpha()
        else re.escape(p)
        for p in sorted(_REL_VALUE, key=len, reverse=True)
    ),
    re.I,
)
_CARD = {word: number(str(i)) for i, word in enumerate(CARDINAL)}
_CN = r"零〇一二两三四五六七八九十百千万亿"
_VALUE = rf"(?:\d+\s*/\s*\d+|[{_CN}]+分之[{_CN}]+|[-−]?\d+(?:\.\d+)?|负?[{_CN}]+(?:点[{_CN}]+)?|{'|'.join(CARDINAL)}|[A-Za-zα-ω][0-9]*)"
_LEFT = re.compile(
    rf"(?<![A-Za-z0-9_'’.-])({_VALUE})\s*(?:is|are|must be|should be|为|应当|必须|应)?\s*$", re.I
)
_RIGHT = re.compile(rf"^\s*(?:为|某个|是)?\s*({_VALUE})(?![A-Za-z0-9_])", re.I)
_COMPARATIVE = re.compile(
    rf"(?<![A-Za-z0-9_])({_VALUE})?\s*比\s*({_VALUE})(?:比特|个)?(?:略|要|还|更)?([小大少多])"
)
_KEYS = {
    "file": "文件名",
    "path": "路径",
    "option": "命令行选项",
    "code": "代码",
    "identifier": "标识符",
    "version": "版本号",
}
_UNIT_NAMES = {
    "percent": "%",
    "percentage points": "个百分点",
    "milliseconds": "ms",
    "millisecond": "ms",
    "seconds": "s",
    "second": "s",
    "kilograms": "kg",
    "kilogram": "kg",
    "kilometers": "km",
    "kilometer": "km",
    "kilometres": "km",
    "kilometre": "km",
    "kilometres per hour": "km/h",
    "kilometers per hour": "km/h",
    "meters per second": "m/s",
    "metres per second": "m/s",
    "megabits per second": "Mbps",
    "megabytes per second": "MB/s",
    "megabytes": "MB",
    "gigabytes": "GB",
    "hertz": "Hz",
    "kilohertz": "kHz",
    "megahertz": "MHz",
    "gigahertz": "GHz",
}
_ALIASES = {
    "千米": ("公里",),
    "千克": ("公斤",),
    "米每二次方秒": ("米每平方秒", "米每秒平方"),
}
_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_.])([-−]?\d+(?:\.\d+|(?:又\d+)?/\d+)?)\s*("
    + "|".join(
        map(re.escape, sorted(set(UNITS) | set(_UNIT_NAMES) | {"%", "％"}, key=len, reverse=True))
    )
    + r")(?![a-zA-Z])"
)
_FROM_TO = re.compile(rf"\bfrom\s+({_VALUE})\s+to\s+({_VALUE})(?![A-Za-z0-9_]|\.\d)", re.I)
_ZH_FROM_TO = re.compile(
    rf"(?:从|由)\s*({_VALUE})\s*(?:增加|减少|上升|下降|增|升|降|减|变|调整|变化)?(?:到|为|至|成)\s*({_VALUE})"
)
_LIMIT = rf"(?:[-−]?\d+(?:\.\d+)?|负?[{_CN}]+(?:点[{_CN}]+)?)"
_LIMITS = re.compile(rf"({_LIMIT})\s*(?:[%％])?\s*[至到]\s*(?:百分之)?({_LIMIT})")
_POST_BOUND = re.compile(
    rf"(?<![\w.-])({'|'.join(CARDINAL)}|\d+(?:\.\d+)?)\s+or\s+(more|fewer|less)\b|"
    rf"(?<![\d.负{_CN}])(\d+(?:\.\d+)?|[{_CN}]+)\s*(?:个|次|种|条|项|位)?"
    r"(?:及以([上下])|或(?:更)?([多少]))",
    re.I,
)


HALF = re.compile(r"(?<![-.\w])half(?=\s+(?:of|the)\b)", re.I)


def half_count(text):
    return len(
        re.findall(
            rf"半(?!径)|一分为二|五成|(?<![\d.])(?:50%|0\.5|1/2)(?!\d)|(?<![{_CN}])二分之一(?![{_CN}])",
            _tight(without_code(text)),
        )
    )


def _value(s):
    if not s:
        return ""
    if "/" in s:
        return formulas(s)
    if s.lower() in _CARD:
        return _CARD[s.lower()]
    if re.fullmatch(r"[-−]?\d+(?:\.\d+)?", s):
        s = number(s)
    return s.replace("两", "二").replace("〇", "零")


# Compare explicitly stated poles, not the order in which clauses occur.
# Keep negation separate: "not increasing" need not mean "decreasing".
_AXES = (
    (
        "变化方向",
        re.compile(
            r"\b(increas(?:e[ds]?|ing)|ris(?:es?|ing)|grow(?:s|ing)?|go(?:es)? up)\b|"
            r"\b(?:decreas(?:e[ds]?|ing)|fall(?:s|ing)?|shrink(?:s|ing)?|"
            r"declin(?:e[ds]?|ing)|drop(?:s|ped|ping)?|go(?:es)? down)\b",
            re.I,
        ),
        re.compile(
            r"(递增|增加|增大|增长|上升|升高|变大|越[大高多])|递减|减少|减小|下降|降低|变小|越[小低少]"
        ),
    ),
    (
        "充分与必要条件",
        # “A necessary for B” can become “B sufficient for A”. The two
        # operands of an implication must be assessed together.
        re.compile(r"\b(?:(necessary)|sufficient)\b(?! (?:condition )?for\b| to\b)", re.I),
        re.compile(r"(必要(?:条件|的)|只有)|充分(?:条件|的)|只要"),
    ),
)
_DENIAL = re.compile(r"(?:\bnot(?: an?)?|\bnever|\bnon|n['’]t|不是|并非|非|不)[ -]*$", re.I)


def _assertions(words, text):
    result = {}
    for term in words.finditer(text):
        denial = _DENIAL.search(text, 0, term.start())
        start = denial.start() if denial else term.start()
        result[term[1] is not None, bool(denial)] = text[start : term.end()]
    return result


_LABEL = re.compile(r"(?<![A-Za-z0-9_])[A-Za-zα-ωΑ-Ω][A-Za-z0-9_]*")
_SCALAR = re.compile(
    rf"(?<![\d._A-Za-z])(?<!e[+-])(?:[-−]?\d+(?:\.\d+)?(?!\d|e[+-]?\d|\.\d)|"
    rf"{'|'.join(CARDINAL)}\b)|负?[{_CN}]+(?:点[{_CN}]+)?",
    re.I,
)
_CLAUSE = re.compile(r"[,，;；。]|\b(?:and|but|while|whereas|as)\b|[而但和与]", re.I)
_POSITION = re.compile(
    rf"\b({'|'.join(ORDINAL)}|\d+(?:st|nd|rd|th)) (row|column)\b|"
    rf"第\s*(\d+|[{_CN}]+)\s*([行列])",
    re.I,
)
_OWNER = re.compile(
    r"(?<![a-z0-9_])([a-z]\d*)\s*(?:=|equals|is|was|(?:would|will|must|should|happened to) be|"
    r"(?:正好|恰好|刚好|碰巧|就)?(?:是|为|等于))\s*[(（]\s*$",
    re.I,
)


def _sequences(text):
    """Group adjacent, explicitly enumerated values; never treat arithmetic as a list."""
    values = []
    start = stop = 0
    for match in _SCALAR.finditer(text):
        sep = text[stop : match.start()].strip()
        if values and not re.fullmatch(r"(?:,\s*)?and|[,，、和与及]", sep, re.I):
            if len(values) > 1:
                yield start, tuple(values)
            values = []
        if not values:
            start = match.start()
        values.append(_value(match[0]))
        stop = match.end()
    if len(values) > 1:
        yield start, tuple(values)


def _components(text):
    """When every list has an explicit matrix position, keep it attached."""
    rows = []
    for m in _POSITION.finditer(text):
        if m[3]:
            rows.append(m[4] + _value(m[3]))
        else:
            ordinal = m[1].lower()
            index = str(ORDINAL.index(ordinal)) if ordinal in ORDINAL else ordinal[:-2]
            rows.append(("行" if m[2].lower() == "row" else "列") + _value(index))
    plain = _POSITION.sub(" # ", text)
    entries, owners = [], Counter()
    for start, values in _sequences(plain):
        entries.append(values)
        if m := _OWNER.search(plain, 0, start):
            owners[m[1], values] += 1
    indexed = Counter(zip(rows, entries)) if len(rows) == len(entries) else None
    return Counter(entries), indexed, owners


# A list can survive verbatim inside an invented calculation. Look for
# explicit binary operations, not punctuation, signed entries or the 和
# joining the final two components. A paraphrase is possible, so ask for
# review instead of changing a verb in an existing translation.
_CALCULATIONS = (
    (
        r"\+|\b(?:plus|add(?:s|ed|ing|ition)?|sums?|total|combin(?:e[ds]?|ing)|put together)\b",
        r"相加|(?<!增)加(?:到|在|上)|求和|之和",
        "加",
    ),
    (
        r"(?:\d|\)|\b[a-z])\s*[-−]\s*(?:\d|\(|[a-z]\b)|"
        r"\b(?:minus|subtract\w*|less|differences?|remove\w*)\b",
        r"相减|减去|之差",
        "减",
    ),
    (
        r"[×*]|\b(?:times|multipl\w*|products?|scaled?|dot|cross|twice|doubled?|tripled?|factor of)\b",
        r"相乘|乘以|之积|[点叉]乘",
        "乘",
    ),
    (r"[/÷]|\b(?:over|divid\w*|division|quotients?|ratios?|per)\b", r"相除|除以|之商", "除以"),
)


def _extra_assignments(en, zh):
    """Look for invented numeric labels, even when every source number survived."""
    assigned = {}
    for m in re.finditer(r"(?:为|是|等于|对应|[:：=])\s*", zh):
        value = _SCALAR.match(zh, m.end())
        if value and re.match(r"\s*(?:$|[，。？！、,；;!?]|\.(?!\d))", zh[value.end() :]):
            assigned[_value(value[0])] = value[0]
    # A single implicit quantity can be idiomatic (e.g. "vanishes" → "为零").
    # Even if every source number licensed a different value, would it suffice?
    if len(assigned) < 2:
        return None
    source = _SCALAR.findall(en)
    new = assigned.keys() - {_value(x) for x in source}
    if len(new) < 2:
        return None
    words = re.findall(r"[a-z]+", en.lower())
    if len(assigned) > len(source) + sum(w in _TENS or w in ORDINAL for w in words):
        return "、".join(raw for key, raw in assigned.items() if key in new)


def _binding_swap(en, zh):
    """Compare parallel statements by shared labels, not by mention order."""
    if len(_SCALAR.findall(en)) < 2:
        return None
    left, right = Counter(_LABEL.findall(en)), Counter(_LABEL.findall(zh))
    names = {n for n in left if left[n] == right[n] == 1}
    if len(names) < 2:
        return None

    def pairs(text):
        for clause in _CLAUSE.split(text):
            labels = names.intersection(_LABEL.findall(clause))
            values = _SCALAR.findall(clause)
            if len(labels) == len(values) == 1:
                yield next(iter(labels)), _value(values[0])

    source, target = dict(pairs(en)), dict(pairs(zh))
    # A list of values, a repeated label or a scale conversion is not proof
    # of a transposition. Only surface a permutation of the same quantities.
    if (
        source.keys() == target.keys()
        and source != target
        and Counter(source.values()) == Counter(target.values())
    ):
        return tuple("、".join(f"{k} → {s[k]}" for k in source) for s in (source, target))
    return None


def _premise(source):
    """Return (antecedent, consequent) independent of the order of mention."""
    if re.search(r"\b(?:if and only if|iff|unless|whether)\b", source, re.I):
        return None
    # In a one-way implication, explicitly denying the converse does not
    # change the direction. Compare the two operands even if they trade places.
    if m := re.fullmatch(
        r"(.+?) is (?:a )?(necessary|sufficient)(?: condition)?,? (?:but|yet) "
        r"not (?:a )?(necessary|sufficient)(?: condition)?,? for (.+)",
        source,
        re.I,
    ):
        if m[2].lower() == m[3].lower():
            return None
        return (m[4], m[1]) if m[2].lower() == "necessary" else (m[1], m[4])
    if m := re.fullmatch(
        r"(?:(?:and|but|so|now),? )?(only )?(?:if|when|provided(?: that)?) ([^,]+), (?:then )?([^,]+)",
        source,
        re.I,
    ):
        return (m[3], m[2]) if m[1] else (m[2], m[3])
    if m := re.fullmatch(
        r"([^,]+?) (only (?:if|when)|implies(?: that)?|requires(?: that)?|"
        r"provided(?: that)?|follows from|if|is implied by|"
        r"is (?:a )?(?:sufficient|necessary)(?: condition)? (?:for|to)) ([^,]+)",
        source,
        re.I,
    ):
        link = m[2].lower()
        reverse = (
            link.startswith(("provided", "follows", "if", "is implied")) or "necessary" in link
        )
        return (m[3], m[1]) if reverse else (m[1], m[3])
    return None


def _zh_premise(target):
    if re.search("当且仅当|充分必要|充要条件", target):
        return None
    if m := re.fullmatch(
        r"(.+?)(?:是|为)(.+?)的(必要|充分)(?:条件)?[，,]?(?:但|却|而)?"
        r"(?:并|也)?(?:不是|非)(必要|充分)(?:条件)?",
        target,
    ):
        if m[3] == m[4]:
            return None
        return (m[2], m[1]) if m[3] == "必要" else (m[1], m[2])
    if m := re.fullmatch(
        r"(如果|假如|倘若|若|只要|只有|当)?([^，,]+?)(?:时|的话)?[，,]\s*(那么|则|就|才|便)?([^，,]+)",
        target,
    ):
        # The adverb can follow the second subject ("水沸腾，温度就会…").
        cue = re.search("(才|就)(?:会|能|可|要|不)", m[4]) if not m[3] else None
        if not (m[1] or m[3] or cue):
            return None
        necessary = m[1] == "只有" or m[3] == "才" or (cue and cue[1] == "才")
        return (m[4], m[2]) if necessary else (m[2], m[4])
    if m := re.fullmatch(r"(只有|只要|如果|若)(.+?)(?:时|的话)?(才|就|则|便)(.+)", target):
        return (m[4], m[2]) if m[1] == "只有" or m[3] == "才" else (m[2], m[4])
    if m := re.fullmatch(r"(.+?)(?:是|为)(.+?)的(必要|充分)条件", target):
        return (m[2], m[1]) if m[3] == "必要" else (m[1], m[2])
    if m := re.fullmatch(r"(.+?)(?:可(?:以)?|能)?由(.+?)推出", target):
        return m[2], m[1]
    if m := re.fullmatch(
        r"(?:由|从)?(.+?)(?:(?:就)?(?:可(?:以)?|能)?推出|蕴含|意味着)(.+)", target
    ):
        return m[1], m[2]
    return None


def _paired_claims(en, zh):
    """Pair comparable arguments using a role found independently in both languages."""
    source = en.strip(" .,!?")
    target = zh.strip("，。 ？！；")
    if re.search(r"[;!?]|\.\s|\bif and only if\b", source, re.I) or re.search("[；。？！]", target):
        return None
    if claim := _premise(source):
        if translated := _zh_premise(target):
            return "条件与结论", claim, tuple(part.strip() for part in translated)
        return None

    def slots(text, pattern, key):
        result = {}
        for part in _CLAUSE.split(text):
            if not part.strip():
                continue
            values = [(m, k) for m in pattern.finditer(part) if (k := key(m)) is not None]
            if len(values) != 1:
                return {}
            n, value = values[0]
            if value in result:
                return {}
            result[value] = (part[: n.start()] + "_" + part[n.end() :]).strip()
        # "contains 4 capacitors and 7 resistors": the shared verb belongs
        # to both objects. Leaving it only on the first favours mention order.
        if any(v.startswith("_") for v in result.values()):
            return {k: v.partition("_")[2].strip() for k, v in result.items()}
        return result

    def arguments(name, left, right):
        if len(left) == 2 and left.keys() == right.keys():
            return name, tuple(left.values()), tuple(right[k] for k in left)
        return None

    shared = set(map(_value, _SCALAR.findall(source))) & set(map(_value, _SCALAR.findall(target)))
    if len(shared) == 2 and not _binding_swap(source, target):
        # An ordinal, an English pronoun "one" or the 一 in 一共 need not
        # denote a third quantity. Ignore only unpaired occurrences of one.
        def scalar(m):
            n = _value(m[0])
            if n in shared:
                return n
            return None if n == "一" else n

        return arguments("数值归属", slots(source, _SCALAR, scalar), slots(target, _SCALAR, scalar))
    name, first, second = _AXES[0]
    if len(_assertions(first, source)) == len(_assertions(second, target)) == 2:

        def pole(m):
            if not _DENIAL.search(m.string, 0, m.start()):
                return m[1] is not None
            return None

        return arguments(name, slots(source, first, pole), slots(target, second, pole))
    return None


def role_check(model, en, zh):
    """Demand reciprocal evidence. This is a review cue, never a grading penalty."""
    if len(en) + len(zh) > 480 or without_code(en) != en or without_code(zh) != zh:
        return None
    pair = _paired_claims(en, zh)
    if not pair:
        return None
    name, (a, b), (x, y) = pair
    if a == b or x == y or not all(v.strip(" _") for v in (a, b, x, y)):
        return None
    # Each assignment predicts exactly the same reference tokens. Compare
    # the two complete assignments in both directions to limit fluency bias.
    for forward in (False, True):

        def loss(en, zh):
            return model.source_loss(en, zh, predict_chinese=forward)

        gap = loss(a, x) - loss(a, y) + loss(b, y) - loss(b, x)
        if gap <= 2 * math.log(1.5):
            return None
    return name


def comparison_only(text):
    """Both operands and the operator must consume the entire utterance."""
    m = _RELATION.search(text)
    return bool(m and _LEFT.fullmatch(text[: m.start()]) and _RIGHT.fullmatch(text[m.end() :]))


def _relations(text):
    for m in _RELATION.finditer(text):
        op = _REL_VALUE[m[0].lower()]
        a = _LEFT.search(text[: m.start()])
        b = _RIGHT.match(text[m.end() :])
        if b and b[1].lower() == "a" and re.match(r"\s+[a-z]{2,}", text[m.end() + b.end() :], re.I):
            b = None
        # Ordinary phrases such as "more than just" carry no numeric bound.
        if m[0][0].isascii() and m[0][0].isalpha() and not (a or b):
            continue
        lhs, rhs = _value(a[1] if a else ""), _value(b[1] if b else "")
        yield (op, lhs, rhs)
    for m in _COMPARATIVE.finditer(text):
        yield ("<" if m[3] in "小少" else ">", _value(m[1]), _value(m[2]))
    for m in _POST_BOUND.finditer(text):
        lower = m[2] and m[2].lower() == "more" or m[4] == "上" or m[5] == "多"
        yield (">=" if lower else "<=", "", _value(m[1] or m[3]))


def _tight(text):
    return re.sub(r"\s+", "", text).replace("−", "-").replace("％", "%")


_ROOT = re.compile(rf"([{_CN}]+|[a-zA-Z]|{'|'.join(_GREEK.values())})的平方根")


def math_key(text):
    """Compare rendered operator/operand sequences rather than character prefixes."""
    text = _tight(text).replace("的二次方", "的平方").replace("的三次方", "的立方")
    text = text.replace("减去", "减").replace("加上", "加").replace("圆周率", "派")
    text = re.sub(rf"(?<=[{_CN}\d])乘(?=[{_CN}\d])", "乘以", text)
    text = _ROOT.sub(r"根号\1", text)
    return re.sub("的(?=平方|立方)", "", text)


def _new_calculation(spans, en, target):
    """Look for an operator joining two independently stated operands."""
    if not target:
        return
    target = target.replace("乘以", "乘")
    anchors = [
        (s.kind, math_key(s.reading).replace("乘以", "乘"))
        for s in spans
        if s.kind in {"formula", "scientific", "number"}
    ]
    for explicit, _, op in _CALCULATIONS:
        # An implicit product such as 2x already has an operator in its reading.
        if op not in target or re.search(explicit, en, re.I) or any(op in v for _, v in anchors):
            continue
        for (a, x), (b, y) in pairwise(anchors):
            if "formula" not in (a, b):
                continue
            for expr in (x + op + y, y + op + x):
                if expr in target and re.search(
                    rf"(?<![{_CN}点A-Za-z\d]){re.escape(expr)}(?![{_CN}点A-Za-z\d])", target
                ):
                    return expr


def _without_literals(text, spans, *, quantities=False):
    pieces = []
    start = 0
    for span in spans:
        if (
            span.kind in _KEYS
            or span.kind in ("date", "decade")
            or quantities
            and span.kind in ("quantity", "ambiguous")
        ):
            pieces.extend((text[start : span.start], " "))
            start = span.end
        elif span.kind == "formula" and span.translation:
            # In a confirmed "3 x 4 matrix", x isn't a variable.
            pieces.extend((text[start : span.start], span.translation))
            start = span.end
        elif span.kind == "quantity" and (m := _INTERVAL.fullmatch(span.text)):
            # Preserve the second endpoint as a positive quantity after a dash.
            pieces.extend((text[start : span.start], m[1] + "至" + m[3] + m[4]))
            start = span.end
    return "".join(pieces) + text[start:]


def _variables(text, spans):
    # Unit symbols, identifiers and command switches are not free variables.
    exposed = _without_literals(text, spans, quantities=True)
    return re.findall(r"(?<![\w'’.-])([a-zA-Zα-ω]\d+|[b-df-np-z])(?!\w)", exposed)


def variable_deficit(source, target):
    """Count missing mentions across a whole utterance, allowing cues to share a label."""
    required = Counter(v.lower() for v in _variables(source, technical_spans(source)))
    if not required:
        return 0
    plain = _without_literals(target, technical_spans(target), quantities=True)
    seen = Counter(re.findall(r"(?<![a-z_])[a-zα-ω]\d*(?![a-z\d_])", plain.lower()))
    return sum((required - seen).values())


def _relation_mismatch(expected, actual):
    pending = list(actual)
    for row in expected:
        if row in pending:
            pending.remove(row)
            continue
        op, lhs, rhs = row
        for candidate in pending:
            other, a, b = candidate
            direct = (
                op == other and (not lhs or not a or a == lhs) and (not rhs or not b or b == rhs)
            )
            reversed_op = op.translate(str.maketrans("<>", "><"))
            swapped = reversed_op == other and lhs and rhs and a == rhs and b == lhs
            if direct or swapped:
                pending.remove(candidate)
                break
        else:
            return True
    return False


def _polarity(en, zh, add):
    """Check explicit changes of scope without requiring word-for-word negation."""
    # A negative determiner in a comparison is handled by _relations.
    plain = re.sub(
        r"\b(?:not (?:only|just|equal to|less than|greater than)|"
        r"no (?:more|less|fewer|smaller|greater) than)\b",
        "",
        en,
        flags=re.I,
    )
    # "Not impossible" permits an affirmative paraphrase, but not certainty.
    possibility = re.search(r"\b(?:not|never|\w+n['’]t) impossible\b", plain, re.I)
    if possibility and re.search("可能|有机会|未必|有希望", zh):
        if "不可能" in zh and not re.search("(?:不是|并非|未必|不一定|不能说)不可能", zh):
            add("polarity", "双重否定需核对", possibility[0], zh[:80])
        plain = plain[: possibility.start()] + plain[possibility.end() :]
    if re.search("(?:直|要|等)到[^。；]*才", zh):
        plain = re.sub(r"\b(?:not|\w+n['’]t)\b(?=[^,.;]*\buntil\b)", "", plain, flags=re.I)
    if "是否" in zh:
        plain = re.sub(r"\bor not\b", "", plain, flags=re.I)
    neg = re.search(r"\b(?:never|cannot|not|\w+n['’]t|neither|without|no(?= [a-z]))\b", plain, re.I)
    if neg and not re.search("没|不|未|非|无|别|莫|勿|难以|免|严禁|禁止|≠|!=", zh):
        add("negation", "否定含义需核对", neg[0], zh[:80])

    # Negating both the modal and the equality asserts the excluded value.
    # Require an explicit shared operand, not just two 不 anywhere in the cue.
    for excluded in re.finditer(
        rf"\b(?:can ?not|can['’]t|must not|mustn['’]t) (?:be (?:equal to )?|equal )({_VALUE})(?!\w)",
        en,
        re.I,
    ):
        for double in re.finditer(
            rf"(?:不可能|不能|绝不会|不可以)不(?:是|为|等于)\s*({_VALUE})", zh
        ):
            if _value(excluded[1]) == _value(double[1]):
                add("polarity", "否定范围与排除的值需核对", excluded[0], double[0])

    # Check the scope of a negated modal separately from its predicate.
    modal = re.search(
        r"\b(?:not|\w+n['’]t)\b(?:\s+\w+){0,3}\s+(?:necessarily|always)\b|"
        r"\b(?:need not|not required to|do(?:es)?n['’]t have to|do(?:es)? not have to)\b",
        plain,
        re.I,
    )
    flexible = re.search(
        "不一定|未必|不见得|并非一定|不必|无需|不需要|没必要|不强制|不要求|不总是|并非总是|不必然",
        zh,
    )
    if modal and flexible:
        clause = re.split(r"[,.;!?]", plain[modal.end() :], maxsplit=1)[0]
        predicate = re.split("[，。；！？,.;!?]", zh[flexible.end() :], maxsplit=1)[0]
        if not re.search(
            r"\b(?:not|never|without|impossible|\w+n['’]t)\b", clause, re.I
        ) and re.search("不能|不会|没有|不再|无法|不起|不成", predicate):
            add("polarity", "情态词后的否定范围需核对", modal[0] + clause, flexible[0] + predicate)
    elif modal and re.search("禁止|不得|不能|必须|不准|不可|一定|必然", zh):
        prohibition = not re.search("necessarily|always", modal[0], re.I) and re.search(
            "禁止|不得|不能|必须|不准", zh
        )
        add("modality", "非必需、禁止和必然需区分", modal[0], zh[:80], bool(prohibition))
    # Do not compare modalities across separate propositions.
    if re.search(r"[,;!?]|\.\s|\b(?:but|and|if|or)\b", plain, re.I) or re.search(
        "[，；？！]|。.", zh
    ):
        return
    weak = possibility or re.search(r"\b(?:may|might|could|possibly|perhaps)\b", plain, re.I)
    if (
        weak
        and not flexible
        and not re.search(r"\b(?:must|always|necessarily|have to)\b", plain, re.I)
        and not re.search(
            "也许|或许|(?<!不)可能|可以|有时|有机会|有希望|大概|不是不可能|并非不可能", zh
        )
        and (strong := re.search("一定|必须|必然|肯定|务必|不可能|绝对", zh))
    ):
        add("modality", "可能性与确定性需区分", weak[0], strong[0])


def _dates(spans):
    """A single shared year can be stated on either end of a range."""
    fields = [s.reading[:-1].rpartition("年") for s in spans if s.kind == "date"]
    years = {y for y, _, _ in fields if y}
    shared = next(iter(years)) if len(years) == 1 else ""
    return Counter((y or shared, md) for y, _, md in fields)


@lru_cache(maxsize=512)
def audit(source, target):
    """Return evidence to inspect or rank candidates, not a semantic pass/fail score."""
    issues = []

    def add(code, label, expected, observed="", conflict=False):
        if not any(item["code"] == code for item in issues):
            issues.append(
                dict(
                    code=code,
                    message=label,
                    expected=expected,
                    observed=observed,
                    level="conflict" if conflict else "review",
                )
            )

    source = arithmetic(source.strip().rstrip(".")) or source
    src, dst = technical_spans(source), technical_spans(target)
    literals = Counter((s.kind, s.text.strip("`")) for s in dst if s.kind in _KEYS)
    for span in src:
        if span.kind not in _KEYS:
            continue
        if (
            span.kind == "identifier"
            and re.fullmatch(r"(?i)[a-z]+-\d+", span.text)
            and span.text.islower()
        ):
            continue
        value = span.text.strip("`")
        key = span.kind, value
        if literals[key]:
            literals[key] -= 1
            continue
        if span.kind == "code" and value in target:
            continue
        found = "、".join(s.text for s in dst if s.kind == span.kind)
        add(span.kind, _KEYS[span.kind] + "需核对", span.text, found, bool(found))
    if expected_dates := _dates(src):
        written = _dates(dst)
        # A bilingual quotation can repeat the same date, but a correct
        # original must not conceal a conflicting date in its translation.
        if expected_dates - written or written.keys() - expected_dates.keys():
            dates = ["、".join(s.text for s in spans if s.kind == "date") for spans in (src, dst)]
            add("date", "日期需核对", *dates, conflict=bool(written))
    en = ungroup(linear_fractions(_without_literals(source, src)))
    zh = ungroup(linear_fractions(_without_literals(target, dst)))
    compact = _tight(zh)
    shares = HALF.findall(en)
    if shares and half_count(zh) < len(shares):
        add("fraction", "分子分母需核对", "、".join(shares), zh[:80])
    target_readings = {math_key(span.reading) for span in dst}
    target_math = math_key(formulas(zh)) if any(s.kind == "formula" for s in src) else ""
    if joined := _new_calculation(src, en, target_math):
        add("operation", "可能增加了运算", en[:100], joined)
    for var in dict.fromkeys(_variables(source, src)):
        if not re.search(r"(?<![a-zA-Z_])" + var + r"(?![a-zA-Z0-9_])", target, re.I):
            add("variable", "变量需核对", var, zh[:80])
    _polarity(en, zh, add)
    # Match complete signed values, including repeated entries. The sign on
    # −12 cannot account for −1, nor can a binary subtraction of one.
    readings = Counter(_value(s) for s in re.findall(rf"负?[{_CN}]+(?:点[{_CN}]+)?", target_math))
    for span in src:
        if span.kind == "decade":
            year = span.text[:4]
            century, decade = divmod(int(year), 100)
            forms = [year + "年代", span.reading]
            if decade:
                forms.extend(
                    c + "世纪" + d + "年代"
                    for c in (str(century + 1), number(str(century + 1)))
                    for d in (str(decade), number(str(decade)))
                )
            if not any(form in compact for form in forms):
                add("decade", "年代需核对", span.text, zh[:80])
        if re.fullmatch(r"[-−]\d+(?:\.\d+)?", span.text):
            negative = _value(span.text)
            if readings[negative]:
                readings[negative] -= 1
            elif readings[negative[1:]] or negative not in readings:
                add("sign", "数值正负号需核对", span.text, zh[:80])
    expected = list(_relations(en))
    if expected:
        actual = list(_relations(zh))
        if _relation_mismatch(expected, actual):

            def format_rel(rows):
                return "、".join(f"{a} {op} {b}".strip() for op, a, b in rows)

            add(
                "relation", "比较符号需核对", format_rel(expected), format_rel(actual), bool(actual)
            )
    for axis, source_terms, target_terms in _AXES:
        if axis == "充分与必要条件" and _premise(en.strip(" .,!?")):
            continue
        left = _assertions(source_terms, en)
        if left and (right := _assertions(target_terms, zh)):
            if left.keys() - right.keys() and {n for _, n in left} == {n for _, n in right}:
                add(
                    "direction",
                    axis + "需核对",
                    "、".join(left.values()),
                    "、".join(right.values()),
                )
    if extra := _extra_assignments(en, zh):
        add("assignments", "译文可能添加了取值", en[:100], extra)
    if not expected and (swapped := _binding_swap(en, zh)):
        add("binding", "数量与对象的对应需核对", *swapped)
    # A row can be explained before or after another row. The order and
    # multiplicity of the entries within each one are part of the claim.
    if re.search(
        r"\b(?:vectors?|components?|tuple|ordered pair|coordinates|row|column|"
        r"(?:left|right)[- ]hand side)\b",
        en,
        re.I,
    ):
        sequences, positions, owners = _components(en)
        values, labels, assigned = _components(zh)
        if missing := sequences - values:
            add("sequence", "各分量的数值与顺序需核对", "、".join(next(iter(missing))), zh[:80])
        elif positions and labels and (missing := positions - labels):
            pos, group = next(iter(missing))
            add("sequence", "矩阵行列与分量需核对", pos + " → " + "、".join(group), zh[:80])
        elif sequences:
            if sequences == values and len(sequences) > 1:
                for symbol, group in owners - assigned:
                    if any(name == symbol for name, _ in assigned):
                        add(
                            "binding",
                            "向量与分量的对应需核对",
                            symbol + " → " + "、".join(group),
                            zh[:80],
                        )
                        break
            for source_op, target_op, _ in _CALCULATIONS:
                if (op := re.search(target_op, zh)) and not re.search(source_op, en, re.I):
                    add("operation", "列举分量时可能增加了运算", en[:100], op[0])
                    break
    if "至" in en:
        limits = Counter(tuple(map(_value, pair)) for pair in _LIMITS.findall(zh))
        for m in _LIMITS.finditer(en):
            pair = tuple(map(_value, m.groups()))
            if not limits[pair]:
                add("range", "数值区间的两端需核对", m[0], zh[:80])
            else:
                limits[pair] -= 1
    for m in _FROM_TO.finditer(en):
        actual = _ZH_FROM_TO.search(zh)
        if actual and tuple(map(_value, m.groups())) != tuple(map(_value, actual.groups())):
            add("range", "数值方向需核对", m[0], actual[0], True)
    for m in _UNIT_RE.finditer(en):
        unit = _UNIT_NAMES.get(m[2], m[2])
        if m[2] == "s" and re.fullmatch(r"\ds", m[0]):
            continue
        amounts = [_tight(m[1]), formulas(m[1])]
        if unit in ("%", "％"):
            candidates = [s + "%" for s in amounts] + ["百分之" + s for s in amounts]
            if amounts[1].startswith("负"):
                candidates.append("负百分之" + amounts[1][1:])
        else:
            reading = _tight(UNITS.get(unit, unit))
            names = {unit, reading, *_ALIASES.get(reading, ())}
            names.update(sym for sym, words in UNITS.items() if _tight(words) == reading)
            if unit in ("°C", "°F") and amounts[1].startswith("负"):
                amounts.extend(["零下" + amounts[0][1:], "零下" + amounts[1][1:]])
            candidates = [s + suffix for s in amounts for suffix in names]
            if "每" in reading:
                numerator, denominator = reading.split("每", 1)
                for noun in (numerator, *_ALIASES.get(numerator, ())):
                    for bounds in _LIMITS.finditer(compact):
                        if _value(bounds[2]) == _value(m[1]):
                            candidates.append("每" + denominator + bounds[0] + noun)
                    for s in amounts:
                        candidates.extend(
                            (
                                "每" + denominator + s + noun,
                                s + noun + "/" + denominator,
                                s + noun + "每" + denominator,
                            )
                        )
        # A second measurement can contain the first as a suffix. Match
        # whole quantities, including the sign and the end of 百分之三.
        options = "|".join(map(re.escape, candidates))
        end = (
            rf"(?![\d{_CN}]|[.点][\d{_CN}])" if unit in ("%", "％") else r"(?![A-Za-z/²^]|每|平方)"
        )
        if unit == "kW":
            end += "(?!时)"
        prefix = rf"(?:(?<![负\d{_CN}-])|(?<=\d-))(?<![\d{_CN}][.点又])"
        if not re.search(rf"{prefix}(?:{options}){end}", compact):
            add("unit", "数值与单位需核对", m[0], zh[:80])
    _, ambiguous = verbal_math(en)
    if ambiguous:
        add("scope", "口述公式的运算范围有歧义", ambiguous[0], zh[:80])
    elif unclear := ambiguous_entries(en):
        add("scope", "口述字母与下标的关系有歧义", unclear[0], zh[:80])
    elif signs := signed_sequence(en):
        add("scope", "口述正负号与加减运算有歧义", signs[0], zh[:80])
    for span in src:
        value = _tight(span.translation or span.text)
        if (
            span.kind == "scientific"
            and math_key(span.reading) not in target_readings
            and math_key(span.reading) not in math_key(compact)
        ):
            add("scientific", "科学计数法需核对", span.text, zh[:80])
        if span.kind != "formula":
            continue
        reading = math_key(span.reading)
        if reading in target_readings or re.search(
            rf"(?<![{_CN}点\d])" + re.escape(reading) + rf"(?![{_CN}点\d])", target_math
        ):
            continue
        if (dims := re.fullmatch(r"(\d+)×(\d+)", value)) and re.search(
            r"\b(?:matrix|matrices|array|grid|table)\b", en, re.I
        ):
            rows, columns = map(_value, dims.groups())
            if re.search(
                rf"(?<![第{_CN}点]){rows}行[、，,和]?{columns}列",
                target_math.replace("两", "二"),
            ):
                continue
        if re.search(r"\b(?:P|Pr)\(.*\|", value):
            add("conditional", "条件概率方向需核对", span.text, zh[:80])
        elif re.search(r"\b[fgh]\(", value):
            add("function", "函数与实参需核对", span.text, zh[:80])
        elif re.search(r"\^|[⁰¹²³⁴⁵⁶⁷⁸⁹]", value):
            add("power", "指数范围需核对", span.text, zh[:80])
        elif "√" in value or "sqrt" in value:
            add("radical", "根号内的量需核对", span.text, zh[:80])
        elif "log_" in value:
            add("logarithm", "对数底数与实参需核对", span.text, zh[:80])
        elif re.search(r"_[a-zA-Z0-9{]|[₀-₉]", value):
            if any(
                part not in compact
                for part in re.findall(r"[A-Za-z](?:_\w+|_\{[^}]+\}|[₀-₉]+)", value)
            ):
                add("subscript", "下标需核对", span.text, zh[:80])
        elif re.search(r"\bO\(", value):
            add("complexity", "复杂度记号需核对", span.text, zh[:80])
        elif re.search(r"[+\-×÷*/]", value) and not re.fullmatch(
            r"[-+]?\d+(?:[./]\d+)?", value.strip("()")
        ):
            add("expression", "运算顺序需核对", span.text, zh[:80])
    if re.search(r"\bif and only if\b", en, re.I):
        if not re.search("当且仅当|充要|等价", zh):
            add("iff", "充要条件需核对", "当且仅当", zh[:80])
    elif re.search(r"\bonly if\b", en, re.I) and not re.search(
        "只有|唯有|仅当|必须|才|必要条件", zh
    ):
        add("only_if", "必要条件需核对", "只有…才…", zh[:80])
    return issues
