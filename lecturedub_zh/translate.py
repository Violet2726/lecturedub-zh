"""Translate local semantic groups atomically, preserving user corrections."""

from __future__ import annotations

from pathlib import Path
import os
import re

from .common import THREADS, MODELS, DubError, Job, digest, progress, read, write
from .language import spoken
from .notation import number, numeral as _numeral, technical_spans
from .semantics import CARDINAL as _CARDINAL, audit
from .subtitles import Cue, compact, overlaps, read_srt, srt

VERSION = "hy-mt3-03e24699-q8-science-v6"
HAN = re.compile(r"[\u3400-\u9fff]")
WORDS = re.compile(r"[A-Za-z0-9]+(?:[-'’][a-zA-Z]+)*")


# Preserve unambiguous spoken powers such as "two to the power four hundred".
# This is text normalization only. Never evaluate an expression.
_ORDINAL = "zeroth first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split()
_NUMBER = {v: i for names in (_CARDINAL, _ORDINAL) for i, v in enumerate(names)}
_EXP = re.compile(
    r"\b(?P<base>(?:negative )?(?:\d{1,4}|" + "|".join(_CARDINAL[:11]) + r")|x|zeta)"
    r"\s+(?:raised\s+)?to\s+the\s+(?:power\s+(?:of\s+)?)?"
    r"(?P<exp>\d{1,4}(?:st|nd|rd|th)?|" + "|".join(_NUMBER) + r")"
    r"(?:\s+(?P<scale>hundred|thousand))?(?:\s+power)?\b"
    r"(?![.,]\d|\s+(?:hundred|thousand|million|billion|point)\b)",
    re.I,
)
_FORM = re.compile(r"(?<![\w.])(\(-\d{1,4}\)|\d{1,4}|[xX]|zeta)\^(\d{1,4})(?!\d|\.\d)")


_DENOMINATORS = {
    **{word: i for i, word in enumerate(_ORDINAL) if i >= 3},
    "quarter": 4,
    "half": 2,
    "halve": 2,
}
_FRACTION_WORDS = re.compile(
    r"\b(a|\d{1,4}|" + "|".join(_CARDINAL[1:]) + r")[ -](" + "|".join(_DENOMINATORS) + r")(s?)\b",
    re.I,
)
_FRACTION = re.compile(r"(?<![A-Za-z0-9./])(\d{1,4})\s*/\s*(\d{1,4})(?![/\d]|\.\d)")


