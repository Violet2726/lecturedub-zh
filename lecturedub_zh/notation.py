"""Parse common technical spans once for speech, translation checks and layout.

No expression is executed. Unsupported tokens stay visible for human review.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
from unicodedata import normalize

_DIGITS = "零一二三四五六七八九"
_SUPER = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_SUB = "₀₁₂₃₄₅₆₇₈₉"
CARDINAL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
ORDINAL = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split()
_NUMBER = {v: str(i) for names in (CARDINAL, ORDINAL) for i, v in enumerate(names)}
_LETTERS = dict(
    zip(
        "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon phi chi psi omega".split(),
        "αβγδεζηθικλμνξοπρστυφχψω",
        strict=True,
    )
)
_GREEK = dict(
    zip(
        _LETTERS.values(),
        "阿尔法 贝塔 伽马 德尔塔 艾普西龙 泽塔 伊塔 西塔 约塔 卡帕 兰姆达 缪 纽 克西 奥密克戎 派 柔 西格玛 陶 宇普西龙 斐 凯 普赛 欧米伽".split(),
        strict=True,
    )
)
_OPERATORS = {
    "<=": "小于等于",
    ">=": "大于等于",
    "!=": "不等于",
    "==": "等于",
    "≤": "小于等于",
    "≥": "大于等于",
    "≠": "不等于",
    "≈": "约等于",
    "=": "等于",
    ">": "大于",
    "<": "小于",
    "×": "乘以",
    "·": "乘以",
    "*": "乘以",
    "÷": "除以",
    "/": "除以",
    "+": "加",
    "-": "减",
    "−": "减",
    "±": "加减",
    "→": "趋于",
    "∩": "交",
    "∪": "并",
    "∈": "属于",
    "∉": "不属于",
    "⇒": "推出",
    "≡": "恒等于",
    "∝": "正比于",
}


def numeral(n, *, leading=True):
    if n < 0:
        return "负" + numeral(-n)
    if n >= 10**12:
        return str(n)
    for divisor, label in ((10**8, "亿"), (10000, "万")):
        if n >= divisor:
            high, low = divmod(n, divisor)
            head = numeral(high, leading=leading) + label
            if not low:
                return head
            return head + ("零" if low < divisor // 10 else "") + numeral(low, leading=False)
    if n < 10:
        return _DIGITS[n]
    for divisor, name in [(1000, "千"), (100, "百"), (10, "十")]:
        high, low = divmod(n, divisor)
        if not high:
            continue
        first = "" if leading and divisor == 10 and high == 1 else _DIGITS[high]
        return (
            first
            + name
            + (("零" if low < divisor // 10 else "") + numeral(low, leading=False) if low else "")
        )


def ungroup(text):
    """Remove thousands separators, retaining the commas of a list."""
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text) if "," in text else text


def _digits(value):
    return "".join(_DIGITS[int(c)] for c in value)


def number(token):
    """Read a signed decimal string. Keep long identifiers and leading zeros digit by digit."""
    sign = "负" if token.startswith(("-", "−")) else ""
    whole, _, decimal = token.lstrip("−-").partition(".")

    if len(whole) > 12 or len(whole) > 1 and whole.startswith("0"):
        body = _digits(whole)
    else:
        body = numeral(int(whole))
    return sign + body.replace("二千", "两千") + ("点" + _digits(decimal) if decimal else "")


_SYMBOLS = {
    **_GREEK,
    "∞": "无穷大",
    "ℝ": "实数集",
    "ℕ": "自然数集",
    "ℤ": "整数集",
    "ℚ": "有理数集",
    "ℂ": "复数集",
    "Δ": "德尔塔",
    "Ω": "欧米伽",
    "ϕ": "斐",
    "Φ": "斐",
    "Σ": "西格玛",
}
UNITS = {
    "GB": "吉字节",
    "KB": "千字节",
    "MB": "兆字节",
    "TB": "太字节",
    "KiB": "K i B",
    "MiB": "M i B",
    "GiB": "G i B",
    "KiB/s": "K i B 每秒",
    "MiB/s": "M i B 每秒",
    "GiB/s": "G i B 每秒",
    "MHz": "兆赫兹",
    "GHz": "吉赫兹",
    "kHz": "千赫兹",
    "Hz": "赫兹",
    "ms": "毫秒",
    "μs": "微秒",
    "µs": "微秒",
    "ns": "纳秒",
    "s": "秒",
    "cm": "厘米",
    "mm": "毫米",
    "km": "千米",
    "kg": "千克",
    "mg": "毫克",
    "mW": "毫瓦",
    "kW": "千瓦",
    "MW": "兆瓦",
    "kWh": "千瓦时",
    "mV": "毫伏",
    "kV": "千伏",
    "mA": "毫安",
    "m/s": "米每秒",
    "m/s²": "米每二次方秒",
    "m/s^2": "米每二次方秒",
    "km/h": "千米每小时",
    "kbps": "千比特每秒",
    "Mbps": "兆比特每秒",
    "Gbps": "吉比特每秒",
    "kb/s": "千比特每秒",
    "Mb/s": "兆比特每秒",
    "Gb/s": "吉比特每秒",
    "kbit/s": "千比特每秒",
    "Mbit/s": "兆比特每秒",
    "Gbit/s": "吉比特每秒",
    "KB/s": "千字节每秒",
    "MB/s": "兆字节每秒",
    "GB/s": "吉字节每秒",
    "°C": "摄氏度",
    "°F": "华氏度",
    "°": "度",
    "dB": "分贝",
}
_UNIT_SYMBOLS = "|".join(
    re.escape(unit) for unit in sorted(UNITS, key=len, reverse=True) if not unit.isalpha()
)
_MEASUREMENTS = set(UNITS) | set(UNITS.values()) | {"%", "％", "米", "公里", "公斤"}
_ENDPOINT = r"[-−]?[0-9]{1,12}(?:\.[0-9]+)?"
_MONTHS = (
    "january february march april may june july august september october november december".split()
)
_MONTH = "(" + "|".join(_MONTHS) + ")"
_DAY = r"(0?[1-9]|[12][0-9]|3[01])(?:st|nd|rd|th)?"
_NAMED_DATE = re.compile(
    rf"(?<![A-Za-z0-9_])(?:{_MONTH}\s+{_DAY}|{_DAY}\s+(?:of\s+)?{_MONTH})"
    r"(?:(?:,\s*|\s+)([12][0-9]{3}))?(?![A-Za-z0-9_/]|\.[A-Za-z0-9])",
    re.I,
)
_CALENDAR_NUMBERS = {numeral(i): i for i in range(1, 32)}
_MONTH_HAN = "|".join(numeral(i) for i in range(1, 13))
_DAY_HAN = "|".join(_CALENDAR_NUMBERS)
_DATE = re.compile(
    rf"(?<![A-Za-z0-9_./{_DIGITS}〇十−-])"
    r"(?:([12][0-9]{3})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])"
    r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])"
    rf"|(?:([12][0-9]{{3}}|[一二][{_DIGITS}〇]{{3}})\s*年\s*)?"
    rf"(0?[1-9]|1[0-2]|{_MONTH_HAN})\s*月\s*(0?[1-9]|[12]\d|3[01]|{_DAY_HAN})\s*[日号])"
)
_YEARS = re.compile(
    r"(?<![A-Za-z0-9_./−-])([12][0-9]{3})(?:\s*(年)?\s*([-–～~至到])\s*([12][0-9]{3}))?\s*年"
)
_INTERVAL = re.compile(
    rf"(?<![a-zA-Z0-9_./+−-])({_ENDPOINT})(-|\s*[–～~]\s*)({_ENDPOINT})\s*("
    + "|".join(map(re.escape, sorted(_MEASUREMENTS, key=len, reverse=True)))
    + r")(?![A-Za-z0-9_/²^])"
)


def _calendar(text, start):
    """Keep date fields together through translation, synthesis and listening."""
    m = _DATE.match(text, start) or _NAMED_DATE.match(text, start) or _YEARS.match(text, start)
    if not m:
        return None
    prefix = text[max(0, start - 16) : start].rstrip()
    if re.search(r"[=+*/−÷×^]$", prefix) or re.match(r"\s*[=+*/−÷×^]", text[m.end() :]):
        return None
    if m.re != _YEARS:
        if m.re == _NAMED_DATE:
            month = _MONTHS.index((m[1] or m[4]).lower()) + 1
            day, year = int(m[2] or m[3]), m[5]
            # A bare lowercase month could instead be a verb or modal.
            if not year and (m[1] or m[4]).islower():
                return None
        else:
            year = m[1] or m[4]
            month = _CALENDAR_NUMBERS.get(m[5]) or int(m[2] or m[5])
            day = _CALENDAR_NUMBERS.get(m[6]) or int(m[3] or m[6])
        reading = ""
        if year:
            reading = (_digits(year) if year.isdecimal() else year.replace("〇", "零")) + "年"
        reading += f"{numeral(month)}月{numeral(day)}" + ("号" if m[0].endswith("号") else "日")
        # Retain literal ISO values such as command arguments in the written track.
        written = ""
        if m.re == _NAMED_DATE:
            written = (year + " 年 " if year else "") + f"{month} 月 {day} 日"
        return Span(start, m.end(), "date", m[0], reading, written)
    # A duration remains a cardinal. Leave descending subtractions to the parser.
    year, unit, sep, end = m.groups()
    if sep == "-" and not unit and year >= end:
        return None
    count = re.search(r"(?:过去|未来|持续|历时|为期|长达|距今|经过)[了的]?$", prefix)
    ago = (
        text.startswith("前", m.end())
        and not text.startswith("前后", m.end())
        and not prefix.endswith(("公元", "公元前", "在", "到", "于"))
    )
    read = number if not unit and (count or ago) else _digits
    reading = read(year) + (unit or "") + ("到" + read(end) if end else "") + "年"
    return Span(start, m.end(), "quantity", m[0], reading)


def _interval(text, start):
    """Read compact ranges with one shared unit. Preserve minus in expressions."""
    m = _INTERVAL.match(text, start)
    if not m:
        return None
    left, separator, right, unit = m.groups()
    if separator == "-" and (
        not left[0].isdigit()
        or not right[0].isdigit()
        or float(left) >= float(right)
        or re.search(r"[=+*/−÷×^]\s*$", text[:start])
        or re.match(r"\s*[=+*/−÷×^]", text[m.end() :])
    ):
        return None
    if unit in ("%", "％"):

        def percent(n):
            return (
                ("负" if n.startswith(("-", "−")) else "") + "百分之" + number(n).removeprefix("负")
            )

        reading = percent(left) + "到" + percent(right)
    else:
        reading = number(left) + "到" + number(right) + UNITS.get(unit, unit)
    return Span(start, m.end(), "quantity", m[0], reading)


# File names, options and code are opaque. In particular a slash in a path
# must never become division and a hyphen in an option is not a minus sign.
_CODE = r"`[^`\n]+`"


def prose(text, transform):
    """Apply a text transformation outside inline code, including before lexing."""
    if "`" not in text:
        return transform(text)
    return "".join(s if i % 2 else transform(s) for i, s in enumerate(re.split(f"({_CODE})", text)))


def without_code(text):
    return re.sub(_CODE, " ", text)


# U+2044 binds a decimal numerator and denominator as a single operand.
# Normalize only this token. Whole-text NFKC would erase exponents and subscripts.
_RATIO = rf"[¼½¾⅐-⅞↉]|(?<!\d)\d+⁄\d+|(?<![{_SUPER}])[{_SUPER}]+⁄[{_SUB}]+"


def linear_fractions(text):
    """Keep a mixed number's whole part distinct when comparing quantities."""

    def expand(m):
        join = "又" if m[1] is not None else ""
        return join + normalize("NFKC", m[2]).replace("⁄", "/")

    return re.sub(rf"(?:(?<=\d)(\s*))?({_RATIO})", expand, text)


