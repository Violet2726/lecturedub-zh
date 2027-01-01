"""Translate local semantic groups atomically, preserving user corrections."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
import hashlib
import json
import math
import time
import re

from .common import MIN_TEMPO, DubError, Job, digest, progress, read, write
from .mt_backend import Translator
from .language import spoken
from .notation import (
    CARDINAL as _CARDINAL,
    ORDINAL,
    UNITS,
    number,
    numeral as _numeral,
    technical_spans,
    formulas,
    linear_fractions,
    prose,
    without_code,
    ungroup,
    verbal_math,
    spoken_equations,
    arithmetic,
)
from .semantics import HALF, _CN, audit, half_count, comparison_only, role_check, variable_deficit
from .subtitles import (
    Cue,
    compact,
    dialogue,
    has_text,
    overlaps,
    read_srt,
    srt,
    turns,
    without_role,
)

VERSION = "hy-mt3-03e24699-q8-utterance-v30"
# Keep the delimiters from the pinned Chinese model card in the request identity.
CONTEXT_PROMPT = "请结合背景信息{task}\n\n【待翻译文本】\n{source}"
HAN = re.compile(r"[\u3400-\u9fff]")
WORDS = re.compile(r"[A-Za-z0-9]+(?:[-'’][a-zA-Z]+)*")


_FORM = re.compile(r"(\(-\d{1,4}\)|\d{1,4}|[a-zA-Zα-ω])\^(\d{1,4})")


_DENOMINATORS = {
    **{word: i for i, word in enumerate(ORDINAL) if i >= 3},
    "quarter": 4,
    "half": 2,
    "halve": 2,
}
_UNIT_AFTER_NUMBER = "|".join(re.escape(u) for u in sorted(set(UNITS.values())) if u[0] in _CN)
_FRACTION_WORDS = re.compile(
    r"\b(an?|\d{1,4}|" + "|".join(_CARDINAL[1:]) + r")[ -](" + "|".join(_DENOMINATORS) + r")(s?)\b",
    re.I,
)
_FRACTION = re.compile(r"(?<![A-Za-z0-9./])(\d{1,4})\s*/\s*(\d{1,4})(?![/\d]|\.\d)")


def _fraction_word(m):
    if any(
        s.kind in {"file", "path", "identifier", "option", "code"} and s.start <= m.start() < s.end
        for s in technical_spans(m.string)
    ):
        return m[0]
    count = m[1].lower()
    if count in ("a", "an"):
        top = 1
    else:
        top = int(count) if count.isdigit() else _CARDINAL.index(count)
    # In "a fifth root", "third-party" and "a fourth example" the
    # ordinal modifies a noun. Converting these to fractions changes the math.
    tail = m.string[m.end() :]
    powered = re.match(r"\s+(?:squared|cubed|(?:raised\s+)?to\s+the)\b", tail, re.I)
    if (
        top == 1
        and not powered
        and re.match(r"[- ]+[a-z]", tail, re.I)
        and not re.match(
            r"\s+(?:of|is|are|equals?|plus|minus|times|divided|as|and|or|in|by|to|from|greater|less)\b",
            tail,
            re.I,
        )
    ):
        return m[0]
    if bool(m[3]) != (top != 1):
        return m[0]
    fraction = f"{top}/{_DENOMINATORS[m[2].lower()]}"
    return f"({fraction})" if powered else fraction


def _fraction_hints(source):
    return {
        f"{m[1]}/{m[2]}": _numeral(int(m[2])) + "分之" + _numeral(int(m[1]))
        for span in technical_spans(_source_text(source))
        if span.kind in ("formula", "quantity")
        for m in _FRACTION.finditer(linear_fractions(span.text))
    }


def _powers(source):
    # A regex search inside a larger expression would rewrite just the inner
    # power of e^(-x^2), changing the spelling and potentially its scope.
    return {
        m[0]: formulas(m[1]) + "的" + number(m[2]) + "次方"
        for span in technical_spans(_source_text(source))
        if span.kind == "formula" and (m := _FORM.fullmatch(span.text))
    }


def _render_math(source, text):
    hints = _fraction_hints(source)
    if hints:

        def render_fractions(part):
            for token, words in hints.items():
                # Do not turn the suffix of 十四分之三 into 3/4.
                part = re.sub(
                    rf"(?<![{_CN}点]){words}(?=(?![{_CN}点])|{_UNIT_AFTER_NUMBER})", token, part
                )
            return part

        text = prose(text, render_fractions)
    powers = _powers(source)
    if not powers:
        return text
    result, pos = [], 0
    for span in technical_spans(text):
        key = re.sub(r"\s+", "", span.text)
        if span.kind == "formula" and key in powers:
            result.extend([text[pos : span.start], key if key in source else powers[key]])
            pos = span.end
    result.append(text[pos:])
    return "".join(result)


# A general computing glossary. Auto-enable only when several independent
# programming cues occur. Channel-specific rules take precedence.
def suggest_terms(cues):
    signals = (
        r"\bpython\b",
        r"\bprogramming\b",
        r"\b(?:writ\w*|debug\w*) code\b",
        r"\bVS code\b",
        r"\bsource code\b",
        r"\bterminal window\b",
        r"\bcommand line\b",
        r"\bsyntax error\b",
        r"\bdebugg\w*\b",
        r"\bcompil\w+\b",
        r"\b(?:javascript|typescript|golang|rust)\b",
        r"\btext editor\b",
        r"\b(?:function calls?|call stack|formal parameters?|actual arguments?)\b",
        r"\b(?:global|local|function|variable) scope\b",
        r"\b(?:assignment|return|print) statements?\b",
        r"\b(?:pytorch|tensorflow|kubernetes|docker)\b",
        r"\b(?:data structures?|machine code|binary search|garbage collection)\b",
        r"\b(?:neural networks?|gradient descent|backpropagation)\b",
        r"\b(?:malloc|memory allocation|compilers?|source files?|runtime errors?)\b",
    )
    body = " ".join(c.text for c in cues)
    hints = {
        "take you literally": "按字面意思理解你的话",
        "take it literally": "按字面意思理解",
        "mental and technical": "思维和技术两方面",
        "by no means": "绝非",
        "don't have to": "不一定要",
        "not necessarily": "不一定",
        "feel free to": "尽管",
        "to a certain extent": "在一定程度上",
        "constructive interference": "相长干涉",
        "destructive interference": "相消干涉",
        "time complexity": "时间复杂度",
        "space complexity": "空间复杂度",
        "operating system": "操作系统",
        "standard deviation": "标准差",
        "conditional probability": "条件概率",
        "throughput": "吞吐量",
        "general-purpose": "通用",
        "diving right in": "直接上手",
    }
    code = sum(bool(re.search(p, body, re.I)) for p in signals)
    shared = (r"\b(?:arguments|parameters)\b", r"\bvariables\b", r"\bfunctions\b")
    if code + sum(bool(re.search(p, body, re.I)) for p in shared) >= 3:
        hints.update(read(Path(__file__).with_name("programming.json")))
        if re.search(r"\bpython(?:3)?\b|\.py\b", body, re.I) and re.search(
            r"\b(?:returns?|returning|returned|the value|the type)\s+none\b(?!\s+of\b)|\bNoneType\b",
            body,
            re.I,
        ):
            hints.update({"NoneType": "NoneType", "None": "None"})
        # Statistics and machine learning share this vocabulary. Only
        # programming-specific evidence supports the function-call senses.
        if code < 3:
            for term in ("argument", "arguments", "parameter", "parameters", "scope"):
                hints.pop(term, None)
    math_terms = (
        r"\b(?:matrices|matrix|vectors?)\b",
        r"\b(?:determinants?|invertible|linear systems?|linear equations?|unknowns)\b",
        r"\b(?:eigenvalues?|eigenvectors?|linear transformation)\b",
        r"\b(?:probability|random variables?|expected value)\b",
        r"\b(?:variance|covariance|standard deviation)\b",
        r"\b(?:distributions?|Gaussians?|central limit theorem)\b",
        r"\b(?:convolutions?|Fourier transform|density functions?)\b",
        r"\b(?:derivatives?|chain rule|calculus)\b",
        r"\b(?:equations?|square root|logarithm|multiply|dot product)\b",
        r"\bpolynomials?\b",
        r"\bexponents?\b",
        r"\bcoefficients?\b",
        r"\bsubsets?\b",
        r"\bdivisible by\b",
        r"\bcomplex (?:plane|numbers?)\b",
        r"\b(?:integrals?|primes?|roots of unity)\b",
        r"\bpower (?:of|series)\b",
    )
    if sum(bool(re.search(t, body, re.I)) for t in math_terms) >= 3:
        hints.update(read(Path(__file__).with_name("math.json")))
    # Signal convolution and the null space of a matrix share vocabulary
    # with image processing. Require evidence of an image grid.
    if all(
        re.search(r"\b" + pattern + r"\b", body, re.I)
        for pattern in ("convolution(?:s|al)?", "pixels?", "(?:images?|filters?)")
    ):
        hints.update(
            {
                "kernel": "卷积核",
                "kernels": "卷积核",
                "feature map": "特征图",
                "feature maps": "特征图",
                "stride length": "步幅",
                "filter matrix": "滤波矩阵",
                "filters": "滤波器",
                "max pool": "最大池化",
            }
        )
    return hints


def _radicals(source):
    """Retain spoken operator order without supplying the missing end of the bar."""
    hints = {}
    for phrase in verbal_math(source)[1]:
        match = re.fullmatch(r"square root of (.+)", phrase, re.I)
        if not match:
            continue
        body, uncertain = verbal_math(match[1])
        if uncertain:
            continue
        expr = arithmetic(re.sub(r"(?i)\bover\b", "divided by", body))
        if expr:
            hints[phrase] = "根号" + formulas(expr)
    return hints


_PYTHON_NONE = re.compile(
    r"""(?<![\w./\\='"‘“-])none( ?type)?(?![\w/\\('"’”]|\.\w|\s+of\b)""", re.I
)


def _python_cue(cue, glossary, suggestions):
    """Distinguish the Python singleton from a negative pronoun in model input."""
    text = cue.text
    if "None" not in suggestions or "none" not in text.lower():
        return cue
    if any(
        key not in suggestions and "none" in key.lower() and key.lower() in text.lower()
        for key in glossary
    ):
        return cue

    def name(m):
        value = "NoneType" if m[1] else "None"
        return value if value in suggestions else m[0]

    return Cue(cue.start, cue.end, prose(text, lambda s: _PYTHON_NONE.sub(name, s)))


def terms_for(source, glossary):
    # Inline code has its own exact preservation rule.
    natural = without_code(source)
    protected = {
        term: term
        for term in re.findall(
            r"(?<![a-zA-Z0-9_])(?:O\s*\([^()]{1,32}\)|CLI|API|CPU|GPU|HTTP(?:S|/3)?|TCP|UDP|JSON|QUIC|SQL|PyTorch|TensorFlow|Docker|Kubernetes|GitHub|Redis|C\+\+|C#|[a-zA-Z]+_[a-zA-Z0-9]+)(?![a-zA-Z0-9_])",
            natural,
        )
    }
    return (
        {
            span.text: span.translation or span.text
            for span in technical_spans(source)
            if span.kind
            in {
                "file",
                "code",
                "path",
                "option",
                "identifier",
                "version",
                "formula",
                "scientific",
                "quantity",
                "decade",
            }
            # Preserve literal ISO values (e.g. command arguments). Named
            # dates only need localization for a standalone cue or a repair.
            or span.kind == "date"
            and not span.translation
        }
        | _powers(source)
        | _radicals(source)
        | protected
        | {k: k for k in _fraction_hints(source)}
        | {
            k: glossary[k]
            for k in sorted(glossary)
            if re.search(r"(?<![a-zA-Z0-9])" + re.escape(k) + r"(?![a-zA-Z0-9])", natural, re.I)
            and (k != "None" or glossary[k] != k or _PYTHON_NONE.search(natural))
        }
    )


def terminology_notes(en, zh, glossary):
    """A prompt can be ignored. Check literal channel terms explicitly."""
    missing = []
    en = without_code(en)
    for word, target in glossary.items():
        if (
            re.search(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", en, re.I)
            and target not in zh
        ):
            missing.append(target)
    return ["术语需核对 " + "、".join(missing[:4])] if missing else []


def units(text):
    """Approximate spoken syllables, including loan words and digit strings."""
    value = len(HAN.findall(text)) + len(re.findall(r"\d", text))
    for word in re.findall(r"[a-zA-Z]+", text):
        value += (
            len(word)
            if word.isupper() and len(word) <= 5
            else max(1, len(re.findall("[aeiouy]+", word.lower())))
        )
    return value


_SCALES = {"thousand": 3, "million": 6, "billion": 9, "trillion": 12, "万": 4, "亿": 8, "万亿": 12}


def _without_dates(text):
    # Dates and decades have their own comparison. A day of the month
    # cannot stand in for a missing count elsewhere in the same sentence.
    parts = []
    start = 0
    for span in technical_spans(text):
        if span.kind in ("date", "decade"):
            parts.append(text[start : span.start])
            start = span.end
    return " ".join(parts + [text[start:]])


def _amounts(text):
    """Compare stated quantities across English and Chinese decimal groupings."""
    for m in re.finditer(
        r"(\d+(?:\.\d+)?)(?:\s*(万亿|[万亿]|(?ai:thousand|million|billion|trillion)\b))?",
        ungroup(text),
    ):
        value = m[1]
        if m[2]:
            value = format(Decimal(value + "e" + str(_SCALES[m[2].lower()])), "f")
        yield value


def _new_repetition(source, translation):
    matches = list(re.finditer(r"(.{4,}?)\1{2,}", translation))
    if not matches:
        return False

    # Repeated program output or literal data can be intentional. Allow the
    # separator and spacing of a list to change in translation.
    def as_list(text):
        return re.sub(r"\s*[,，、]\s*", ",", text)

    en, zh = as_list(source), as_list(translation)
    for match in matches:
        # Count both the run and its unit: the last item may not be
        # followed by a separator and hence fall just outside the match.
        for part in (match[0], match[1]):
            literal = as_list(part).strip(" ,")
            if not literal or zh.count(literal) > en.count(literal):
                return True
    return False


def warnings(en, zh, *, evidence=None):
    if evidence is None:
        evidence = audit(_source_text(en), zh)
    issues = [item["message"] for item in evidence]
    numeric_text = linear_fractions(_render_math(en, zh))
    fractions = _fraction_hints(en)
    quantities = {f"{m[1]}/{m[2]}" for m in _FRACTION.finditer(without_code(numeric_text))}
    if any(
        token not in quantities and not (token == "1/2" and half_count(zh)) for token in fractions
    ):
        issues.append("分子分母需核对")
    if fractions:
        numeric_text = _FRACTION.sub(" ", numeric_text)
    for token, words in _powers(en).items():
        numeric_text = numeric_text.replace(token, words)
    has_date = any(s.kind == "date" for s in technical_spans(en))
    if has_date:
        numeric_text = _without_dates(numeric_text)
        zh_digits = _without_dates(zh)
    else:
        zh_digits = zh
    canonical = re.sub(
        r"(?<!\d)\d{1,4}(?!\d)",
        lambda m: _numeral(int(m[0])),
        re.sub(r"\s", "", numeric_text),
    ).replace("两", "二")
    for power in _powers(en).values():
        exp = power.split("的")[-1].removesuffix("次方").replace("两", "二")
        if not re.search(
            r"(?<![零一二三四五六七八九十百千])" + re.escape(exp) + r"(?:次(?:方|幂|项)?|阶)",
            canonical,
        ) and not (
            (exp == "二" and "平方" in zh)
            or (exp == "三" and "立方" in zh)
            or (exp == "一" and "一次" in zh)
        ):
            issues.append("幂次需核对")
            break
    n = len(WORDS.findall(en))
    # A standalone expression such as √π may have no Latin letters,
    # Arabic digits or Han characters but still has a full spoken form.
    size = units(zh)
    if not size and has_text(zh):
        size = units(spoken(zh))
    if not size:
        issues.append("空译")
    normalized = _source_text(en).strip().rstrip(".,")
    expected = arithmetic(normalized) or normalized
    literal = expected == zh.rstrip("。.,，").replace(" 等于 ", " = ") and any(
        t.kind in ("formula", "scientific", "path", "code", "quantity", "date")
        and t.text == expected
        for t in technical_spans(expected)
    )
    if not literal and not HAN.search(zh) and n >= 3:
        literal = comparison_only(normalized) and comparison_only(zh.strip("。. "))
        if not literal:
            issues.append("未见中文")
    if not literal and n >= 6 and size < n * 0.72:
        # The written length of a compact formula omits its spoken operators.
        if (
            not any(t.kind == "formula" for t in technical_spans(zh))
            or units(spoken(zh)) < n * 0.72
        ):
            issues.append("可能过短")
    if not literal and size > max(14, n * 3.0 + 3):
        issues.append("可能过长")
    if _new_repetition(en, zh) or re.search(
        r"[【〖](?:背景信息|翻译任务|待翻译文本)[】〗]|翻译结果|<｜hy_|</?[sx]\d+\s*/?>", zh
    ):
        issues.append("重复或多余解释")
    if re.search(r"(?:而|因为|分为|翻译为|变得|因此|以及|以及其)[。…]+$", zh):
        issues.append("句末可能不完整")
    # Compare exact values even when a different numeral is present elsewhere.
    # Fractions are already compared as pairs. Their separate digits need
    # not be repeated in words such as 一半.
    source_digits = _FRACTION.sub(" ", linear_fractions(normalized)) if fractions else en
    digits = set(_amounts(_without_dates(source_digits)))
    found = set(_amounts(numeric_text if fractions else zh_digits))
    for value in digits - found:
        expected = number(value).replace("两", "二")
        if len(value) > 12 and value.endswith("0" * 12):
            expected = number(value[:-12]).replace("两", "二") + "万亿"
        if not re.search(
            rf"(?<![{_CN}点])" + re.escape(expected) + rf"(?![{_CN}点])",
            canonical,
        ):
            issues.append("数字需核对")
            break
    return issues


@lru_cache(maxsize=512)
def _source_text(source):
    return prose(source, _normalize)


def _normalize(source):
    # Light normalization for disfluencies. The verbatim ASR stays in en.srt.
    source = re.sub(r"\b(a|an|the|it|we|I|for|to)\s+\1\b", r"\1", source, flags=re.I)
    source = re.sub(r"(?i)\b(?:do not|don['’]t) have to\b", "need not", source)
    source = re.sub(r"(?i)\bgo ahead and\s+(?=\w)", "", source)
    source = re.sub(r"(?i)\b(you|we|they) need not\b", r"\1 are not required to", source)
    source = re.sub(
        r"(?i)\bat the end of the day\b(?= (?:just|really|simply|is|are|will|we|you))",
        "ultimately",
        source,
    )
    source = re.sub(r"(?i)\bgeneral purpose\b(?= \w)", "general-purpose", source)
    source = re.sub(r"(?i)^and allow me to\b", "Let me", source)
    source = re.sub(r"(?i)\b(many|very|really|much),?\s+\1\b", r"\1", source)
    source = re.sub(r"(?i)\bquote,\s*unquote,?\s+", "the quoted text ", source)
    source = re.sub(r"(?i)\b0s(\s+(?:and|or)\s+)1s\b", r"0\g<1>1", source)
    source, doubts = verbal_math(_FRACTION_WORDS.sub(_fraction_word, source))
    if not doubts:
        source = spoken_equations(source)
    # In terminal demonstrations the speaker dictates a command followed by a path.
    source = re.sub(
        r"(?i)\b(?:type|enter|write)\s+(code|python3?|node|ruby|bash|perl|php|javac|gcc)\s+(?:and then|followed by)\s+(?:the\s+)?(?:name of (?:the )?file|file ?name)\b",
        lambda m: "type the command “" + m[1].lower() + "” followed by the file name",
        source,
    )
    # "Typed out" describes entering text, while "printed out" is output.
    source = re.sub(r"(?i)\btyped out\s+(?=\S)", "entered ", source)
    source = re.sub(r"(?i)\btyping out\s+(?=\S)", "entering ", source)
    # Render a spoken command as an unambiguous program + filename.
    source = re.sub(
        r"(?i)\b(python3?|node|ruby|bash|perl|php)(?: again)? of ([\w.-]+\.(?:py|js|ts|rb|sh|pl|php))\b",
        lambda m: "“" + m[1].lower() + " " + m[2] + "”",
        source,
    )
    source = re.sub(r"(?i)\b(ends? (?:in|with))\.(?=[a-z]{1,5}\b)", r"\1 .", source)
    return source


def _prefix(terms):
    return (
        ("参考下面的翻译：\n" + "\n".join(f"{s} 翻译成 {t}" for s, t in terms.items()) + "\n\n")
        if terms
        else ""
    )


def _prompt(source, terms, variant, budget):
    prefix = _prefix(terms)
    if variant == 0:
        style = (
            "科普视频讲解，清楚、简洁、自然，术语准确"
            if terms
            else "简明、自然、流畅，适合课堂讲解"
        )
        return (
            prefix
            + f"请将以下文本翻译为简体中文。\n注意翻译的风格要严格符合【{style}】\n\n"
            + source
        )
    if variant == 3:
        return (
            prefix
            + "将以下英文口语翻译成地道、简明易懂的简体中文口语，适合直接配音。保留原意、逻辑和数字。只输出译文：\n\n"
            + source
        )
    if variant == 1:
        return (
            prefix
            + f"将下面的英文讲解译成简洁准确的中文口语，尽量用{budget}个字，避免冗长，"
            + "保留关键信息。只输出译文。\n\n"
            + source
        )
    return (
        prefix + "将以下文本翻译为简体中文，注意只需要输出翻译后的结果，不要额外解释：\n\n" + source
    )


def _dictation(src, terms):
    """Preserve quoted code in lists of spoken punctuation in programming lessons."""
    if not terms or not re.search(
        r"\b(?:open(?:ing)?|clos(?:e|ing)) (?:parenthes[ie]s|quote|bracket|brace)\b|^quote\s*,",
        src,
        re.I,
    ):
        return None
    seq = re.split(r",\s*(?:and\s+)?", src.strip(" .,\t"))
    if len(seq) < 2:
        return None
    count = 0
    rendered = []
    for phrase in seq:
        token = phrase.strip().lower()
        if token in terms and re.fullmatch(
            r"(?:(?:open(?:ing)?|clos(?:e|ing)) )?(?:parenthes[ie]s|quote|bracket|brace|semicolon|comma)",
            token,
        ):
            rendered.append(terms[token])
            count += 1
        elif re.fullmatch(r"[A-Za-z0-9_.]+(?: [A-Za-z0-9_.]+){0,2}", phrase):
            if token.startswith("comma ") and "comma" in terms:
                rendered.extend((terms["comma"], phrase.split(" ", 1)[1]))
            else:
                rendered.append(token if token == "print" else phrase)
        else:
            return None
    if not count or (count == 1 and not src.rstrip().endswith(",")):
        return None
    return "，".join(rendered) + ("，" if src.endswith(",") else "。")


def _display(text):
    """Polish machine output only. User text is always authoritative."""
    text = text.replace("不用用", "不必用").replace("通用用途的", "通用的")
    text = text.replace("更多的行代码", "更多行代码")
    return re.sub(r"(?<=[\u3400-\u9fff])(?=[A-Za-z])|(?<=[A-Za-z])(?=[\u3400-\u9fff])", " ", text)


def _literal(src, terms):
    raw = _source_text(src).strip()
    text = raw.rstrip(".,")
    end = "，" if raw.endswith(",") else "。"
    if equation := arithmetic(text):
        return equation.replace(" = ", " 等于 ") + end
    if value := _dictation(src, terms):
        return value
    spans = technical_spans(text)
    if (
        len(spans) == 1
        and spans[0].kind in ("formula", "scientific", "code", "path", "quantity", "date")
        and spans[0].text == text
    ):
        return (spans[0].translation or text) + end
    return None


def _masked(text):
    """Allow an exact, in-order restoration of technical literals in a repair pass."""
    if re.search(r"</?x\d+", text, re.I):
        return text, []
    parts = []
    saved = []
    pos = 0
    for span in technical_spans(text):
        if span.kind not in {
            "code",
            "file",
            "path",
            "option",
            "formula",
            "identifier",
            "scientific",
            "version",
            "quantity",
            "date",
        }:
            continue
        parts.extend([text[pos : span.start], f"<x{len(saved)}/>"])
        saved.append(span.translation or span.text)
        pos = span.end
    return "".join(parts) + text[pos:], saved


def _restore(text, saved):
    tag = re.compile(r"<x([0-9]+)\s*/>")
    if tag.findall(text) != [str(i) for i in range(len(saved))]:
        return None
    return tag.sub(lambda match: saved[int(match[1])], text)


def _reference_pace(reference):
    """Shrink one English sample toward a neutral Mandarin lecture pace."""
    text = reference.get("text", "")
    seconds = (reference.get("end", 0) - reference.get("start", 0)) / 1000
    if not text or seconds < 2 or reference.get("external"):
        return 5.7
    rate = units(text) / seconds
    return round(max(5.0, min(6.5, (6.5 * rate) ** 0.5)), 2)


def estimate_seconds(text, pace):
    """Estimate once in the spoken domain, including punctuation and letter names."""
    script = spoken(text)
    han = len(HAN.findall(script))
    pauses = len(re.findall(r"[,，。？！；;：!?.]", script[:-1]))
    return han / pace + (units(script) - han) / 5 + pauses * 0.22


class _Line(NamedTuple):
    text: str
    notes: list[str]
    faults: tuple[int, int, int]
    duration: float
    window: float

    @property
    def gap(self):
        return self.window - self.duration / MIN_TEMPO

    @property
    def needs_repair(self):
        return any(self.faults)

    @property
    def fits(self):
        return not self.needs_repair and self.duration <= 1.15 * self.window and self.gap <= 1.25

    @property
    def pressure(self):
        late = math.log(max(1, self.duration / (1.05 * self.window)))
        shortfall = max(0, self.gap - 0.65) / self.window
        return late + 0.35 * shortfall


def _grade(src, text, window, pace):
    text = prose(_render_math(src, text), _display)
    evidence = audit(_source_text(src), text)
    notes = warnings(src, text, evidence=evidence)
    if "空译" in notes or "重复或多余解释" in notes:
        return None
    # Source ambiguity stays visible in review. Translating it repeatedly
    # cannot recover missing parentheses.
    uncertain = sum(e["code"] == "scope" for e in evidence)
    faults = (
        sum(e["level"] == "conflict" for e in evidence),
        len(evidence) - uncertain,
        len(notes) - uncertain,
    )
    return _Line(text, notes, faults, estimate_seconds(text, pace), window)


def _choose(model, src, plans):
    """Rank only complete hypotheses of the same utterance. Never splice fragments."""

    def faults(plan):
        return tuple(map(sum, zip(*(line.faults for line in plan), strict=True)))

    priority = min(map(faults, plans))
    eligible = [plan for plan in plans if faults(plan) == priority]
    if len(eligible) == 1:
        return eligible[0]

    def pressure(plan):
        return max(line.pressure for line in plan)

    # Repeated symbols can play different roles, or just be disfluencies.
    # Do not reward dropping one for speed. A natural ellipsis can still
    # win on meaning, without requiring the same count in each timed cue.
    source = _source_text(src)
    _, lowest = min(
        (variable_deficit(source, "".join(line.text for line in plan)), pressure(plan))
        for plan in eligible
    )

    def cost(plan):
        # Bound the difference between candidates, so that a clear loss
        # of meaning cannot win on speed. Clipping the absolute penalties
        # would make two fast translations indistinguishable on timing.
        score = model.source_loss(src, "".join(line.text for line in plan))
        return score + min(math.log(1.5), max(0, pressure(plan) - lowest))

    return min(eligible, key=cost)


def _infer(model, src, terms, grouped, target_time, *, pace=5.7, context=()):
    seconds = max(0.5, target_time)
    if literal := _literal(src, terms):
        return _Line(
            literal, warnings(src, literal), (0, 0, 0), estimate_seconds(literal, pace), seconds
        )
    source = _source_text(src)
    choices = []
    if grouped and (first := _grade(src, grouped, seconds, pace)):
        if first.fits:
            return first
        choices.append(first)
    for variant in range(len(choices), 3):
        last = choices[-1] if variant == 1 and choices else None
        style = variant
        if last and "句末可能不完整" in last.notes:
            style = 3
        elif last and last.gap > 1.25:
            style = 2
        body, saved = _masked(source) if last and last.faults[1] else (source, [])
        if last and "分子分母需核对" in last.notes:
            body = prose(body, lambda part: HALF.sub("1/2", part))
            style = 2
        if saved:
            prompt = (
                "把以下英文讲解译成自然的简体中文。原样保留所有 <x数字/> 标签及其顺序，不得增加或省略标签。"
                "只输出译文。\n\n" + body
            )
        elif context and body != source:
            prompt = _conditioned(body, terms, context)
        else:
            prompt = _prompt(body, terms, style, max(7, round(seconds * pace)))
        text = compact(
            model.generate(
                prompt,
                min(512, max(96, len(src) * 2)),
                temperature=0.12 if variant < 2 else 0.4,
                seed=43 if variant < 2 else 45,
            )
        )
        text = re.sub(r"^(?:译文|翻译|简体中文|中文翻译)\s*[:：]\s*", "", text)
        if saved:
            text = _restore(text, saved)
            if not text:
                continue
        candidate = _grade(src, text, seconds, pace)
        if candidate and candidate not in choices:
            choices.append(candidate)
            if candidate.fits:
                break
        if variant == 1 and any(not c.needs_repair for c in choices):
            break
    if not choices:
        raise DubError(
            f"候选译文均为空、异常重复或含多余说明，未跳过该句。请核对或拆分英文字幕 {src[:80]}"
        )
    return _choose(model, src, [(choice,) for choice in choices])[0]


def _ends_sentence(cues, i):
    return re.search(r"[.?!][\"’”']?$", cues[i].text) and not (
        i + 1 < len(cues)
        and re.match(r"^(?:is|are|of|was|were|and|but|or|to|so|which|that)\b", cues[i + 1].text)
    )


def _sentence_groups(cues):
    """Translate incomplete clauses together, stopping before a long gap."""
    group = []
    labels = turns(cues)
    for i, cue in enumerate(cues):
        if group and (
            i in labels
            or cue.start - cues[i - 1].end > 1350
            or len(group) >= 5
            or sum(len(cues[j].text) for j in group) + len(cue.text) > 610
        ):
            yield group
            group = []
        group.append(i)
        if _ends_sentence(cues, i):
            yield group
            group = []
    if group:
        yield group


def _parse_group(text, count):
    """Reject merged, reordered or missing spans. Never zip a partial response."""
    import html

    text = text.strip()
    items = re.findall(r"<s([0-9]+)>(.*?)</s\1>", text, re.S)
    if [k for k, _ in items] != [str(k + 1) for k in range(count)]:
        return None
    residue = re.sub(r"<s([0-9]+)>.*?</s\1>", "", text, flags=re.S).strip()
    if residue or any(re.search(r"</?s\d+>", v) or not units(v) for _, v in items):
        return None
    return [compact(prose(v, html.unescape)) for _, v in items]


def _background(context):
    if not context:
        return ""
    history = " ".join(_source_text(c.text) for c in context)
    return f"【背景信息】\n{history}\n\n"


def _conditioned(source, terms, context, task="将以下文本翻译为简体中文。"):
    request = (
        CONTEXT_PROMPT.format(task=task, source=source) if context else f"请{task}\n\n{source}"
    )
    return _prefix(terms) + _background(context) + request


def _group_candidate(model, cues, terms=None, *, context=()):
    import html

    if context and len(cues) == 1:
        # Previous clauses condition the current translation only. Generating
        # their translations again wastes decoding and can move content.
        prompt = _conditioned(_source_text(cues[0].text), terms, context)
        output = compact(model.generate(prompt, 400))
        return [output] if output else None
    body = "\n".join(
        f"<s{i + 1}>{html.escape(_source_text(c.text), quote=False)}</s{i + 1}>"
        for i, c in enumerate(cues)
    )
    prompt = (
        _prefix(terms)
        + _background(context)
        + (
            f"【待翻译文本】\n{body}\n\n【翻译任务】\n"
            "1、逐句翻译为地道、简练的中文视频字幕，适合直接朗读。\n"
            "2、保留原意、专名、否定、数字与所有标签，绝不能遗漏、重复或移动内容。\n"
            "3、将【待翻译文本】翻译为简体中文，直接输出译文。"
        )
    )
    output = model.generate(prompt, 640, temperature=0.1, penalty=1.03)
    translations = _parse_group(output, len(cues))
    if translations and any(
        translations[i] == translations[i - 1] and cues[i].text != cues[i - 1].text
        for i in range(1, len(cues))
    ):
        return None
    return translations


def _reflow(cues, anchors, paragraph, pace=5.7):
    """Fit one fluent sentence across its original timed clauses, losslessly.

    Tagged translations act as semantic anchors. Each boundary must be at a
    punctuation mark. Fall back if a line loses its numbers, negation,
    identifiers or no longer resembles its tagged anchor.
    """
    from rapidfuzz.fuzz import ratio

    def norm(s):
        return re.sub(r"[^\w]", "", s.lower())

    if not anchors or len(anchors) != len(cues) or not paragraph:
        return None
    protected = technical_spans(paragraph)
    stops = [
        m.end()
        for m in re.finditer(r"(?:—{2,}|[，。！？；：、,.?!;:…]+)[”’」]*\s*", paragraph)
        if m.end() < len(paragraph)
        and not (m[0] == "." and paragraph[m.end()].isascii() and paragraph[m.end()].isalnum())
        and not any(s.start <= m.start() < s.end for s in protected)
    ]
    if len(stops) < len(cues) - 1 or len(stops) > 42:
        return None
    # An utterance may be spoken faster or slower than the estimated
    # pace. Balance its own relative durations, without moving hard facts.
    rate = estimate_seconds(paragraph, pace) / sum(max(0.5, c.length / 1000) for c in cues)
    if not rate:
        return None
    states = {0: (0, [])}
    for n, (c, hint) in enumerate(zip(cues, anchors, strict=True)):
        window = max(0.5, c.length / 1000)
        normalized = norm(hint)
        markers = {w for w in re.findall(r"[a-z][a-z0-9_.-]+", hint.lower()) if w in c.text.lower()}
        new = {}
        for pos, (score, rows) in states.items():
            for end in [len(paragraph)] if n == len(cues) - 1 else stops:
                if end <= pos:
                    continue
                part = paragraph[pos:end].strip()
                same = ratio(normalized, norm(part)) / 100
                if same < 0.30 or any(x not in part.lower() for x in markers):
                    continue
                line = _grade(c.text, part, window, pace)
                if line is None or line.needs_repair or line.duration <= 0:
                    continue
                cost = score + 1 - same + abs(math.log(line.duration / (window * rate)))
                if end not in new or cost < new[end][0]:
                    new[end] = (cost, rows + [part])
        states = new
    if len(paragraph) not in states:
        return None
    return states[len(paragraph)][1]


def _fluent_group(model, cues, terms, anchors, pace, *, context=(), optional=()):
    source = " ".join(_source_text(c.text) for c in cues)
    source = re.sub(
        r"(?<!\b[A-Z])\.\s+(?=(?:and|but|or|is|are|were|was|which|that|to|of)\b)", " ", source
    )
    # A dense clause may fit once the sentence is repartitioned. Request
    # tighter speech only if the entire anchored reading exceeds its budget.
    window = sum(c.length for c in cues) / 1000
    if sum(estimate_seconds(hint, pace) for hint in anchors) > 1.25 * window:
        budget = max(7, round(window * pace))
        task = (
            "把下文译成简洁流畅的中文课堂口语。忠实传达原意，省去多余的口头禅和代词，"
            f"尽量控制在{budget}字以内。只输出译文。"
        )
    else:
        task = "将以下文本翻译为简体中文。\n注意翻译的风格要严格符合〖简洁、地道的视频讲解，口语自然流畅〗"

    def attempt(hints):
        return compact(model.generate(_conditioned(source, hints, context, task), 640))

    paragraph = attempt(terms)
    parts = _reflow(cues, anchors, paragraph, pace)
    # A suggested translation can turn a relation into a different one.
    # Only retry a failed partition with independent whole-sentence evidence.
    # Keep the authored glossary, technical literals and original anchors.
    if not parts and optional and any(e["code"] != "scope" for e in audit(source, paragraph)):
        retry = attempt({k: v for k, v in terms.items() if k not in optional})
        if not any(e["code"] != "scope" for e in audit(source, retry)):
            parts = _reflow(cues, anchors, retry, pace)
    return parts


def _translate_group(model, cues, terms, context, pace, *, optional=()):
    """Translate an utterance before deciding how each timed clause will sound.

    A fluent Chinese sentence may move the object of a verb to the preceding
    clause. Mixing even one independently translated fragment into it can omit
    the object entirely, despite each clause passing local structural checks.
    """
    slots = [max(0.5, c.length / 1000) for c in cues]

    def separate(suggestion=None):
        return tuple(
            _infer(model, cue.text, hints, suggestion, budget, pace=pace, context=context)
            for cue, hints, budget in zip(cues, terms, slots, strict=True)
        )

    if len(cues) == 1 or any(_literal(c.text, t) for c, t in zip(cues, terms, strict=True)):
        hint = (
            _group_candidate(model, cues, terms[0], context=context)
            if len(cues) == 1 and context and model
            else None
        )
        return tuple(line.text for line in separate(hint[0] if hint else None))

    hints = {k: v for t in terms for k, v in t.items()}
    anchors = _group_candidate(model, cues, hints, context=context)
    # Broken tags invalidate the whole answer. Independent translations
    # can still anchor one coherent sentence without using any broken text.
    fallback = None if anchors else separate()
    if fallback and all(
        cue.text.endswith((",", ";", ":")) and line.text.endswith(("，", "；", "：", ",", ";", ":"))
        for cue, line in zip(cues[:-1], fallback[:-1], strict=True)
    ):
        return tuple(line.text for line in fallback)
    natural = _fluent_group(
        model,
        cues,
        hints,
        anchors or [line.text for line in fallback],
        pace,
        context=context,
        optional=optional,
    )
    plans = []
    for parts in (natural, anchors):
        if not parts:
            continue
        plan = tuple(_grade(c.text, v, s, pace) for c, v, s in zip(cues, parts, slots, strict=True))
        if None in plan or plan in plans:
            continue
        if all(line.fits for line in plan):
            return tuple(line.text for line in plan)
        plans.append(plan)
    if fallback or all(any(line.needs_repair for line in plan) for plan in plans):
        fallback = fallback or separate()
        if fallback not in plans:
            plans.append(fallback)
    best = _choose(model, " ".join(c.text for c in cues), plans)
    return tuple(line.text for line in best)


def _context(cues, i):
    """Condition terminology and references on at most two adjacent cues."""
    first = i
    for prev in range(i - 1, max(-1, i - 3), -1):
        if cues[prev + 1].start - cues[prev].end > 1350 or cues[i].end - cues[prev].start > 18500:
            break
        if sum(len(x.text) for x in cues[prev : i + 1]) > 530:
            break
        first = prev
    return cues[first:i]


def _load(
    cues, glossary, folder, device="auto", *, suggestions=(), pace=5.7, stats=None, checks=None
):
    """Commit a whole semantic group together, or regenerate it together.

    The prompt and reflow use every member's terms and exact duration. Absolute
    positions only determine group and context membership, never the translation.
    """
    engine = None
    generated = 0
    load_seconds = 0.0
    start = time.monotonic()
    rows = []
    speech = dialogue(cues, turns(cues))
    for group in _sentence_groups(cues):
        members = [_python_cue(speech[j], glossary, suggestions) for j in group]
        # A bounded request can end mid-sentence. Carry its tail forward
        # as background without translating it again or adding target tags.
        context = _context(speech, group[0])
        if len(group) > 1 and context and _ends_sentence(cues, group[0] - 1):
            context = []
        terms = [terms_for(_source_text(c.text), glossary) for c in members]
        optional = set()
        if len(members) > 1 and suggestions:
            optional = {k for t in terms for k, v in t.items() if k in suggestions and k != v}
            if optional:
                for cue in members:
                    optional.difference_update(terms_for(_source_text(cue.text), {}))
        key = digest(
            VERSION,
            device,
            pace,
            [(c.text, c.length) for c in members],
            terms,
            sorted(optional),
            [CONTEXT_PROMPT, *(c.text for c in context)] if context else [],
        )
        tag = folder / (key + ".json")
        info = read(tag, {})
        texts = info.get("texts")
        role = info.get("role")
        if not (
            isinstance(texts, list)
            and len(texts) == len(members)
            and all(isinstance(t, str) and t.strip() for t in texts)
            and (role is None or len(members) == 1 and isinstance(role, str))
            and info.get("digest") == digest(key, texts, role)
        ):
            needs_model = any(not _literal(c.text, t) for c, t in zip(members, terms, strict=True))
            if engine is None and needs_model:
                t0 = time.monotonic()
                engine = Translator()
                load_seconds = time.monotonic() - t0
            texts = _translate_group(
                engine if needs_model else None, members, terms, context, pace, optional=optional
            )
            # A fluent multi-cue translation may intentionally move a predicate.
            role = (
                role_check(engine, _source_text(members[0].text), texts[0])
                if needs_model and len(members) == 1
                else None
            )
            write(tag, dict(texts=texts, role=role, digest=digest(key, texts, role)))
            generated += len(members)
            progress("翻译", group[-1] + 1, len(cues))
        if role and checks is not None:
            checks[digest(cues[group[0]].text, texts[0])] = role
        rows.extend(Cue(c.start, c.end, t) for c, t in zip(members, texts, strict=True))
    if stats is not None:
        stats.update(
            load_seconds=round(load_seconds, 3),
            translate_seconds=round(time.monotonic() - start - load_seconds, 3),
            generation_calls=engine.calls if engine else 0,
            evaluated_candidates=engine.scored if engine else 0,
            estimated_han_per_second=pace,
        )
    return rows, generated


def _anchors(before, after):
    """Match exact time spans or unique text. A moved text beats a reused time slot."""
    from collections import Counter

    counts = Counter(c.text for c in before)
    targets = Counter(c.text for c in after)
    by_text = {c.text: i for i, c in enumerate(after) if targets[c.text] == 1}
    by_time = {(c.start, c.end): i for i, c in enumerate(after)}
    links = {
        i: by_text[c.text]
        for i, c in enumerate(before)
        if counts[c.text] == 1 and c.text in by_text
    }
    claimed = set(links.values())
    for i, c in enumerate(before):
        j = by_time.get((c.start, c.end))
        if i not in links and j is not None and j not in claimed:
            links[i] = j
    return links


def _merge(previous, current, new, source, old_source):
    """Carry each human edit to its source. Never infer identity from row number."""
    if previous == current:
        return new, 0
    conflict = (
        "中英文同时修改，无法可靠对应手改字幕。已保留两份稿件。"
        "请核对分句和时间，或用 --chinese 指定完整中文稿。"
    )

    # Every automatic translation is written with its source interval. A corrupt
    # baseline or an ambiguous split must never turn a human edit into a machine one.
    def times(rows):
        return [(c.start, c.end) for c in rows]

    if (
        times(previous) != times(old_source)
        or len(new) != len(source)
        or any(min(c.end, s.end) <= max(c.start, s.start) for c, s in zip(new, source, strict=True))
    ):
        raise DubError(conflict, kind="conflict")
    edits = _anchors(previous, current)
    if (
        len(edits) != len(previous)
        or len(edits) != len(current)
        or any(i != j for i, j in edits.items())
    ):
        raise DubError(conflict, kind="conflict")
    matches = _anchors(old_source, source)
    rows, kept = list(new), 0
    for i, base in enumerate(previous):
        edit = current[edits[i]]
        if edit == base:
            continue
        if i not in matches:
            raise DubError(f"原第 {i + 1} 条。{conflict}", kind="conflict")
        j = matches[i]
        candidate = new[j]
        timing = edit if (edit.start, edit.end) != (base.start, base.end) else candidate
        rows[j] = Cue(
            timing.start, timing.end, edit.text if edit.text != base.text else candidate.text
        )
        kept += 1
    return rows, kept


def _origin_proof(record):
    baseline = record.get("imported") or record.get("auto")
    if "checks" in record:
        baseline = dict(cues=baseline, checks=record["checks"])
    return digest(record.get("key"), record.get("en"), baseline)


def read_origin(job, expected=None):
    """Metadata can describe edits only if it belongs to this edition."""
    path = job.translation
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        raw = path.read_bytes()
        if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
            return {}
        origin = json.loads(raw)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return {}
    if (
        not isinstance(origin, dict)
        or ("auto" in origin) == ("imported" in origin)
        or not isinstance(baseline := origin.get("auto", origin.get("imported")), list)
        or not baseline
        or not isinstance(origin.get("checks", {}), dict)
        or not all(isinstance(v, str) for v in origin.get("checks", {}).values())
        or origin.get("digest") != _origin_proof(origin)
    ):
        return {}
    return origin


def translation_notes(source, text, glossary, checks=None):
    if not source:
        return ["未对应英文"], []
    body = without_role(source)
    evidence = audit(_source_text(body), text)
    if checks and (role := checks.get(digest(source, text))):
        evidence = [
            *evidence,
            dict(
                code="roles",
                level="review",
                message=role + "可能对调",
                expected=source,
                observed=text,
            ),
        ]
    notes = warnings(body, text, evidence=evidence)
    notes.extend(terminology_notes(body, text, glossary))
    return notes, evidence


def _flags(english, chinese, glossary, checks=None):
    flags = []
    for i, (cue, ids) in enumerate(zip(chinese, overlaps(chinese, english), strict=True), 1):
        source = " ".join(english[j].text for j in ids)
        notes, evidence = translation_notes(source, cue.text, glossary, checks)
        if notes:
            flags.append(dict(line=i, notes=notes, evidence=evidence))
    return flags


def translate(job: Job):
    from .subtitles import accept_track, parse_srt

    en = read_srt(job.en, job.duration)
    target = read_srt(job.zh, job.duration) if job.zh.exists() else []
    user = job.cfg["glossary"]
    override = {k.casefold() for k in user}
    glossary = {k: v for k, v in suggest_terms(en).items() if k.casefold() not in override}
    glossary.update(user)
    tag = job.translation
    old = read_origin(job)
    if (target or tag.exists()) and not old and not job.cfg.get("chinese"):
        raise DubError(
            "译稿来源记录缺失或损坏。请还原备份，或核对后新建任务并选择中文定稿（--chinese）。",
            kind="cache",
        )
    sources = [c.json() for c in en]
    supplied = job.cfg.get("chinese") or old.get("imported")
    if supplied:
        previous = old.get("imported", old.get("auto"))
        target = accept_track(job, job.zh, supplied, previous)
        record = dict(en=sources, imported=supplied)
        write(tag, dict(record, digest=_origin_proof(record)))
        return dict(
            summary=f"使用本地中文字幕 {len(target)} 条，跳过翻译",
            total=len(target),
            generated=0,
            cached=previous == supplied,
            flags=_flags(en, target, user),
        )
    device = job.cfg.get("mt_device", "auto")
    reference = read(job.run / "reference.json", {}).get("reference") or {}
    pace = _reference_pace(reference)
    key = digest(VERSION, device, sources, glossary, user, pace, CONTEXT_PROMPT)
    if labels := turns(en):
        key = digest(key, labels)
    if target and old.get("key") == key:
        return dict(
            summary=f"复用可编辑中文字幕 {len(target)} 条",
            total=len(target),
            generated=0,
            cached=True,
            flags=_flags(en, target, user, old.get("checks")),
        )
    stats, checks = {}, {}
    automatic, n = _load(
        en,
        glossary,
        job.cache_dir("translations"),
        device,
        suggestions=glossary.keys() - user.keys(),
        pace=pace,
        stats=stats,
        checks=checks,
    )
    final, kept = automatic, 0
    if target:
        try:
            previous = [Cue(**x) for x in old["auto"]]
            old_source = [Cue(**x) for x in old["en"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise DubError(
                "翻译记录损坏。已保留手改字幕，请用 --chinese 明确指定中文稿。", kind="cache"
            ) from exc
        final, kept = _merge(previous, target, automatic, en, old_source)
    data = srt(final)
    parse_srt(data, job.duration)
    if (
        read_srt(job.en, job.duration) != en
        or (read_srt(job.zh, job.duration) if job.zh.exists() else []) != target
    ):
        raise DubError(
            "翻译期间字幕已变更，保留手改稿。重新运行将复用已完成的翻译组。", kind="conflict"
        )
    record = dict(key=key, en=sources, auto=[x.json() for x in automatic])
    if checks:
        record["checks"] = checks
    write(tag, dict(record, digest=_origin_proof(record)))
    job.save_user_file(job.zh, data)
    flags = _flags(en, final, user, checks)
    return dict(
        summary=f"新翻译 {n}/{len(en)} 条，保留手改 {kept} 条，提示核对 {len(flags)} 条",
        total=len(final),
        generated=n,
        manual=kept,
        **stats,
        flags=flags,
        cached=not n,
    )