def _fraction_word(m):
    top = 1 if m[1].lower() == "a" else _integer(m[1])
    # In "a fifth root", "third-party" and "a fourth example" the
    # ordinal modifies a noun. Converting these to fractions changes the math.
    tail = m.string[m.end() :]
    if (
        top == 1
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
    return f"{top}/{_DENOMINATORS[m[2].lower()]}"


def _fraction_hints(source):
    return {
        f"{m[1]}/{m[2]}": _numeral(int(m[2])) + "分之" + _numeral(int(m[1]))
        for m in _FRACTION.finditer(_FRACTION_WORDS.sub(_fraction_word, source))
    }


def _fraction_expression(source):
    """Translate only a fully recognized arithmetic statement, never solve it."""
    fixed = _FRACTION_WORDS.sub(_fraction_word, source).strip().rstrip(".")
    if not _FRACTION.search(fixed):
        return None
    parts = re.split(
        r"\s+((?:is )?equal(?:s| to)|plus|minus|times|divided by)\s+", fixed, flags=re.I
    )
    ops = {
        "plus": "+",
        "minus": "−",
        "times": "×",
        "divided by": "÷",
        "equal to": "等于",
        "is equal to": "等于",
        "equals": "等于",
    }
    if len(parts) < 3 or not all(_FRACTION.fullmatch(value) for value in parts[::2]):
        return None
    return " ".join(ops.get(p.lower(), p) for p in parts) + "。"


def _science_notes(en, zh, evidence):
    notes = []
    tight = re.sub(r"\s+", "", zh)
    for token, words in _fraction_hints(en).items():
        if token not in tight and words not in tight and not (token == "1/2" and "一半" in tight):
            notes.append("分子分母需核对")
            break
    notes.extend(item["message"] for item in evidence)
    return notes


def _integer(word):
    word = word.lower()
    return _NUMBER[word] if word in _NUMBER else int(re.sub(r"(?:st|nd|rd|th)$", "", word))


def _notation(match):
    base = match["base"].lower()
    if base not in {"x", "zeta"}:
        n = _integer(base.removeprefix("negative "))
        base = f"(-{n})" if base.startswith("negative ") else str(n)
    exp = (
        _integer(match["exp"])
        * {None: 1, "hundred": 100, "thousand": 1000}[(match["scale"] or "").lower() or None]
    )
    if exp > 9999:
        return match[0]
    return f"{base}^{exp}"


_PI_POWER = re.compile(
    r"\b([exzn])\s+(?:raised\s+)?to the power (?:of )?(\d{1,4}|"
    + "|".join(_CARDINAL[1:11])
    + r")?\s*(?:pi|π)\s*([ijnx])?"
    r"\s+divided by (\d{1,4}|" + "|".join(_CARDINAL[1:11]) + r")\b",
    re.I,
)


def _pi_exponent(m):
    factor = str(_integer(m[2])) if m[2] else ""
    return f"{m[1]}^({factor}π{m[3] or ''}/{_integer(m[4])})"


# Bind a spoken sign outside a squared variable, but inside the exponent.
# Leave compound sums/quotients in prose when their scope is not explicit.
_SYMBOL_POWER = re.compile(
    r"(?<![a-zA-Z0-9_])(?P<base>[b-hj-z]|\d+)\s+(?:raised\s+)?to the\s+"
    r"(?P<power>power (?:of )?)?(?P<sign>negative )?(?P<var>[a-z])"
    r"(?:\s+(?P<suffix>squared|cubed))?\b(?!\s+(?:squared|cubed|divided by|over)\b)",
    re.I,
)


def _symbol_power(m):
    if not any(m[key] for key in ("power", "sign", "suffix")):
        return m[0]
    power = {"squared": "^2", "cubed": "^3", None: ""}[(m["suffix"] or "").lower() or None]
    return f"{m['base']}^({'-' if m['sign'] else ''}{m['var']}{power})"


_FUNCTION_CALL = re.compile(
    r"(?<![\w-])([fgh]) of ([a-z])\b(?!\s+(?:squared|cubed|plus|minus)\b)", re.I
)
_SIGNED_BASE = re.compile(
    r"\b(?:the )?(square|cube) of negative ("
    + "|".join(_CARDINAL)
    + r"|\d+)\b(?![.-]\d|\s+(?:hundred|thousand|point)\b)",
    re.I,
)


def _power_text(base, exp):
    value = {"x": "x", "zeta": "泽塔"}.get(base.lower())
    exponent = _numeral(int(exp)).replace("二千", "两千")
    return (value or _numeral(int(base.strip("()")))) + "的" + exponent + "次方"


def _powers(source):
    return {m[0]: _power_text(m[1], m[2]) for m in _FORM.finditer(_EXP.sub(_notation, source))}


def _render_math(source, text):
    for token, words in _fraction_hints(source).items():
        text = text.replace(words, token)
    for token, words in _powers(source).items():
        base, exp = token.split("^")
        text = re.sub(
            r"(?<![\d.])"
            + re.escape(base)
            + r"\s*(?:\^|的)\s*"
            + exp
            + r"(?!\d)(?:\s*(?:次方|次幂))?",
            token if token in source else words,
            text,
            flags=re.I,
        )
    return text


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
        r"\b(?:arguments|parameters)\b",
        r"\b(?:pytorch|tensorflow|kubernetes|docker)\b",
        r"\b(?:data structures?|machine code|binary search|garbage collection)\b",
        r"\b(?:neural networks?|gradient descent|backpropagation)\b",
        r"\b(?:malloc|memory allocation|compilers?|source files?|runtime errors?)\b",
        r"\bvariables\b",
        r"\bfunctions\b",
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
    if sum(bool(re.search(pattern, body, re.I)) for pattern in signals) >= 3:
        hints.update(read(Path(__file__).with_name("programming.json")))
    math_terms = (
        r"\b(?:matrices|matrix|vectors?)\b",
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
    return hints


def terms_for(source, glossary):
    protected = {
        term: term
        for term in re.findall(
            r"(?<![a-zA-Z0-9_])(?:O\s*\([^()]{1,32}\)|CLI|API|CPU|GPU|HTTP(?:S|/3)?|TCP|UDP|JSON|QUIC|SQL|PyTorch|TensorFlow|Docker|Kubernetes|GitHub|Redis|C\+\+|C#|[a-zA-Z]+_[a-zA-Z0-9]+)(?![a-zA-Z0-9_])",
            source,
        )
    }
    return (
        {
            span.text: span.text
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
            }
        }
        | _powers(source)
        | protected
        | {k: k for k in _fraction_hints(source)}
        | {
            k: glossary[k]
            for k in sorted(glossary)
            if re.search(r"(?<![a-zA-Z0-9])" + re.escape(k) + r"(?![a-zA-Z0-9])", source, re.I)
        }
    )


def terminology_notes(en, zh, glossary):
    """A prompt can be ignored. Check literal channel terms explicitly."""
    missing = []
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


def warnings(en, zh, *, evidence=None):
    issues = _science_notes(en, zh, audit(_source_text(en), zh) if evidence is None else evidence)
    numeric_text = _render_math(en, zh)
    for token, words in _powers(en).items():
        numeric_text = numeric_text.replace(token, words)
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
    size = units(zh)
    if not zh or not size:
        issues.append("空译")
    literal = _source_text(en).rstrip(".") == zh.rstrip("。.") and any(
        t.kind in ("formula", "scientific", "path", "code") for t in technical_spans(zh)
    )
    if not literal and not HAN.search(zh) and n >= 3:
        issues.append("未见中文")
    if not literal and n >= 6 and size < n * 0.72:
        issues.append("可能过短")
    if not literal and size > max(14, n * 3.0 + 3):
        issues.append("可能过长")
    if re.search(r"(.{4,})\1{2,}", zh) or re.search(
        r"[【〖](?:背景信息|翻译任务|待翻译文本)[】〗]|翻译结果|<｜hy_|</?[sx]\d+\s*/?>", zh
    ):
        issues.append("重复或多余解释")
    if re.search(r"(?:而|因为|分为|翻译为|变得|因此|以及|以及其)[。…]+$", zh):
        issues.append("句末可能不完整")
    # Compare exact values even when a different numeral is present elsewhere.
    number_token = r"\d+(?:\.\d+)?"
    digits = set(re.findall(number_token, en.replace(",", "")))
    found = set(re.findall(number_token, zh.replace(",", "")))
    for value in digits - found:
        expected = number(value).replace("两", "二")
        if not re.search(
            r"(?<![零一二三四五六七八九十百千万点])"
            + re.escape(expected)
            + r"(?![零一二三四五六七八九十百千万点])",
            canonical,
        ):
            issues.append("数字需核对")
            break
    return issues


def _source_text(source):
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
    source = re.sub(
        r"(?i)\b(?:you|us),\s+the\s+(human|user|programmer|developer|viewer|reader),\s+to\b",
        lambda m: ("human users" if m[1].lower() == "human" else m[1] + "s") + " to",
        source,
    )
    source = re.sub(r"(?i)\bits purpose in life\b", "its purpose", source)
    source = re.sub(r"(?i)\bthe entire internet\b", "everyone online", source)
    source = re.sub(r"(?i)\bgeneral purpose\b(?= \w)", "general-purpose", source)
    source = re.sub(r"(?i)^and allow me to\b", "Let me", source)
    source = re.sub(r"(?i)\b(many|very|really|much),?\s+\1\b", r"\1", source)
    source = re.sub(r"(?i)\bquote,\s*unquote,?\s+", "the quoted text ", source)
    source = re.sub(r"(?i)\b0s(\s+(?:and|or)\s+)1s\b", r"0\g<1>1", source)
    source = _PI_POWER.sub(_pi_exponent, source)
    source = _SYMBOL_POWER.sub(_symbol_power, source)
    source = _SIGNED_BASE.sub(
        lambda m: f"(-{_integer(m[2])})^{2 if m[1].lower() == 'square' else 3}", source
    )
    source = _FUNCTION_CALL.sub(r"\1(\2)", source)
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
    return _FRACTION_WORDS.sub(_fraction_word, _EXP.sub(_notation, source))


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
            + f"〖待翻译文本〗\n{source}\n\n〖翻译任务〗\n1、用简洁自然的口语，适合直接配音，尽量在{budget}个汉字内。\n2、去掉无意义的口头禅和重复，保留重要信息、逻辑、否定、数字和专名。只输出译文。\n3、将〖待翻译文本〗翻译为简体中文。"
        )
    return (
        prefix + "将以下文本翻译为简体中文，注意只需要输出翻译后的结果，不要额外解释：\n\n" + source
    )