_LEX = re.compile(
    rf"(?P<code>{_CODE})"
    rf"|(?P<unit>(?:{_UNIT_SYMBOLS}|[μµ]s)(?![a-zA-Z0-9_]))"
    r"|(?P<path>(?<![A-Za-z0-9_./)])(?=[A-Za-z0-9_.:@+~/\\-]*[A-Za-z])"
    r"(?:[A-Za-z]:[\\/]|(?:\.{0,2}|~)/|[A-Za-z_][A-Za-z0-9_.-]+[\\/])"
    r"(?:[A-Za-z0-9_@+.-]+[\\/])*[A-Za-z0-9_@+-]+(?:\.[A-Za-z0-9_-]+)*)"
    r"|(?P<file>(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9_][A-Za-z0-9_.-]*)?\.(?i:py|js|ts|rb|pl|php|csv|txt|sh|json|html|cpp|css|rs|go|java|h|cs|ipynb|yaml|yml|toml|md|pdf|c|h5|wav|mp4)(?![A-Za-z0-9_]))"
    r"|(?P<option>(?<![A-Za-z0-9_-])--[A-Za-z][A-Za-z0-9_-]*(?:=[A-Za-z0-9_.-]*[A-Za-z0-9_])?)"
    r"|(?P<identifier>(?!log_)(?:[A-Za-z]{2}[A-Za-z0-9]*|[A-Za-z]_[A-Za-z0-9]+)_[a-zA-Z0-9_]+|[A-Za-z]{2,}-[0-9]+(?:\.[0-9]+)*[a-zA-Z]*|[0-9]+[A-Za-z]{2,}[0-9][A-Za-z0-9]*)"
    r"|(?P<version>v?[0-9]+(?:\.[0-9]+){2,}|v[0-9]+\.[0-9]+)"
    r"|(?P<decade>(?i:(?<=\bthe )|(?<=\bearly )|(?<=\blate )|(?<=\bmid ))(?:18|19|20)[0-9]0['’]?s\b)"
    r"|(?P<dimension>[0-9]+D(?![a-zA-Z0-9]))"
    r"|(?P<indexed>[A-Za-zα-ω][0-9]+(?![a-zA-Z0-9_]))"
    rf"|(?P<ratio>{_RATIO})"
    r"|(?P<num>(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?:[eE][+\-−]?[0-9]{1,4}(?![0-9]))?)"
    r"|(?P<name>[A-Za-z][a-zA-Z0-9]*)"
    r"|(?P<super>[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|(?P<sub>[₀-₉]+)"
    r"|(?P<op><=|>=|!=|==|[≤≥≠≈=<>×·*÷/+\-−±→∩∪∈∉⇒≡∝])"
    r"|(?P<other>\S)"
)
_SUBSCRIPT = str.maketrans(_SUB, "0123456789")
_SUPERSCRIPT = str.maketrans(_SUPER + "⁻⁺", "0123456789-+")
_FUNCS = {
    "log": "对数",
    "ln": "自然对数",
    "sin": "正弦",
    "cos": "余弦",
    "tan": "正切",
    "sqrt": "根号",
    "√": "根号",
    "exp": "指数函数",
}
_PRIORITY = {
    **dict.fromkeys(_OPERATORS, 1),
    "∩": 2,
    "∪": 2,
    "+": 3,
    "-": 3,
    "−": 3,
    "±": 3,
    "*": 4,
    "×": 4,
    "·": 4,
    "÷": 4,
    "/": 4,
    "^": 6,
}


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    end: int
    kind: str
    text: str
    reading: str
    translation: str = ""


