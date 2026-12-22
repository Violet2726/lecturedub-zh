"""UTF-8 SRT parsing, indexing and natural sentence grouping."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .common import DubError


@dataclass(frozen=True)
class Cue:
    start: int
    end: int
    text: str

    @property
    def length(self):
        return self.end - self.start

    def json(self):
        return asdict(self)


def stamp(ms: int):
    seconds, fraction = divmod(ms, 1000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02}:{minute:02}:{sec:02},{fraction:03}"


def parse_time(value: str):
    match = re.fullmatch(r"(\d+):([0-5]\d):([0-5]\d)[,.](\d{1,3})", value)
    if not match:
        raise DubError(f"SRT 时间无效 {value!r}")
    h, m, s, ms = match.groups()
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms.ljust(3, "0"))


def compact(text: str):
    text = re.sub(r"</?(?:[ibu]|font(?:\s+[^>]*)?)>", "", text, flags=re.I)
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff，。；：？！、])\s+(?=[\u3400-\u9fff])", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_srt(data: str, duration: int) -> list[Cue]:
    cues = []
    for n, block in enumerate(
        re.split(
            r"\n[ \t]*\n+", data.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
        ),
        1,
    ):
        lines = block.strip().splitlines()
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        if len(lines) < 2 or "-->" not in lines[0] or any("-->" in line for line in lines[1:]):
            raise DubError(f"字幕第 {n} 条缺少时间、文字或条目间空行。")
        a, b = lines[0].split("-->", 1)
        start, end = parse_time(a.strip()), parse_time(b.strip())
        text = compact(" ".join(lines[1:]))
        if not text or not any(ch.isalnum() for ch in text):
            raise DubError(f"字幕第 {n} 条没有可读文字。")
        if start >= end or end > duration:
            raise DubError(f"字幕第 {n} 条超出视频范围或起止时间不正确。")
        if cues and start < cues[-1].end:
            raise DubError(f"字幕第 {n} 条与上一条重叠，请先调整时间。")
        cues.append(Cue(start, end, text))
    if not cues:
        raise DubError("没有可用的字幕。")
    return cues


def read_srt(path: Path, duration: int):
    try:
        return parse_srt(path.read_text(encoding="utf-8-sig"), duration)
    except UnicodeError as exc:
        raise DubError(f"字幕请保存为 UTF-8 编码 {path}") from exc
    except DubError as exc:
        raise DubError(f"{path.name} {exc}") from exc


def srt(cues: list[Cue]):
    return "\n".join(
        f"{n}\n{stamp(c.start)} --> {stamp(c.end)}\n{c.text}\n" for n, c in enumerate(cues, 1)
    )


def clean_english(text: str) -> str:
    text = re.sub(r"\s+([,.?!:;%])", r"\1", text.strip())
    text = re.sub(r"([a-zA-Z])\s+(['’](?:s|re|t|ll|d|ve|m))\b", r"\1\2", text)
    return re.sub(r"\s+", " ", text)


def sentences(words: list[dict], duration: int) -> list[Cue]:
    """Minimize bad breaks globally. Never skip words to meet a length target."""
    words = [w for w in words if w["text"].strip()]
    n = len(words)
    if not n:
        raise DubError("没有识别到英文讲话。请检查音轨，或试用 --no-separate。")
    starts = [w["start"] for w in words]
    ends = [w["end"] for w in words]
    ends = [min(e, starts[i + 1] if i + 1 < n else duration) for i, e in enumerate(ends)]
    stops = [
        bool(re.search(r"""[.?!]["'’”)]*$""", w["text"]))
        and not re.search(r"(?i)^(mr|ms|mrs|dr|st|e\.g|i\.e|prof|vs|etc)\.$", w["text"])
        for w in words
    ]
    pauses = [starts[i + 1] - ends[i] if i + 1 < n else 0 for i in range(n)]
    cost = [0.0] + [float("inf")] * n
    prev = [-1] * (n + 1)
    for j in range(1, n + 1):
        last = j - 1
        br = 0.0
        if j < n and not stops[last] and pauses[last] < 500:
            tail = words[last]["text"].rstrip("\"'”")
            next_word = words[j]["text"].lower()
            if tail.endswith((",", ";", "-", ":")):
                br = 2.2
            elif next_word in {
                "but",
                "and",
                "so",
                "or",
                "which",
                "because",
                "when",
                "where",
                "that",
                "while",
                "if",
                "as",
                "then",
                "now",
            }:
                br = 3.7
            else:
                br = 8
            if tail.lower() in {
                "and",
                "or",
                "but",
                "a",
                "an",
                "the",
                "its",
                "of",
                "to",
                "in",
                "on",
                "with",
                "by",
                "for",
                "is",
                "are",
                "this",
                "these",
                "that",
                "which",
                "from",
                "i",
                "you",
                "we",
                "our",
                "your",
                "it",
                "not",
                "so",
                "as",
                "will",
                "would",
                "can",
                "could",
                "should",
                "their",
                "my",
                "into",
                "it's",
                "i'm",
            }:
                br += 8
            br *= max(0.1, 1 - pauses[last] / 480)
        extra = 0.0
        for i in range(last, max(-1, j - 33), -1):
            seconds = (ends[last] - starts[i]) / 1000
            if i < last and (seconds > 9.2 or pauses[i] >= 1050):
                break
            if i < last:
                extra += 2.7 * stops[i] + max(0, pauses[i] - 300) / 150
            if not any(w["text"].isalnum() or re.search(r"\w", w["text"]) for w in words[i:j]):
                continue
            score = (
                cost[i]
                + 0.95
                + br
                + extra
                + max(0, 2.2 - seconds) ** 2 * 2.2
                + max(0, seconds - 5.3) ** 2 * 0.64
                + max(0, j - i - 19) ** 2 * 0.08
            )
            if score < cost[j]:
                cost[j], prev[j] = score, i
    result = []
    j = n
    while j > 0:
        i = prev[j]
        if i < 0:
            raise DubError("识别时间戳无法分句。")
        text = clean_english(" ".join(w["text"] for w in words[i:j]))
        next_start = result[-1].start if result else duration
        end = min(next_start, max(ends[j - 1] + 95, starts[i] + 200))
        start = max(0, min(starts[i] - 40, end - 60))
        if start >= end:
            raise DubError("识别时间戳异常。")
        result.append(Cue(start, end, text))
        j = i
    return result[::-1]
