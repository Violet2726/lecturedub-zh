"""Bilingual checks of explicit facts. These never consume a TTS transcript."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import math
import re

from .notation import (
    CARDINAL,
    UNITS,
    _GREEK,
    arithmetic,
    formulas,
    linear_fractions,
    number,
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
    "kilometers": "km",
    "megabytes": "MB",
    "gigabytes": "GB",
    "hertz": "Hz",
    "kilohertz": "kHz",
    "megahertz": "MHz",
    "gigahertz": "GHz",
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
            r"\b(increas(?:e[ds]?|ing)|ris(?:es?|ing)|grow(?:s|ing)?)\b|\b(?:decreas(?:e[ds]?|ing)|fall(?:s|ing)?|shrink(?:s|ing)?)\b",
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
        re.compile(r"\b(?:(necessary)|sufficient)\b(?! (?:condition )?for\b)", re.I),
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
    rf"(?<![\d._A-Za-z])(?:[-−]?\d+(?:\.\d+)?|{'|'.join(CARDINAL)}\b)|负?[{_CN}]+(?:点[{_CN}]+)?",
    re.I,
)
_CLAUSE = re.compile(r"[,，;；。]|\b(?:and|but|while|whereas)\b|[而但和与]", re.I)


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


def _paired_claims(en, zh):
    """Order two simple clauses by logical role or by a shared quantity."""
    source = en.strip(" .,!?")
    target = zh.strip("，。 ？！；")
    if re.search(r"[;!?]|\.\s|\bif and only if\b", source, re.I) or re.search("[；。？！]", target):
        return None
    condition = re.fullmatch(
        r"(?:(?:and|but|so|now),? )?(?:if|when) ([^,]+), (?:then )?([^,]+)", source, re.I
    )
    implication = re.fullmatch(
        r"([^,]+?) (only if|implies|is (?:a )?(?:sufficient|necessary)(?: condition)? for) ([^,]+)",
        source,
        re.I,
    )
    if condition or implication:
        if condition:
            a, b = condition.groups()
        else:
            a, link, b = implication.groups()
            if "necessary" in link.lower():
                a, b = b, a
        if m := re.fullmatch(
            r"(如果|若|只要|只有|当)?([^，,]+?)(?:时|的话)?[，,]\s*(那么|则|就|才|便)?([^，,]+)",
            target,
        ):
            if not (m[1] or m[3]):
                return None
            x, y = m[2], m[4]
            if m[1] == "只有" or m[3] == "才":
                x, y = y, x
        elif m := re.fullmatch(r"(.+?)(?:是|为)(.+?)的(必要|充分)条件", target):
            x, y = (m[2], m[1]) if m[3] == "必要" else (m[1], m[2])
        elif m := re.fullmatch(r"(.+?)可(?:以)?由(.+?)推出", target):
            x, y = m[2], m[1]
        elif m := re.fullmatch(r"(.+?)(?:可(?:以)?推出|蕴含|意味着)(.+)", target):
            x, y = m[1], m[2]
        else:
            return None
        return "条件与结论", (a, b), (x.strip(), y.strip())

    def slots(text):
        result = {}
        for part in _CLAUSE.split(text):
            values = list(_SCALAR.finditer(part))
            if len(values) != 1:
                return {}
            n = values[0]
            result[_value(n[0])] = (part[: n.start()] + "_" + part[n.end() :]).strip()
        return result

    if len(_SCALAR.findall(source)) == len(_SCALAR.findall(target)) == 2:
        left, right = slots(source), slots(target)
        if len(left) == 2 and left.keys() == right.keys() and not _binding_swap(source, target):
            return "数值归属", tuple(left.values()), tuple(right[k] for k in left)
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


def _tight(text):
    return re.sub(r"\s+", "", text).replace("−", "-").replace("％", "%")


_ROOT = re.compile(rf"([{_CN}]+|[a-zA-Z]|{'|'.join(_GREEK.values())})的平方根")


def math_key(text):
    """Compare rendered operator/operand sequences rather than character prefixes."""
    text = _tight(text).replace("的二次方", "的平方").replace("的三次方", "的立方")
    text = text.replace("减去", "减").replace("加上", "加").replace("圆周率", "派")
    text = _ROOT.sub(r"根号\1", text)
    return re.sub("的(?=平方|立方)", "", text)


def _without_literals(text, spans, *, quantities=False):
    pieces = []
    start = 0
    for span in spans:
        if (
            span.kind in _KEYS
            or span.kind == "decade"
            or quantities
            and span.kind in ("quantity", "ambiguous")
        ):
            pieces.extend((text[start : span.start], " "))
            start = span.end
    return "".join(pieces) + text[start:]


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
    en = ungroup(linear_fractions(_without_literals(source, src)))
    zh = ungroup(linear_fractions(_without_literals(target, dst)))
    compact = _tight(zh)
    shares = HALF.findall(en)
    if shares and half_count(zh) < len(shares):
        add("fraction", "分子分母需核对", "、".join(shares), zh[:80])
    target_readings = {math_key(span.reading) for span in dst}
    target_math = math_key(formulas(zh)) if any(s.kind == "formula" for s in src) else ""
    # Unit symbols, identifiers and command switches are not free variables.
    exposed = _without_literals(source, src, quantities=True)
    for var in dict.fromkeys(
        re.findall(r"(?<![\w'’.-])([a-zA-Zα-ω]\d+|[b-df-np-z])(?!\w)", exposed)
    ):
        if not re.search(r"(?<![a-zA-Z_])" + var + r"(?![a-zA-Z0-9_])", target, re.I):
            add("variable", "变量需核对", var, zh[:80])
    negated = re.sub(r"\bnot (?:only|just|equal to|less than|greater than)\b", "", en, flags=re.I)
    if (neg := re.search(r"\b(?:never|cannot|not|\w+n['’]t)\b", negated, re.I)) and not re.search(
        "没|不|未|非|无|别|莫|勿|难以|免|严禁|禁止|≠|!=", zh
    ):
        add("negation", "否定含义需核对", neg[0], zh[:80])
    # Compare the scope of a negated modal with the polarity of its predicate.
    # Non-necessity, for example, cannot license negating the predicate again.
    modal = re.search(
        r"\b(?:not|\w+n['’]t)\b(?:\s+\w+){0,3}\s+necessarily\b|"
        r"\b(?:need not|not required to|don['’]t have to|do not have to)\b",
        negated,
        re.I,
    )
    if modal:
        clause = re.split(r"[,.;!?]", negated[modal.end() :], maxsplit=1)[0]
        zh_modal = re.search("不一定|未必|不见得|并非一定|不必|无需|不需要|没必要", zh)
        if zh_modal:
            predicate = re.split("[，。；！？,.;!?]", zh[zh_modal.end() :], maxsplit=1)[0]
            if re.search(
                r"\b(?:not|never|without|\w+n['’]t)\b", clause, re.I
            ) is None and re.search("不能|不会|没有|不再|无法|不起|不成", predicate):
                add(
                    "polarity",
                    "情态词后的否定范围需核对",
                    modal[0] + clause,
                    zh_modal[0] + predicate,
                )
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
        if (
            re.fullmatch(r"[-−]\d+(?:\.\d+)?", span.text)
            and _tight(span.text) not in compact
            and number(span.text) not in compact
        ):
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
        left = _assertions(source_terms, en)
        if left and (right := _assertions(target_terms, zh)):
            if left.keys() - right.keys() and {n for _, n in left} == {n for _, n in right}:
                add(
                    "direction",
                    axis + "需核对",
                    "、".join(left.values()),
                    "、".join(right.values()),
                )
    if not expected and (swapped := _binding_swap(en, zh)):
        add("binding", "数量与对象的对应需核对", *swapped)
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
            candidates = [
                s + suffix for s in amounts for suffix in (unit, _tight(UNITS.get(unit, unit)))
            ]
            if unit in ("m/s", "km/h"):
                distance, time = UNITS[unit].split("每")
                candidates.extend("每" + time + s + distance for s in amounts)
                candidates.extend(s + distance + "/" + time for s in amounts)
        # A second measurement can contain the first as a suffix. Match
        # whole quantities, including the sign and the end of 百分之三.
        options = "|".join(map(re.escape, candidates))
        end = rf"(?![\d{_CN}]|[.点][\d{_CN}])" if unit in ("%", "％") else "(?![A-Za-z])"
        if not re.search(rf"(?<![负\d{_CN}-])(?<![\d{_CN}][.点又])(?:{options}){end}", compact):
            add("unit", "数值与单位需核对", m[0], zh[:80])
    _, ambiguous = verbal_math(en)
    if ambiguous:
        add("scope", "口述公式的运算范围有歧义", ambiguous[0], zh[:80])
    for span in src:
        value = _tight(span.text)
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
    if re.search(
        r"\b(?:not required to|need not|do not have to|don['’]t have to)\b", en, re.I
    ) and (
        re.search("禁止|不得|不能|必须|不准", zh)
        and not re.search("不必|不一定|不需要|无需|没必要|不强制|不要求", zh)
    ):
        add("modality", "非必需与禁止需区分", "并非必须", zh[:80], True)
    if re.search(r"\bif and only if\b", en, re.I):
        if not re.search("当且仅当|充要|等价", zh):
            add("iff", "充要条件需核对", "当且仅当", zh[:80])
    elif re.search(r"\bonly if\b", en, re.I) and not re.search(
        "只有|唯有|仅当|必须|才|必要条件", zh
    ):
        add("only_if", "必要条件需核对", "只有…才…", zh[:80])
    return issues