def _symbol(value):
    # Keep x1 distinct from both x*1 and x_1. An ASR spelling alone does
    # not establish a typographic subscript.
    if len(value) > 1 and value[1:].isdigit():
        return _SYMBOLS.get(value[0], value[0]) + " " + number(value[1:])
    return _SYMBOLS.get(_LETTERS.get(value, value), value)


def _power(base, exp, grouped=False):
    if grouped:
        return f"{base}的幂，指数是{exp}"
    return base + "的" + {"二": "平方", "三": "立方"}.get(exp, exp + "次方")


def _literal(text):
    marks = {
        "\\": "反斜杠",
        "/": "斜杠",
        "-": "短横线",
        "_": "下划线",
        "=": "等号",
        ":": "冒号",
        ".": "点",
        "(": "左括号",
        ")": "右括号",
        "[": "左方括号",
        "]": "右方括号",
        ",": "逗号",
        '"': "双引号",
        "'": "单引号",
        "*": "星号",
        "<": "小于",
        ">": "大于",
        "+": "加号",
        "!": "感叹号",
        "#": "井号",
        "@": "艾特",
        "|": "竖线",
        "^": "脱字符",
        "&": "和号",
        "%": "百分号",
        "{": "左花括号",
        "}": "右花括号",
    }
    if text.startswith("--"):
        text = "双短横线 " + text[2:]
    return "".join(marks.get(c, c) for c in text.strip("`"))