def _engine():
    from llama_cpp import Llama

    cuda = os.environ.get("LECTUREDUB_ZH_MT_DEVICE") == "cuda"
    if cuda:
        from .mt_backend import register_cuda

        register_cuda()

    return Llama(
        model_path=str(MODELS / "mt" / "Hy-MT3-1.8B-Q8_0.gguf"),
        n_ctx=2048,
        n_batch=192,
        n_threads=2 if cuda else THREADS,
        n_threads_batch=THREADS,
        n_gpu_layers=-1 if cuda else 0,
        seed=42,
        use_mmap=True,
        verbose=False,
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
    value = _fraction_expression(src) or _dictation(src, terms)
    if value:
        return value
    text = _source_text(src).rstrip(".")
    spans = technical_spans(text)
    if (
        len(spans) == 1
        and spans[0].kind in ("formula", "scientific", "code", "path")
        and spans[0].text == text
    ):
        return text + "。"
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
        }:
            continue
        parts.extend([text[pos : span.start], f"<x{len(saved)}/>"])
        saved.append(span.text)
        pos = span.end
    return "".join(parts) + text[pos:], saved


def _restore(text, saved):
    tag = re.compile(r"<x([0-9]+)\s*/>")
    if tag.findall(text) != [str(i) for i in range(len(saved))]:
        return None
    return tag.sub(lambda match: saved[int(match[1])], text)


