"""Deterministic written-to-spoken conversion. No code or formula is evaluated."""

from __future__ import annotations

import re

from .common import DubError

_DIGITS = "零一二三四五六七八九"
_HAN = r"\u3400-\u9fff"
_SUPER = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_SUB = "₀₁₂₃₄₅₆₇₈₉"
_GREEK = {
    "α": "阿尔法",
    "β": "贝塔",
    "γ": "伽马",
    "δ": "德尔塔",
    "Δ": "德尔塔",
    "ε": "艾普西龙",
    "ζ": "泽塔",
    "θ": "西塔",
    "λ": "兰姆达",
    "μ": "缪",
    "π": "派",
    "σ": "西格玛",
    "φ": "斐",
    "ω": "欧米伽",
    "Ω": "欧米伽",
}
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
}
_ATOM = r"(?:[A-Za-zα-ωΔΩ]|\d+(?:\.\d+)?)"


def parse_glossary(value):
    """Compile one channel dictionary into translation hints and pronunciations."""

    def valid(s):
        return isinstance(s, str) and s.strip() == s and 0 < len(s) <= 120 and s.isprintable()

    if not isinstance(value, dict):
        raise DubError("--glossary 需要 UTF-8 JSON 对象。")
    targets, readings = {}, {}
    seen = set()
    for term, rule in value.items():
        if (
            not valid(term)
            or term.casefold() in seen
            or not isinstance(rule, dict)
            or set(rule) - {"keep", "translation", "spoken"}
        ):
            raise DubError(f"术语 {term!r} 的字段无效或源词重复。")
        seen.add(term.casefold())
        keep = rule.get("keep", False)
        target = term if keep else rule.get("translation")
        if not isinstance(keep, bool) or not valid(target) or (keep and "translation" in rule):
            raise DubError(f"术语 {term!r} 请指定 keep 为 true 或提供 translation 译法。")
        targets[term] = target
        if "spoken" in rule:
            reading = rule["spoken"]
            if (
                not valid(reading)
                or not any(c.isalnum() for c in reading)
                or (target in readings and readings[target] != reading)
            ):
                raise DubError(f"术语 {term!r} 的 spoken 读法无效或冲突。")
            readings[target] = reading
    return targets, readings


def _pronounce_terms(text, readings):
    if not readings:
        return text
    options = "|".join(map(re.escape, sorted(readings, key=len, reverse=True)))
    return re.sub(
        r"(?<![A-Za-z0-9_])(?:" + options + r")(?![A-Za-z0-9_])", lambda m: readings[m[0]], text
    )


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


def number(token):
    """Read a signed decimal string. Keep long identifiers and leading zeros digit by digit."""
    sign = "负" if token.startswith(("-", "−")) else ""
    whole, _, decimal = token.lstrip("−-").partition(".")

    def digits(value):
        return "".join(_DIGITS[int(c)] for c in value)

    if len(whole) > 12 or len(whole) > 1 and whole.startswith("0"):
        body = digits(whole)
    else:
        body = numeral(int(whole))
    return sign + body.replace("二千", "两千") + ("点" + digits(decimal) if decimal else "")


def _operand(s):
    if re.fullmatch(r"[-−]?\d+(?:\.\d+)?", s):
        return number(s)
    if s.startswith(("-", "−")):
        return "负" + _operand(s[1:])
    return _GREEK.get(s, s)


def _power_parts(base, exponent):
    power = {"2": "平方", "3": "立方"}.get(exponent, _operand(exponent) + "次方")
    return _operand(base.strip("()")) + "的" + power


def _exponent_group(match):
    """Keep the exponent boundary audible even with more than one operand."""
    base, body = match[1], match[2]
    if re.fullmatch(r"[a-zA-Z]|[-−]?\d+", body):
        return _power_parts(base, body)
    return _operand(base) + "的，" + formulas(body) + "，次方"