class _Expression:
    """Precedence climbing with explicit grouping and no numerical evaluation."""

    def __init__(self, tokens, start):
        self.tokens = tokens
        self.start = self.pos = start

    def peek(self, n=0):
        return self.tokens[self.pos + n][0] if self.pos + n < len(self.tokens) else ""

    def kind(self):
        return self.tokens[self.pos].lastgroup if self.pos < len(self.tokens) else ""

    def take(self):
        text = self.peek()
        self.pos += 1
        return text

    def bracket(self, depth, opening="("):
        if self.take() != opening:
            raise ValueError
        kind, reading = self.parse(0, depth + 1)
        if self.take() != {"(": ")", "{": "}", "[": "]"}[opening]:
            raise ValueError
        return kind, reading

    def subscript(self, depth):
        if self.kind() == "sub":
            return number(self.take().translate(_SUBSCRIPT))
        if self.peek() == "_":
            self.take()
            if self.peek() == "{":
                return self.bracket(depth, "{")[1]
            if self.kind() == "num":
                return number(self.take())
            if self.kind() == "name" and len(self.peek()) == 1:
                return self.take()
            raise ValueError
        return ""

    def atom(self, depth):
        value = self.peek()
        kind = self.kind()
        if value in ("-", "−", "+", "±"):
            self.take()
            child, body = self.parse(5, depth + 1)
            if child == "power" and value in ("-", "−"):
                return "expression", body + "的相反数"
            sign = {"+": "正", "±": "正负"}.get(value, "负")
            return "quantity" if child == "quantity" else "signed", sign + body
        if value == "(":
            child, body = self.bracket(depth)
            if (
                child == "quantity"
                and not depth
                and self.peek() not in _PRIORITY
                and self.kind() != "super"
            ):
                return child, body
            # A numeric fraction is already a single spoken operand.
            if child in ("signed", "fraction"):
                return "group", body
            return "group", "左括号，" + body + "，右括号"
        if kind == "ratio":
            top, bottom = linear_fractions(self.take()).split("/")
            return "fraction", number(bottom) + "分之" + number(top)
        if kind == "num":
            parts = re.split("[eE]", self.take().replace(",", ""))
            body = number(parts[0])
            if len(parts) == 2:
                return "scientific", body + "乘以" + _power(
                    "十", number(str(int(parts[1].replace("−", "-"))))
                )
            if "." not in value and self.kind() == "ratio":
                return "fraction", body + "又" + self.atom(depth)[1]
            return "decimal" if "." in value else "integer", body
        if value in _FUNCS:
            self.take()
            base = self.subscript(depth) if value == "log" else ""
            if self.peek() == "(":
                child, body = self.bracket(depth)
            else:
                child, body = self.parse(6, depth + 1)
            if value in ("√", "sqrt"):
                if child in ("integer", "decimal", "symbol", "subscript"):
                    return "function", "根号" + body
                return "function", "根号下，左括号，" + body + "，右括号"
            if child not in ("integer", "decimal", "symbol", "subscript"):
                body = "左括号，" + body + "，右括号"
            label = ("以" + base + "为底，") if base else ""
            return "function", label + body + "的" + _FUNCS[value]
        if self.peek(1) == "(" and (
            value in {"P", "Pr", "E", "Var", "O", "f", "g", "h"}
            or kind == "indexed"
            and value[0] in "fgh"
        ):
            self.take()
            self.take()
            child, body = self.parse(0, depth + 1)
            if value in {"P", "Pr"} and self.peek() == "|":
                self.take()
                _, condition = self.parse(0, depth + 1)
                body = f"在{condition}条件下，{body}"
            if self.take() != ")":
                raise ValueError
            if value == "O":
                return "function", "大 O，" + body
            if value in {"P", "Pr", "E", "Var"}:
                return "function", body + "的" + {"E": "期望", "Var": "方差"}.get(value, "概率")
            if child in ("integer", "decimal", "symbol", "subscript"):
                return "function", _symbol(value) + " " + body
            return "function", _symbol(value) + " 左括号，" + body + "，右括号"
        if (
            value in _SYMBOLS
            or value in _LETTERS
            or kind == "indexed"
            or kind == "name"
            and len(value) == 1
        ):
            body = _symbol(value)
            self.take()
            index = self.subscript(depth)
            if index:
                return "subscript", body + " 下标 " + index
            return "symbol", body
        raise ValueError

    def parse(self, minimum=0, depth=0):
        if depth > 18 or self.pos - self.start > 96:
            raise ValueError
        kind, left = self.atom(depth)
        while self.peek():
            op = self.peek()
            if self.kind() == "super":
                exp = self.take().translate(_SUPERSCRIPT)
                left = _power(left, number(exp.removeprefix("+")))
                kind = "power"
                continue
            if op in ("%", "％") and (minimum <= 4 or kind in ("integer", "decimal", "scientific")):
                self.take()
                if left.startswith("负"):
                    left = "负百分之" + left[1:]
                else:
                    left = "百分之" + left
                kind = "quantity"
                continue
            if op in UNITS and kind in ("integer", "decimal", "scientific", "signed", "fraction"):
                if (
                    op == "s"
                    and kind != "fraction"
                    and self.tokens[self.pos - 1].end() == self.tokens[self.pos].start()
                    and len(self.tokens[self.pos - 1][0]) == 1
                ):
                    left += " s"
                    self.take()
                    kind = "ambiguous"
                    break
                left += UNITS[self.take()]
                kind = "quantity"
                continue
            if op == "!" and kind in ("integer", "group", "symbol", "subscript"):
                if (
                    kind == "integer"
                    and self.start > 0
                    and self.peek(1) not in _PRIORITY
                    and not minimum
                ):
                    break
                self.take()
                left += " 的阶乘"
                kind = "factorial"
                continue
            adjacent = self.tokens[self.pos - 1].end() == self.tokens[self.pos].start()
            variable = self.kind() == "indexed" or self.kind() == "name" and len(op) == 1
            implicit = (
                (
                    kind in ("integer", "decimal", "signed")
                    and adjacent
                    and (op in _SYMBOLS or op == "(" or variable)
                )
                or (kind in ("symbol", "power", "subscript", "factorial") and op == "log")
                or (kind in ("fraction", "power") and adjacent and (op in _SYMBOLS or variable))
                or (self.tokens[self.pos - 1][0] == "π" and adjacent and variable)
                or (kind == "group" and op == "(")
            )
            if implicit:
                op = "×"
            prec = _PRIORITY.get(op, -1)
            if prec < minimum:
                break
            saved = self.pos
            if not implicit:
                self.take()
            try:
                if op == "^" and self.peek() in ("(", "{"):
                    rhs, right = self.bracket(depth, self.peek())
                elif (
                    op == "/"
                    and kind in ("integer", "signed")
                    and self.peek().isdecimal()
                    and self.peek(1) in UNITS
                ):
                    # 1/4 kg is a mass. A denominator carrying its own unit
                    # has to be grouped, as in 1/(4 kg).
                    rhs, right = self.atom(depth + 1)
                else:
                    rhs, right = self.parse(prec if op == "^" else prec + 1, depth + 1)
            except ValueError:
                self.pos = saved
                break
            if op == "^":
                left = _power(
                    left, right, rhs not in ("integer", "decimal", "symbol", "signed", "subscript")
                )
                kind = "power"
            elif op == "/" and kind in ("integer", "signed") and rhs == "integer":
                left = (
                    ("负" if left.startswith("负") else "")
                    + right
                    + "分之"
                    + left.removeprefix("负")
                )
                kind = "fraction"
            else:
                left += _OPERATORS[op] + right
                kind = "expression"
        return kind, left


_SHELL = re.compile(
    r"(?<![A-Za-z0-9_])(?:python[23]?|pip[3]?|node|bash|sh|git|ls|cd|curl|docker|gcc|java|ffmpeg)\b[^，。！？；;!?\n]{0,128}$",
    re.I,
)