def _infer(model, src, terms, grouped, target_time):
    literal = _literal(src, terms)
    if literal:
        return dict(text=literal, notes=warnings(src, literal), attempts=0)
    source = _source_text(src)
    choices = []
    if grouped:
        grouped = _display(_render_math(src, grouped))
        notes = warnings(src, grouped)
        rate = units(spoken(grouped)) / max(0.5, target_time)
        if not notes and rate < 6.2:
            return dict(text=grouped, notes=[], attempts=1)
        if "重复或多余解释" not in notes:
            choices.append((15 * len(notes) + max(0, rate - 6.55), grouped, notes))
    for variant in range(3):
        style = 3 if variant == 1 and choices and "句末可能不完整" in choices[-1][2] else variant
        body, saved = (
            _masked(source)
            if variant == 1 and choices and audit(source, choices[-1][1])
            else (source, [])
        )
        if saved:
            prompt = (
                "把以下英文讲解译成自然的简体中文。原样保留所有 <x数字/> 标签及其顺序，不得增加或省略标签。"
                "只输出译文。\n\n" + body
            )
        else:
            prompt = _prompt(body, terms, style, max(7, round(target_time * 5.2)))
        response = model.create_chat_completion(
            messages=[dict(role="user", content=prompt)],
            temperature=0.12 if variant < 2 else 0.4,
            top_k=20,
            top_p=0.6,
            repeat_penalty=1.04,
            seed=43 if variant < 2 else 45,
            max_tokens=min(512, max(96, len(src) * 2)),
            stop=["<｜hy_place▁holder▁no▁2｜>"],
        )
        out = response["choices"][0]
        text = compact(out["message"]["content"] or "")
        text = re.sub(r"^(?:译文|翻译|简体中文|中文翻译)\s*[:：]\s*", "", text)
        if saved:
            text = _restore(text, saved)
            if not text:
                continue
        text = _display(_render_math(src, text))
        notes = warnings(src, text)
        if (
            out["finish_reason"] == "length"
            or not text
            or units(text) == 0
            or "重复或多余解释" in notes
        ):
            continue
        rate = units(spoken(text)) / max(0.5, target_time)
        penalty = 15 * len(notes) + max(0, rate - 5.5) * 1.5 + variant * 0.25
        choices.append((penalty, text, notes))
        if not notes and (rate < 5.9 or variant == 1):
            break
    if not choices:
        raise DubError(f"译文为空或超过长度限制，未跳过该句。请拆分英文字幕 {src[:80]}")
    # A higher speech rate can be repaired later. A changed inequality cannot.
    _, text, notes = min(choices, key=lambda c: (len(audit(source, c[1])), c[0]))
    return dict(text=text, notes=notes, attempts=len(choices))