def _subscript(match):
    index = match[2] or match[3].translate(str.maketrans(_SUB, "0123456789"))
    label = match[1] + " 下标 " + _operand(index)
    return _power_parts(label, match[4]) if match[4] else label


def _parenthesized(match):
    # Only flat arithmetic groups. Do not rewrite a function call or ordinary prose.
    body, suffix = match[2], match[3]
    if not re.search(r"[a-zA-Zα-ω\d]\s*[+\-−*/×÷^]", body):
        return match[0]
    if re.search(r"[a-zA-Z]{2,}", body):
        return match[0]
    group = "左括号，" + formulas(body) + "，右括号"
    if match[1]:
        group = "根号下，" + group
    if suffix == "!":
        return group + "的阶乘"
    return _power_parts(group, suffix[1:]) if suffix else group


def formulas(text):
    """A narrow grammar for frequent lecture notation, with explicit operand order."""
    text = re.sub(
        r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?!\d|,\d)",
        lambda m: m[0].replace(",", ""),
        text,
    )
    # In numeric notation e is the power of ten marker, not Euler's number.
    text = re.sub(
        r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)[eE]([+\-−]?\d{1,4})(?![A-Za-z0-9_]|\.\d)",
        lambda m: m[1] + "乘以" + _power_parts("10", str(int(m[2].replace("−", "-")))),
        text,
    )
    text = re.sub(
        r"(?<=[A-Za-z0-9α-ω)₀-₉])([⁻⁺]?[" + _SUPER + r"]+)",
        lambda m: "^" + m[1].lstrip("⁺").translate(str.maketrans(_SUPER + "⁻", "0123456789-")),
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_])(" + _ATOM + r")\s*\^\s*\(([a-zA-Z0-9α-ω+\-−*/ ]{1,25})\)",
        _exponent_group,
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_])(?:大\s*)?O\s*\(([^()]{1,36}|[^()]{0,20}\([^()]{1,20}\)[^()]{0,20})\)",
        r"大 O，\1",
        text,
    )
    text = re.sub(r"(?<![A-Za-z])([a-z])\s*(?=log(?:_|\s|\(|[₀-₉]))", r"\1 乘以 ", text)
    text = re.sub(
        r"(?<![A-Za-z])log(?:_(\d+)|(["
        + _SUB
        + r"]+))\s*(?:\(("
        + _ATOM
        + r")\)|("
        + _ATOM
        + r"))(?![A-Za-z0-9])",
        lambda m: "以"
        + number((m[1] or m[2]).translate(str.maketrans(_SUB, "0123456789")))
        + "为底，"
        + _operand(m[3] or m[4])
        + "的对数",
        text,
    )
    names = {"log": "对数", "ln": "自然对数", "sin": "正弦", "cos": "余弦", "tan": "正切"}
    text = re.sub(
        r"(?<![A-Za-z])("
        + "|".join(names)
        + r")(?:\s*\(("
        + _ATOM
        + r")\)|\s+("
        + _ATOM
        + r"))(?![A-Za-z0-9])",
        lambda m: _operand(m[2] or m[3]) + "的" + names[m[1]],
        text,
    )
    text = re.sub(r"(?<![A-Za-z0-9_])([fgh])\((" + _ATOM + r")\)", r"\1 \2", text)
    text = re.sub(
        r"(?:√\s*(" + _ATOM + r")|(?:sqrt|√)\s*\((" + _ATOM + r")\))(?![A-Za-z0-9])",
        lambda m: "根号" + _operand(m[1] or m[2]),
        text,
    )
    text = re.sub(
        r"(√|sqrt)?\(([a-zA-Zα-ω\d .+\-−×÷*/^_]{1,36})\)(!(?!=)|\^[-−]?\d+)?",
        _parenthesized,
        text,
    )
    text = re.sub(r"(?<=\d)(?=左括号)", "乘以", text)
    # Exponentiation binds more tightly than unary minus. Keep the two readings distinct.
    text = re.sub(
        r"(^|[，。；：、(\[=≠<>≤≥×*/÷+\u3400-\u9fff])\s*[-−]("
        + _ATOM
        + r")\s*\^\s*([-−]?\d+|[A-Za-z])(?![A-Za-z0-9]|\.\d)",
        lambda m: m[1] + _power_parts(m[2], m[3]) + "的相反数",
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_])([A-Za-z])(?:_([A-Za-z]|\d+)|(["
        + _SUB
        + r"]+))(?![A-Za-z0-9_])(?:\^([-−]?\d+|[a-z])(?![A-Za-z0-9_]))?",
        _subscript,
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_.])(\([-−]"
        + _ATOM
        + r"\)|"
        + _ATOM
        + r")\s*\^\s*([-−]?\d+|[A-Za-z])(?![A-Za-z0-9]|\.\d)",
        lambda m: _power_parts(m[1], m[2]),
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_./])([-−]?\d{1,4})\s*/\s*(\d{1,4})(?![a-zA-Z0-9_/]|\.\d)",
        lambda m: ("负" if m[1].startswith(("-", "−")) else "")
        + number(m[2])
        + "分之"
        + number(m[1].lstrip("-−")),
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z\d_.])(\d+)(?=[a-zα-ω](?![a-zA-Z0-9])|πi(?![a-zA-Z0-9]))", r"\1乘以", text
    )
    text = re.sub(r"(?<![A-Za-z\d_.])(\d+)π(?=[a-z](?![A-Za-z0-9]))", r"\1乘以π", text)
    text = re.sub(r"π([a-z])(?![a-zA-Z0-9])", r"派乘以 \1", text)
    text = re.sub(r"(?<![A-Za-z0-9_])([a-zN])!(?!=)", r"\1 的阶乘", text)
    text = re.sub(r"(?<![A-Za-z0-9_])(\d+)!(?=\s*[+*/×÷=<>−-])", r"\1 的阶乘", text)
    text = re.sub(r"^(\d+)!(?=[。.]?$)", r"\1 的阶乘", text)
    text = re.sub(r"(?<=\d)°(?![CF])", "度", text)
    text = re.sub(r"→\s*∞", "趋于无穷大", text)
    text = re.sub(r"±(?=根号)", "正负", text)
    ops = "|".join(map(re.escape, _OPERATORS))
    text = re.sub(
        r"(?<![A-Za-z0-9_])("
        + _ATOM
        + r"|平方|立方|次方|相反数|阶乘|右括号|对数|正弦|余弦|正切|[零一二三四五六七八九十])\s*("
        + ops
        + r")\s*(?=-?"
        + _ATOM
        + r"(?![A-Za-z0-9_])|根号|左括号|[零一二三四五六七八九十百千万负])",
        lambda m: m[1] + _OPERATORS[m[2]],
        text,
    )
    text = re.sub(r"乘以\s*以(?=[零一二三四五六七八九十百千])", "乘以，以", text)
    return text.translate(
        str.maketrans(
            {
                **_GREEK,
                "∞": "无穷大",
                "∑": "求和",
                "∫": "积分",
                "∈": "属于",
                "∉": "不属于",
                "ℝ": "实数集",
                "ℕ": "自然数集",
                "ℤ": "整数集",
                "ℚ": "有理数集",
                "ℂ": "复数集",
            }
        )
    )