@lru_cache(maxsize=512)
def technical_spans(text):
    tokens = list(_LEX.finditer(text))
    spans = []
    han_date = "月" in text and ("日" in text or "号" in text)
    i = 0
    while i < len(tokens):
        token = tokens[i]
        k = token.lastgroup
        start = token.start()
        if (
            k == "num"
            or token[0] in ("-", "−")
            or k == "name"
            and token[0].lower() in _MONTHS
            or han_date
            and token[0] in "一二三四五六七八九十"
        ) and (
            span := _calendar(text, start) or _interval(text, start) or _written_size(text, start)
        ):
            spans.append(span)
            while i < len(tokens) and tokens[i].start() < span.end:
                i += 1
            continue
        if (
            token[0] == "-"
            and i + 1 < len(tokens)
            and tokens[i + 1].lastgroup == "name"
            and tokens[i + 1].start() == token.end()
            and start
            and text[start - 1].isspace()
            and _SHELL.search(text[max(0, start - 144) : start])
        ):
            end = tokens[i + 1].end()
            value = text[start:end]
            spans.append(Span(start, end, "option", value, _literal(value)))
            i += 2
            continue
        if k in {"code", "file", "path", "option", "identifier", "version", "dimension", "decade"}:
            value = token[0]
            translation = ""
            if k == "decade":
                reading = _digits(value[:4]) + "年代"
                translation = value[:4] + "年代"
            elif k == "dimension":
                reading = number(value[:-1]) + " D"
            elif k == "version":
                reading = "点".join(number(part) for part in value.removeprefix("v").split("."))
                if value.startswith("v"):
                    reading = "V " + reading
            elif (
                k in ("file", "path")
                and "." in value.rsplit("/", 1)[-1]
                and value.rsplit(".", 1)[1].isalpha()
            ):
                stem, extension = value.rsplit(".", 1)
                extension = " ".join(extension.upper()) if len(extension) <= 3 else extension
                reading = _literal(stem) + "点 " + extension
            else:
                reading = _literal(value)
            spans.append(Span(start, token.end(), k, value, reading, translation))
            i += 1
            continue
        if not (
            k in ("name", "num", "ratio", "indexed")
            or token[0] in _SYMBOLS
            or token[0] in ("(", "√", "+", "-", "−", "±")
        ):
            i += 1
            continue
        if token[0] == "-" and start and text[start - 1].isascii() and text[start - 1].isalpha():
            i += 1
            continue
        parser = _Expression(tokens, i)
        try:
            kind, reading = parser.parse()
        except ValueError:
            i += 1
            continue
        end = tokens[parser.pos - 1].end()
        value = text[start:end]
        if kind in ("integer", "decimal") and "," not in value:
            kind = "number"
        elif kind == "symbol" and value not in _SYMBOLS and value not in _LETTERS:
            if k != "indexed":
                i += 1
                continue
            kind = "formula"
        elif kind not in ("quantity", "scientific", "symbol", "ambiguous"):
            kind = "formula"
        spans.append(Span(start, end, kind, value, reading))
        i = parser.pos
    return tuple(spans)


def formulas(text):
    parts = []
    pos = 0
    for span in technical_spans(text):
        parts.append(text[pos : span.start])
        parts.append(span.reading)
        pos = span.end
    parts.append(text[pos:])
    return "".join(parts).translate(str.maketrans({"∑": "求和", "∫": "积分", **_SYMBOLS}))


_POWERS = {"squared": "2", "cubed": "3"}
_TENS = {
    name: 10 * n
    for n, name in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)
}