def _sentence_groups(cues):
    """Translate incomplete clauses together, stopping before a long gap."""
    group = []
    for i, cue in enumerate(cues):
        if group and (
            cue.start - cues[i - 1].end > 1350
            or len(group) >= 5
            or sum(len(cues[j].text) for j in group) + len(cue.text) > 610
        ):
            yield group
            group = []
        group.append(i)
        if re.search(r"[.?!][\"’”']?$", cue.text):
            if i + 1 < len(cues) and re.match(
                r"^(?:is|are|of|was|were|and|but|or|to|so|which|that)\b", cues[i + 1].text
            ):
                continue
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
    return [compact(html.unescape(v)) for _, v in items]


def _group_candidate(model, cues, terms=None):
    import html

    body = "\n".join(
        f"<s{i + 1}>{html.escape(_source_text(c.text), quote=False)}</s{i + 1}>"
        for i, c in enumerate(cues)
    )
    prompt = _prefix(terms) + (
        f"【待翻译文本】\n{body}\n\n【翻译任务】\n"
        "1、逐句翻译为地道、简练的中文视频字幕，适合直接朗读。\n"
        "2、保留原意、专名、否定、数字与所有标签，绝不能遗漏、重复或移动内容。\n"
        "3、将【待翻译文本】翻译为简体中文，直接输出译文。"
    )
    response = model.create_chat_completion(
        messages=[dict(role="user", content=prompt)],
        temperature=0.1,
        top_k=20,
        top_p=0.6,
        repeat_penalty=1.03,
        seed=43,
        max_tokens=640,
        stop=["<｜hy_place▁holder▁no▁2｜>"],
    )
    out = response["choices"][0]
    if out["finish_reason"] == "length":
        return None
    translations = _parse_group(out["message"]["content"] or "", len(cues))
    if translations and any(
        translations[i] == translations[i - 1] and cues[i].text != cues[i - 1].text
        for i in range(1, len(cues))
    ):
        return None
    return translations


