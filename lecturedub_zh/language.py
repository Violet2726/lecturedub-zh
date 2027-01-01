"""Deterministic written-to-spoken conversion. No code or formula is evaluated."""

from __future__ import annotations

import re

from .common import DubError
from .notation import _DIGITS, formulas, number, technical_spans, prose

_HAN = r"\u3400-\u9fff"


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


def _prepare(text):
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
    return text


def spoken(text, readings=None):
    """Create the exact TTS script without changing the visible cue."""
    # The closing particle in 当…三时 sounds like the 十 in 三十.
    # Expand it only for synthesis, never when interpreting an ASR result.
    phrase = prose(
        text,
        lambda s: re.sub(
            r"(当[^当时，。；！？,;!?]*?(?:[=<>≤≥≠为到成]|[等大小]于)\s*[2-9二三四五六七八九])\s*时(?=\s*[,，])",
            r"\1的时候",
            _pronounce_terms(s, readings),
        ),
    )
    return pronunciation(phrase)


def pronunciation(text):
    """Read written tokens without adding words to the utterance."""
    text = formulas(prose(text, _prepare))
    text = re.sub(r"(?i)(?<![a-zA-Z0-9_])(python|pip)([23])\b", r"\1 \2", text)
    text = re.sub(r"([A-Za-z0-9])\.(?=[A-Za-z])", r"\1 点 ", text)
    text = re.sub(
        r"(?<![A-Za-z])([A-Z]{2,4})(?=\s+[A-Z][a-z]|\d)", lambda m: " ".join(m[1]) + " ", text
    )
    text = re.sub(
        r"(?<![A-Za-z0-9_.])[-−]?\d+(?:\.\d+)?(?![A-Za-z0-9_]|\.\d)", lambda m: number(m[0]), text
    )
    text = re.sub(r"(?<=[" + _HAN + r"])(?=[A-Za-z])|(?<=[A-Za-z])(?=[" + _HAN + r"])", " ", text)
    text = re.sub(r"[（(][）)]", "，左右括号，", text)
    text = re.sub(r"[（(）)【】]", "，", text)
    text = re.sub(r"，\s*(?=[,，。！？.!?；;：:])", "", text)
    text = re.sub(r"(?<=[" + _HAN + r"])\s+(?=[" + _HAN + r"])", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ，,、；;：:…—")
    if text and text[-1] not in ".。？！!?":
        text += "。"
    return text


def read_overrides(job):
    """A custom delivery belongs to this exact caption, never to an ordinal."""
    from .common import read
    from .subtitles import Cue, has_text

    path = job.path / "spoken.json"
    if not path.exists():
        return {}
    data = read(path)
    edits = {}
    if not isinstance(data, list):
        raise DubError("spoken.json 无法读取，请先核对指定读稿。", kind="conflict")
    for row in data:
        try:
            cue = Cue(row["start"], row["end"], row["text"])
            script = row["spoken"]
            if not (
                type(cue.start) is int
                and type(cue.end) is int
                and 0 <= cue.start < cue.end <= job.duration
                and isinstance(cue.text, str)
                and isinstance(script, str)
                and script.isprintable()
                and has_text(script)
                and cue not in edits
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise DubError(
                "spoken.json 中的指定读稿无效或重复，请核对原文件。", kind="conflict"
            ) from exc
        edits[cue] = script
    return edits


def reading_notes(text, script, transcript=""):
    """Leave ambiguous homophones for the editor. A new seed cannot disambiguate them."""
    notes = []
    if re.search(
        r"[\\^_{}∫∑Σ∏≡∀∃∂∇√∝∧∨⊕±≥≤≠∞×÷=→≈°²³¹\u2070-\u209F]|(?:\w\s*[<>+*/]\s*[\w，。])", script
    ) or re.search(r"[∫∑∏]|(?:lim|sqrt)\s*\(", text):
        notes.append("复杂符号读法需核对")
    if any(s.kind == "ambiguous" for s in technical_spans(text)):
        notes.append("数字后的 s 可能是单位或变量，请核对")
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