@lru_cache(maxsize=512)
def verbal_spans(text):
    """Return source offsets and notation for each verbal math phrase.

    Ambiguous phrases keep their source range with no replacement.

    Parse only small closed terms. A following denominator or ungrouped sum can
    change the scope of a power or function, so preserve that source verbatim.
    Code, paths, identifiers and filenames are single lexer tokens throughout.
    """
    tokens = list(_LEX.finditer(text))

    # ASR can spell a verbal expression as a compound adjective. Treat
    # joining hyphens as whitespace only in this parser. Slice edits from
    # the original text so that unmatched words and their punctuation survive.
    def joiner(i):
        if tokens[i][0] not in ("-", "‐", "‑") or not 0 < i < len(tokens) - 1:
            return False
        left, right = tokens[i - 1], tokens[i + 1]
        return (
            left.end() + 1 == right.start()
            and all(t.lastgroup in ("name", "indexed", "num") for t in (left, right))
            and any(
                t.lastgroup == "name" and len(t[0]) > 1 and t[0] not in _LETTERS
                for t in (left, right)
            )
        )

    tokens = [t for i, t in enumerate(tokens) if not joiner(i)]
    # The longest clause has eleven tokens of lookahead (a signed power
    # including a coefficient, pi and a denominator). Never look past a token.
    words = [t[0] for t in tokens] + [""] * 12
    low = [word.lower() for word in words]
    spans = []

    def symbol(i):
        w = words[i]
        # Do not start a power at the unit suffix in “20s to the 30s”.
        if (
            w in UNITS
            and i
            and tokens[i - 1].lastgroup == "num"
            and tokens[i - 1].end() == tokens[i].start()
        ):
            return ""
        if i < len(tokens) and tokens[i].lastgroup == "indexed":
            return w
        if len(w) == 1 and (w in _GREEK or w.isascii() and w.isalpha() and w != "a"):
            return w
        return _LETTERS.get(w, "")

    def integer(i, ordinal=False):
        w = low[i]
        if w.isdigit() and w.isascii() and len(w) <= 4:
            return w
        return _NUMBER.get(w, "") if ordinal or w in CARDINAL else ""

    def atom(i, *, powered=False):
        if words[i] == "(":
            # A complete written group can be the operand of a verbal
            # power. Do not give just the last term to the exponent.
            parser = _Expression(tokens, i)
            try:
                parser.atom(0)
            except ValueError:
                return "", i + 1
            return text[tokens[i].start() : tokens[parser.pos - 1].end()], parser.pos
        base = symbol(i)
        end = i + 1
        if base and low[end] == "sub" and (index := symbol(end + 1) or integer(end + 1)):
            base, end = base + "_" + index, end + 2
        elif (
            base
            and end < len(tokens)
            and (words[end] in ("_", "^") or tokens[end].lastgroup in ("sub", "super"))
        ):
            # ASR can mix verbal operators with written operands. Use the
            # written parser's precedence, including subscripts inside powers.
            parser = _Expression(tokens, i)
            try:
                if powered:
                    parser.parse(_PRIORITY["^"])
                else:
                    parser.atom(0)
            except ValueError:
                return "", end
            end = parser.pos
            base = text[tokens[i].start() : tokens[end - 1].end()]
        if not base and re.fullmatch(r"\d+\.\d+", words[i]):
            return words[i], end
        return base or integer(i), end

    def group(operand):
        return operand if operand.startswith("(") and operand.endswith(")") else f"({operand})"

    def power(pos, base, start):
        j = pos + (low[pos] == "raised")
        if low[j : j + 2] != ["to", "the"]:
            return None
        j += 2
        explicit = low[j] == "power"
        if explicit:
            j += 1
            j += low[j] == "of"
        signed = low[j] == "negative"
        j += signed
        scalar = integer(j, ordinal=True)
        if scalar and low[j + 1] in ("hundred", "thousand"):
            scale = 100 if low[j + 1] == "hundred" else 1000
            scalar = str(int(scalar) * scale)
            j += 1
            if low[j + 1] == "and" and (low[j + 2] in _NUMBER or low[j + 2] in _TENS):
                return uncertain(start, j + 3)
        elif low[j] in _TENS:
            value = _TENS[low[j]]
            after = j + 2 if low[j + 1] == "-" else j + 1
            if low[after] in CARDINAL[1:10]:
                value += int(_NUMBER[low[after]])
                j = after
            scalar = str(value)
        next_pos = j + 1 if scalar else j
        if low[next_pos] in ("pi", "π"):
            j = next_pos + 1
            factor = symbol(j)
            j += bool(factor)
            if low[j : j + 2] != ["divided", "by"] or not (den := integer(j + 2)):
                return None
            exp = scalar + "π" + factor + "/" + den
            j += 3
        elif scalar:
            if len(scalar) > 4:
                return None
            exp = scalar
            j += 1
            if low[j] in ("st", "nd", "rd", "th") and tokens[j].start() == tokens[j - 1].end():
                j += 1
            j += low[j] == "power"
            if (
                low[j] in ("point", "million", "billion", "hundred", "thousand")
                or low[j] in _NUMBER
            ):
                return None
        else:
            exp, j = atom(j, powered=True)
            if not exp or not (explicit or signed or low[j] in _POWERS):
                return None
            if low[j] in _POWERS:
                exp += "^" + _POWERS[low[j]]
                j += 1
        if low[j] == "/" and exp.isdigit() and (denominator := integer(j + 1)):
            exp += "/" + denominator
            j += 2
        if compound(j):
            next_base, after = atom(j + 1)
            if not (
                low[j] in ("plus", "minus")
                and next_base
                and low[after : after + 2] == ["to", "the"]
            ):
                return uncertain(start, j + 1)
        if signed:
            exp = "-" + exp
        return (base + "^" + (exp if exp.isdigit() else group(exp)), j)

    def uncertain(start, end):
        end = min(end, len(tokens))
        # Do not rewrite a suffix of an unresolved phrase as a separate term.
        # Stop at prose. A second, independent expression in this same
        # sentence must still be available to the parser.
        while end < len(tokens) and (
            compound(end)
            or symbol(end)
            or integer(end, ordinal=True)
            or low[end] in ("by", "the", "of", "power", "negative", "times", "sub", "factorial")
        ):
            end += 1
        spans.append((tokens[start].start(), tokens[end - 1].end(), None))
        return "", end

    def compound(pos):
        if pos < len(tokens) and (
            tokens[pos].lastgroup in ("super", "sub") or _PRIORITY.get(words[pos], 0) >= 3
        ):
            return True
        return low[pos] in (
            "squared",
            "cubed",
            "plus",
            "minus",
            "over",
            "divided",
            "raised",
        ) or low[pos : pos + 2] == ["to", "the"]

    def phrase(i):
        j = i + 1 if low[i] == "the" else i
        if (
            low[j] in ("square", "cube")
            and low[j + 1 : j + 3] == ["of", "negative"]
            and (n := integer(j + 3))
        ):
            if low[j + 4] not in ("point", "hundred", "thousand") and low[j + 4] not in _NUMBER:
                return "(-" + n + ")^" + ("2" if low[j] == "square" else "3"), j + 4
        if low[i : i + 3] == ["square", "root", "of"]:
            arg, end = atom(i + 3)
            if arg:
                # The radical's bar has no spoken endpoint. Preserve the
                # expression when a following operation could lie under it.
                if (
                    compound(end)
                    or low[end] == "times"
                    or symbol(end)
                    or low[end] in _NUMBER
                    or low[end] in _TENS
                    or low[end] in ("point", "hundred", "thousand", "million", "billion")
                    or low[end] == "and"
                    and integer(end + 1)
                    and low[end + 2] == "/"
                ):
                    return uncertain(i, end + 1)
                return "√" + arg, end
        if low[i : i + 2] == ["log", "base"]:
            # "of" closes the base, even when that base is a fraction.
            base, pos = atom(i + 2)
            if base and words[pos] == "/" and (den := integer(pos + 1)):
                base += "/" + den
                pos += 2
            if base and low[pos] == "of":
                arg, end = atom(pos + 1)
                if arg:
                    if compound(end) or low[end] == "times":
                        return uncertain(i, end + 1)
                    if not re.fullmatch(r"[0-9]+|[A-Za-z]", base):
                        if base.startswith("(") and base.endswith(")"):
                            base = base[1:-1]
                        base = "{" + base + "}"
                    return "log_" + base + group(arg), end
        order = i + 1 if low[i : i + 2] == ["big", "o"] else i
        if (words[order] == "O" or order > i) and low[order + 1] == "of":
            arg, end = atom(order + 2, powered=True)
            if arg and low[end] in _POWERS:
                arg += "^" + _POWERS[low[end]]
                end += 1
            if arg and (compound(end) or low[end] in ("log", "times")):
                return uncertain(i, end + 1)
            if arg:
                return "O" + group(arg), end
        if low[i + 1] == "of" and (
            low[i] in ("f", "g", "h", "p")
            or tokens[i].lastgroup == "indexed"
            and words[i][0] in "fgh"
        ):
            arg, end = atom(i + 2)
            if arg and compound(end):
                return uncertain(i, end + 1)
            if arg and low[i] == "p" and low[end] == "given":
                given, end = atom(end + 1)
                if given:
                    if compound(end):
                        return uncertain(i, end + 1)
                    return "P(" + arg + "|" + given + ")", end
            if arg and low[i] != "p":
                return low[i] + group(arg), end
        negative = low[i] == "negative" or (
            low[i] == "minus"
            and (not i or low[i - 1] in ("if", "let", "and", "equals", "=", "times", "plus", "by"))
        )
        base, j = atom(i + 1 if negative else i)
        if not base:
            return None
        if (
            i
            and words[i - 1] == "/"
            and (low[j] in _POWERS or low[j] == "raised" or low[j : j + 2] == ["to", "the"])
        ):
            return uncertain(max(0, i - 2), j + 1)
        if low[i + 1] == "sub" and (compound(j) or low[j] == "times"):
            return uncertain(i, j + 1)
        if low[j] in _POWERS:
            if negative:
                return uncertain(i, j + 1)
            if low[max(0, i - 2) : i] == ["divided", "by"]:
                return uncertain(max(0, i - 3), j + 1)
            return base + "^" + _POWERS[low[j]], j + 1
        if negative and not base.isdigit():
            return None
        if match := power(j, "(-" + base + ")" if negative else base, i):
            return match
        if "_" in base and not negative:
            return base, j
        return None

    i = 0
    while i < len(tokens):
        match = phrase(i)
        if not match:
            i += 1
            continue
        term, end = match
        if term:
            spans.append((tokens[i].start(), tokens[end - 1].end(), term))
        i = end
    return tuple(spans)