def _reflow(cues, anchors, paragraph):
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
    stops = [
        m.end()
        for m in re.finditer(r"[，。！？；：、,.?!;:][”’」]*\s*", paragraph)
        if not re.search(
            r"(?:\.[a-z]|\d\.\d)", paragraph[max(0, m.start() - 1) : m.end() + 1], re.I
        )
    ]
    stops = [p for p in stops if p < len(paragraph)]
    if len(stops) < len(cues) - 1 or len(stops) > 42:
        return None
    states = {0: (0, [])}
    for n, (c, hint) in enumerate(zip(cues, anchors)):
        new = {}
        for pos, (score, rows) in states.items():
            for end in [len(paragraph)] if n == len(cues) - 1 else stops:
                if end <= pos:
                    continue
                part = paragraph[pos:end].strip()
                length = units(part)
                if length < max(1, units(hint) * 0.50) or length > units(hint) * 1.65 + 2:
                    continue
                if warnings(c.text, part):
                    continue
                # Preserve technical identifiers shared by the source & anchor.
                markers = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_.-]+", hint.lower()))
                if any(x in c.text.lower() and x not in part.lower() for x in markers):
                    continue
                same = ratio(norm(hint), norm(part)) / 100
                if same < 0.30:
                    continue
                rate = length * 1000 / max(500, c.length)
                cost = (
                    score
                    + 5 * (1 - same)
                    + 0.7 * max(0, rate - 6.2) ** 2
                    + abs(1 - length / max(1, units(hint)))
                )
                if end not in new or cost < new[end][0]:
                    new[end] = (cost, rows + [part])
        states = new
    if len(paragraph) not in states:
        return None
    selected = states[len(paragraph)][1]

    def burden(rows):
        return sum(
            max(0, units(v) * 1000 / max(500, c.length) - 6.2) ** 2 for v, c in zip(rows, cues)
        )

    return selected if burden(selected) <= burden(anchors) + 2 else None


def _fluent_group(model, cues, terms, anchors):
    if not anchors:
        return None
    source = " ".join(_source_text(c.text) for c in cues)
    source = re.sub(
        r"(?<!\b[A-Z])\.\s+(?=(?:and|but|or|is|are|were|was|which|that|to|of)\b)", " ", source
    )
    prompt = (
        _prefix(terms)
        + "请将以下文本翻译为简体中文。\n注意翻译的风格要严格符合〖简洁、地道的视频讲解，口语自然流畅〗\n\n"
        + source
    )
    choice = model.create_chat_completion(
        messages=[dict(role="user", content=prompt)],
        temperature=0.12,
        top_p=0.6,
        top_k=20,
        repeat_penalty=1.04,
        seed=43,
        max_tokens=640,
        stop=["<｜hy_place▁holder▁no▁2｜>"],
    )["choices"][0]
    if choice["finish_reason"] == "length":
        return anchors
    paragraph = compact(choice["message"]["content"] or "")
    return _reflow(cues, anchors, paragraph) or anchors


def _context(cues, i):
    """Resolve a reference with at most two preceding captions. Never cross a long pause."""
    if not re.search(
        r"(?i)\b(it|its|that|this|these|those|other|others|them|their|they|another|former|latter|same|too|instead)\b",
        cues[i].text,
    ):
        return []
    first = i
    for prev in range(i - 1, max(-1, i - 3), -1):
        if cues[prev + 1].start - cues[prev].end > 1350 or cues[i].end - cues[prev].start > 18500:
            break
        if sum(len(x.text) for x in cues[prev : i + 1]) > 530:
            break
        first = prev
    return cues[first:i]