def spoken(text, readings=None):
    """Create the exact TTS script without changing the visible cue."""
    text = _pronounce_terms(text, readings)
    text = re.sub(r"[「」『』“”\"《》]", "", text)
    text = re.sub(r"(?<![A-Za-z0-9_])C\+\+(?!\+)", "C plus plus", text)
    text = re.sub(r"(?<![A-Za-z0-9_])C#", "C sharp", text)
    text = re.sub(r"(?i)(?<![a-z])(HTTP|HTTPS)/(\d)", r"\1 \2", text)
    text = re.sub(r"(?<![A-Za-z])PyTorch(?![A-Za-z])", "Pie Torch", text)
    text = re.sub(r"(?i)(?<![A-Za-z0-9_])UTF-(8|16|32)(?![a-z0-9])", r"U T F \1", text)
    text = re.sub(r"(?<=C plus plus)(?=\d)", " ", text)
    text = re.sub(
        r"(?<![\d.])((?:19|20)\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?![\d.])",
        lambda m: m[1] + "年" + str(int(m[2])) + "月" + str(int(m[3])) + "日",
        text,
    )
    text = re.sub(
        r"(?<![\d.])((?:19|20)\d\d)\s*年",
        lambda m: "".join(_DIGITS[int(c)] for c in m[1]) + "年",
        text,
    )
    text = formulas(text)
    text = re.sub(
        r"(?<=\d)\s*(KiB|MiB|GiB|KB|MB|GB|TB|GHz|MHz|ms|Hz)(?![A-Za-z])",
        lambda m: {
            "KB": "千字节",
            "MB": "兆字节",
            "GB": "吉字节",
            "TB": "太字节",
            "GHz": "吉赫兹",
            "MHz": "兆赫兹",
            "ms": "毫秒",
            "Hz": "赫兹",
        }.get(m[1], " " + " ".join(m[1])),
        text,
    )
    text = re.sub(r"([A-Za-z0-9])\.(?=[A-Za-z])", r"\1 点 ", text)
    text = re.sub(r"(?i)(?<![A-Za-z0-9.])\.(?=(?:py|js|ts|sh|css|php)(?![a-z]))", "点 ", text)
    text = re.sub(
        r"(?i)(?<=点 )([a-z]{2,3})(?![a-z])",
        lambda m: " ".join(m[1].upper())
        if m[1].lower() in {"py", "js", "ts", "sh", "rb", "php", "cpp", "css"}
        else m[1],
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z])([A-Z]{2,4})(?=\s+[A-Z][a-z]|\d)", lambda m: " ".join(m[1]) + " ", text
    )
    text = re.sub(
        r"(?<![\d.])([-−]?\d+(?:\.\d+)?)\s*[%％]",
        lambda m: ("负" if m[1][0] in "-−" else "") + "百分之" + number(m[1].lstrip("-−")),
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_.])[-−]?\d+(?:\.\d+)?(?![A-Za-z0-9_]|\.\d)", lambda m: number(m[0]), text
    )
    text = re.sub(r"(?<=[" + _HAN + r"])(?=[A-Za-z])|(?<=[A-Za-z])(?=[" + _HAN + r"])", " ", text)
    text = re.sub(r"[（(][）)]", "，左右括号，", text)
    text = re.sub(r"[（(）)【】]", "，", text)
    text = re.sub(r"(?<=[" + _HAN + r"])\s+(?=[" + _HAN + r"])", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ，,、；;：:…—")
    if text and text[-1] not in ".。？！!?":
        text += "。"
    return text


def reading_notes(text, script, transcript=""):
    """Leave ambiguous homophones for the editor. A new seed cannot disambiguate them."""
    notes = []
    if re.search(
        r"[\\^_{}∫∑Σ∏≡∀∃∂∇√∝∧∨⊕±≥≤≠∞×÷=→≈°²³¹\u2070-\u209F]|(?:\w\s*[<>+*/]\s*[\w，。])", script
    ) or re.search(r"[∫∑∏]|(?:lim|sqrt)\s*\(", text):
        notes.append("复杂符号读法需核对")
    heard = re.sub(r"\s", "", transcript)
    for a, b in [
        ("复数", "负数"),
        ("指数", "质数"),
        ("导数", "倒数"),
        ("复值", "复制"),
        ("模长", "魔掌"),
    ]:
        if (a in script and b in heard and a not in heard) or (
            b in script and a in heard and b not in heard
        ):
            notes.append(f"相近读音需核对（{a}、{b}）")
    return notes