def verbal_math(text):
    """Transcribe the closed terms and retain the exact evidence for open ones."""
    result, doubts = [], []
    pos = 0
    for start, end, value in verbal_spans(text):
        if value is None:
            doubts.append(text[start:end])
            continue
        result.extend((text[pos:start], value))
        pos = end
    return "".join(result) + text[pos:], tuple(doubts)


_INFIX = {
    "plus": "+",
    "minus": "−",
    "times": "×",
    "divided by": "÷",
    "equal to": "=",
    "is equal to": "=",
    "equals": "=",
}
_SAID = re.compile(r"\s+(" + "|".join(_INFIX) + r")\s+", re.I)
_SCALAR = r"(?:[0-9]+(?:\.[0-9]+)?|" + "|".join(CARDINAL) + r")"
_COEFFICIENT = re.compile(rf"({_SCALAR})(?:\s+([a-zα-ω](?:_[a-z0-9]+|\^[0-9]+)?))?", re.I)
_SIZE = r"(?:[1-9]\d{0,5}|" + "|".join(CARDINAL[1:]) + r")"
_SHAPE = re.compile(rf"(?<![\w./-])({_SIZE})([ -])by\2({_SIZE})(?![\w-]|\.\d)", re.I)
_GEOMETRY = (
    r"(?:matrix|matrices|images?|kernels?|arrays?|grids?|filters?|tensors?|windows?|regions?|"
    r"pixels?|convolution(?:s|al)?|(?:max |average )?pool(?:s|ing)?)"
)
_GRID = (
    rf"(?:{_GEOMETRY}|sections?|systems?|equations?|patch(?:es)?|blocks?|inputs?|outputs?|"
    r"problems?|examples?|cases?)"
)
_SIZE_HEAD = re.compile(
    rf"\b(?:{_GRID} (?:is|are|of)|(?:size|shape|resolution|dimensions?)(?: is| are| of)?)$",
    re.I,
)
_EXTENT = re.compile(
    r"(?<![a-zA-Z0-9_./α-ω-])([1-9][0-9]{0,5})\s*[xX×]\s*([1-9][0-9]{0,5})"
    r"(?:\s*([cmk]m|厘米|毫米|千米))?+(?![a-zA-Z0-9_α-ω/-]|\.[A-Za-z0-9])"
)


def _written_size(text, start):
    """A written '3x4' can also mean 3 times the variable x4."""
    if not (m := _EXTENT.match(text, start)):
        return None
    before, after = text[:start].rstrip(), text[m.end() :].lstrip()
    # Do not turn part of a larger expression or a third axis into a new fact.
    if (
        before[-1:] in _PRIORITY
        or after[:1] in _PRIORITY
        or before[-1:].isnumeric()
        or after[:1].isnumeric()
        or re.search(r"\d\s*[xX]$", before)
        or re.match(r"[xX]\s*\d|[%％]", after)
    ):
        return None
    if not (
        m[3]
        or re.match(rf"{_GEOMETRY}\b", after, re.I)
        or re.match(
            r"(?:的\s*)?(?:矩阵|卷积|图像|网格|像素|区域|窗口|数组|滤波器|方程组|张量|(?:最大|平均)?(?:汇聚|池化))",
            after,
        )
        or re.search(r"(?:大小|尺寸|分辨率|形状|矩阵|卷积核)\s*(?:为|是)?$", before)
        or _SIZE_HEAD.search(before)
        and re.match(r"(?:$|[,;:!?.)])", after)
    ):
        return None
    unit = m[3] or ""
    reading = number(m[1]) + "乘" + number(m[2]) + UNITS.get(unit, unit)
    written = m[1] + "×" + m[2] + unit
    return Span(start, m.end(), "formula", m[0], reading, written)


def _coefficient(term):
    """Render a spoken scalar or coefficient without changing a variable's case."""
    if not (m := _COEFFICIENT.fullmatch(term)):
        return term
    value = m[1].lower()
    return _NUMBER.get(value, value) + (m[2] or "")


def _dimensions(m):
    """A size, not a calculation such as 'divide 12 by 3' or the idiom 'one by one'."""
    before, after = m.string[: m.start()], m.string[m.end() :]
    # A noun or a clause boundary must close the second dimension. The
    # first digits of a fraction, longer spoken number or 3-D shape cannot.
    noun = re.match(rf" (?:{_GRID}|part of an? image)\b| (?-i:[cmk]m)\b(?!\s*[/^²³])", after, re.I)
    if not noun and not re.match(r"\s*(?:$|[,;:!?.)])", after):
        return m[0]
    shape = before.endswith(" ") and _SIZE_HEAD.search(before.rstrip())
    adjective = noun and (
        not before
        or m[2] == "-"
        or re.search(
            r"\b(?:the|that|this|first|next|last|every|each|an?|in|same|its|of|from|to|another) $",
            before,
            re.I,
        )
    )
    if not (shape or adjective):
        return m[0]
    left, right = _coefficient(m[1]), _coefficient(m[3])
    if left == right == "1" and m[2] == " " and not shape:
        return m[0]
    return left + "×" + right


def signed_sequence(text):
    """Every value carries a sign. The lecturer may be dictating vector entries."""
    return re.fullmatch(
        rf"(?:(?:minus|negative|plus) {_SCALAR} ){{2,}}(?:minus|negative|plus) {_SCALAR}",
        text.strip().rstrip(".,;:?!"),
        re.I,
    )


def arithmetic(text):
    """Transcribe only a closed, completely parsed statement. Never evaluate it."""
    parts = _SAID.split(text)
    if len(parts) < 3 or signed_sequence(text):
        return None
    for i, term in enumerate(parts):
        if i % 2:
            parts[i] = _INFIX[term.lower()]
        elif match := re.fullmatch(r"(?i)(minus|negative) (.+)", term):
            # A spoken sign on a power has two plausible scopes.
            if (
                "^" in term
                or any(c in _SUPER for c in term)
                or (i and parts[i - 1] == "+" and match[1].lower() == "minus")
            ):
                return None
            operand = _coefficient(match[2])
            if i and parts[i - 1] == "÷" and re.search(r"\d[a-zα-ω]", operand, re.I):
                # "divided by minus three x" need not put x in the denominator.
                return None
            signed = "−" + operand
            parts[i] = f"({signed})" if i and parts[i - 1] != "=" else signed
        else:
            parts[i] = _coefficient(term)
    candidate = " ".join(parts)
    spans = technical_spans(candidate)
    if len(spans) == 1 and spans[0].kind == "formula" and spans[0].text == candidate:
        return candidate
    return None