def _load(cues, glossary, folder, device="auto"):
    """Commit a whole semantic group together, or regenerate it together.

    The prompt and reflow use every member's terms and exact duration. Absolute
    positions only determine group and context membership, never the translation.
    """
    engine = None
    generated = 0
    rows = []
    for group in _sentence_groups(cues):
        members = [cues[j] for j in group]
        context = _context(cues, group[0]) if len(group) == 1 else []
        terms = [terms_for(_source_text(c.text), glossary) for c in members]
        key = digest(
            VERSION,
            device,
            [(c.text, c.length) for c in members],
            terms,
            [c.text for c in context],
        )
        tag = folder / (key + ".json")
        info = read(tag, {})
        texts = info.get("texts") if isinstance(info, dict) else None
        if not (
            isinstance(texts, list)
            and len(texts) == len(members)
            and all(isinstance(t, str) and t.strip() for t in texts)
            and info.get("digest") == digest(key, texts)
        ):
            needs_model = len(members) > 1 or not _literal(members[0].text, terms[0])
            if engine is None and needs_model:
                engine = _engine()
            suggestions = None
            if len(members) > 1:
                hints = {k: v for t in terms for k, v in t.items()}
                anchors = _group_candidate(engine, members, hints)
                suggestions = _fluent_group(engine, members, hints, anchors)
            elif context and needs_model:
                anchors = _group_candidate(engine, [*context, *members], terms[0])
                if anchors:
                    suggestions = anchors[-1:]
            texts = []
            for n, cue in enumerate(members):
                candidate = suggestions[n] if suggestions else None
                info = _infer(engine, cue.text, terms[n], candidate, cue.length / 1000)
                texts.append(info["text"])
            write(tag, dict(texts=texts, digest=digest(key, texts)))
            generated += len(members)
            progress("翻译", group[-1] + 1, len(cues))
        rows.extend(Cue(c.start, c.end, t) for c, t in zip(members, texts, strict=True))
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


def translation_notes(source, text, glossary):
    if not source:
        return ["未对应英文"], []
    evidence = audit(_source_text(source), text)
    notes = warnings(source, text, evidence=evidence)
    notes.extend(terminology_notes(source, text, glossary))
    return notes, evidence


def _flags(english, chinese, glossary):
    flags = []
    for i, (cue, ids) in enumerate(zip(chinese, overlaps(chinese, english), strict=True), 1):
        source = " ".join(english[j].text for j in ids)
        notes, evidence = translation_notes(source, cue.text, glossary)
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
    tag = job.cache / "translation.json"
    old = read(tag, {})
    if not isinstance(old, dict):
        old = {}
    if target and tag.exists() and not job.cfg.get("chinese"):
        payload = old.get("imported") or old.get("auto")
        if not payload or old.get("digest") != digest(old.get("key"), old.get("en"), payload):
            raise DubError(
                "译稿来源记录损坏，已保留 zh.srt。请核对原稿后用 --chinese 明确指定中文稿。",
                kind="cache",
            )
    sources = [c.json() for c in en]
    supplied = job.cfg.get("chinese") or old.get("imported")
    # With no trustworthy automatic baseline, existing Chinese belongs to the editor.
    if not supplied and target and not old.get("auto"):
        supplied = [c.json() for c in target]
        print("未找到自动译稿记录，保留 zh.srt 为人工稿。", flush=True)
    if supplied:
        previous = old.get("imported", old.get("auto"))
        target = accept_track(job, job.zh, supplied, previous)
        write(tag, dict(en=sources, imported=supplied, digest=digest(None, sources, supplied)))
        return dict(
            summary=f"使用本地中文字幕 {len(target)} 条，跳过翻译",
            total=len(target),
            generated=0,
            cached=previous == supplied,
            flags=_flags(en, target, user),
        )
    device = job.cfg.get("mt_device", "auto")
    key = digest(VERSION, device, sources, glossary)
    if target and old.get("key") == key:
        return dict(
            summary=f"复用可编辑中文字幕 {len(target)} 条",
            total=len(target),
            generated=0,
            cached=True,
            flags=_flags(en, target, user),
        )
    automatic, n = _load(en, glossary, job.cache_dir("translations"), device)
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
    job.save_user_file(job.zh, data)
    snapshot = [x.json() for x in automatic]
    write(tag, dict(key=key, en=sources, auto=snapshot, digest=digest(key, sources, snapshot)))
    flags = _flags(en, final, user)
    return dict(
        summary=f"新翻译 {n}/{len(en)} 条，保留手改 {kept} 条，提示核对 {len(flags)} 条",
        total=len(final),
        generated=n,
        manual=kept,
        flags=flags,
        cached=not n,
    )