_SIGN = re.compile(r"^(?:minus|negative) ", re.I)
_ENTRY = re.compile(rf"(?:minus |negative )?{_SCALAR}", re.I)
_NUMERIC_TAIL = re.compile(
    rf"(?:^|\b(?:say|calculate|compute|evaluate|write) |[,;:] (?:plus )?)"
    rf"(?P<expr>{_ENTRY.pattern}(?:{_SAID.pattern}{_ENTRY.pattern})+)[,.?!;:]*\s*$",
    re.I,
)
_ITEM = rf"(?:an? )?{_ENTRY.pattern}"
_LIST = re.compile(
    rf"(?<![\w./-]){_ITEM}(?:(?:,\s+(?:and\s+)?|\s+and\s+){_ITEM}){{1,15}}"
    r"(?=$|[,.;:!?)](?!\d)|\s+(?:in|as|on|for|respectively|are|form|that|which)\b|"
    r"\s+(?:and|or|but)\s+(?!an?\b))",
    re.I,
)
_VECTOR = re.compile(
    rf"\bvector ((?:{_ENTRY.pattern} ){{1,7}}{_ENTRY.pattern})(?=[.?!,;]?\s*$)", re.I
)
_END_VALUE = r"(?=$|[,.;:!?)](?!\d)|\s+(?:--|—|(?:which|that)\b))"
_SIGNED_VALUE = re.compile(
    rf"\b(is|was|be) (?:a )?((?:minus|negative) {_SCALAR}){_END_VALUE}", re.I
)
_VECTOR_NOUN = r"(?:vector|coordinates|ordered pair|(?:right|left)[- ]hand side)"
_VECTOR_VALUE = re.compile(
    rf"\b((?:{_VECTOR_NOUN}|solution)(?: [a-z])? "
    r"(?:is|was|are|were|equals|(?:would|will|must|should|happened to) be)) "
    rf"((?:{_SCALAR} ){{1,7}}{_SCALAR}){_END_VALUE}",
    re.I,
)
_EQUATION_LEAD = re.compile(
    r"^(?:(?:and|but|or|so|then)\s+)?(?:(?:if|when|where|let|take|suppose|assume|"
    r"consider|we (?:get|have|obtain|write)|let me (?:take|write))\s+)?",
    re.I,
)


def ambiguous_entries(text):
    """'Vectors a one and a two' may name a₁ and a₂, not the values 1 and 2."""
    if re.search(r"\b(?:vectors?|matri(?:x|ces)|rows?|columns?|basis|plane)\b", text, re.I):
        for match in _LIST.finditer(text):
            if len(re.findall(r"\ba ", match[0], re.I)) >= 2:
                return match


def spoken_equations(text):
    """Only rewrite complete equations and unambiguous signed enumerations in prose."""

    def render(term):
        return ("−" if _SIGN.match(term) else "") + _coefficient(_SIGN.sub("", term))

    def enumeration(match):
        entries = [render(term) for term in _ENTRY.findall(match[0])]
        return ", ".join(entries[:-1]) + " and " + entries[-1]

    def coordinates(match):
        entries = match[2].split()
        # A group of three digits may instead be the tail of a large number.
        if any(len(s) == 3 and s.isdigit() for s in entries[1:]):
            return match[0]
        return match[1] + " (" + ", ".join(map(render, entries)) + ")"

    def signed_list(match):
        # Consume all entries together, including repeated articles and
        # comma lists. Unsigned "a one and a two" could name a₁ and a₂.
        if not re.search(r"\b(?:minus|negative) ", match[0], re.I):
            return match[0]
        prefix = match.string[: match.start()].rstrip()
        # "x minus two and three" starts with a binary minus.
        if (
            match[0].lower().startswith("minus ")
            and prefix
            and not re.search(r"[,;:(]$|\b(?:and|are|is|with|of|contains?|has|have)$", prefix, re.I)
        ):
            return match[0]
        if re.search(r"\b(?:point|over|hundred|thousand)$", prefix, re.I):
            return match[0]
        if re.search(r"\ban? ", match[0], re.I):
            return enumeration(match)
        # Keep the original punctuation, especially before a continuation.
        return _ENTRY.sub(lambda m: render(m[0]), match[0])

    text = _SHAPE.sub(_dimensions, text)
    # Leave the lecturer's lead-in, continuation and punctuation intact.
    # Parse all factors together, including the sign of each multiplier.
    if tail := _NUMERIC_TAIL.search(text):
        expr = arithmetic(tail["expr"])
        if expr and "=" not in expr:
            return text[: tail.start("expr")] + expr + text[tail.end("expr") :]
    text = _LIST.sub(signed_list, text)
    text = _SIGNED_VALUE.sub(lambda m: m[1] + " " + render(m[2]), text)
    # Unpunctuated components are common in dictated linear algebra. Require
    # independent context: a bare “vector zero three” could be a test case ID.
    if re.search(rf"\b{_VECTOR_NOUN}\b", text, re.I):
        text = _VECTOR_VALUE.sub(coordinates, text)
    if match := _VECTOR.search(text):
        if re.search(
            r"\b(?:components?|entries|coordinates?|(?:right|left)[- ]hand sides?|"
            r"(?:column|row) vector)\b",
            text,
            re.I,
        ):
            text = (
                text[: match.start(1)]
                + "with components "
                + enumeration(match)
                + text[match.end() :]
            )
    if not re.search(r"\b(?:equals|equal to)\b", text, re.I):
        return text
    # Keep all explanatory text. A hesitation inside an expression must not
    # turn a unary minus into subtraction from the preceding equation.
    head = _EQUATION_LEAD.match(text).end()
    body = text[head:]
    end = re.search(r"(?:,\s*(?:let['’]s )?say)?[.,;:?!]*\s*$", body, re.I).start()
    statement, tail = body[:end], body[end:]
    clean = re.sub(r"(?i)\b(plus|minus|times|equals),\s*say,\s+", r"\1 ", statement)
    if not head and clean == statement and not tail.strip(". "):
        return text
    equation = arithmetic(clean)
    if not equation or "=" not in equation:
        return text
    return text[:head] + ("say, " if clean != statement else "") + equation + tail
