"""UTF-8 SRT parsing, indexing and natural sentence grouping."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass
from html import unescape
from itertools import pairwise
from pathlib import Path

from .common import DubError
from .notation import prose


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


def overlaps(targets: list[Cue], sources: list[Cue]):
    """Return source indices for each half-open target interval, in timeline order."""
    first = 0
    for cue in targets:
        while first < len(sources) and sources[first].end <= cue.start:
            first += 1
        end = first
        while end < len(sources) and sources[end].start < cue.end:
            end += 1
        yield range(first, end)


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


def _compact(text: str):
    text = re.sub(r"</?(?:[ibu]|font(?:\s+[^>]*)?)>", "", text, flags=re.I)
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff，。；：？！、])\s+(?=[\u3400-\u9fff])", "", text)
    return re.sub(r"\s+", " ", text)


def compact(text: str):
    return prose(text, _compact).strip()


def has_text(text: str):
    """A caption needs a letter or number, including non-Latin symbols such as π."""
    return any(c.isalnum() for c in text)


_SPEAKER = re.compile(
    r"^(?:(>>)\s+)?([A-Z][A-Z.'-]+(?: [A-Z][A-Z.'-]*){0,3}(?: \d+)?) *: +|^>> +(?=[A-Z][a-z'’])"
)
_ROLE = re.compile(
    r"(?:AUDIENCE|PROFESSOR|INSTRUCTOR|LECTURER|STUDENTS?|(?:GUEST )?SPEAKER|NARRATOR)(?: \d+)?"
)


def turns(cues):
    """Identify speaker changes without rewriting any editable English cue."""
    labels = {
        i: m
        for i, c in enumerate(cues)
        if (m := _SPEAKER.match(c.text)) and has_text(c.text[m.end() :])
    }
    if not labels:
        return {}
    # Capitalization alone isn't enough. Look for alternating turns with
    # explicit roles or a full name answering a labelled question. Keep
    # numbered headings and isolated shift operators in technical speech.
    names = [m[2] for m in labels.values()]
    counts = Counter(names)
    roles = {name for name in counts if name and _ROLE.fullmatch(name)}
    before = {a for a, b in pairwise(names) if b in roles}
    after = {b for a, b in pairwise(names) if a in roles}
    trusted = roles.copy()
    for name in before | after:
        if not name or name[-1].isdigit():
            continue
        if counts[name] >= 2 and (" " in name or name in before & after):
            trusted.add(name)
    for (_, a), (i, b) in pairwise(labels.items()):
        if (
            a[2] in roles
            and b[2]
            and " " in b[2]
            and not b[2][-1].isdigit()
            and cues[i - 1].text.endswith("?")
        ):
            trusted.add(b[2])
    if counts[None] >= 2:
        trusted.add(None)
    return {
        i: m[0]
        for i, m in labels.items()
        if m[2] in trusted or m[1] and " " in m[2] and not m[2][-1].isdigit()
    }


def without_role(text):
    """A numbered speaker ID is not a quantity in the lecture."""
    m = _SPEAKER.match(text)
    if m and m[2] and _ROLE.fullmatch(m[2]) and has_text(text[m.end() :]):
        return text[m.end() :]
    return text


def dialogue(cues, labels):
    return [
        Cue(c.start, c.end, c.text[len(labels[i]) :]) if i in labels else c
        for i, c in enumerate(cues)
    ]


def _check_interval(n, start, end, previous_end, duration):
    if start >= end or end > duration:
        raise DubError(f"字幕第 {n} 条超出视频范围或起止时间不正确。")
    if start < previous_end:
        raise DubError(f"字幕第 {n} 条与上一条重叠，请先调整时间。")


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
        if not has_text(text):
            raise DubError(f"字幕第 {n} 条没有可读文字。")
        _check_interval(n, start, end, cues[-1].end if cues else 0, duration)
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
    text = re.sub(r"(?i)\b(ends? (?:in|with))\.(?=[a-z]{1,5}\b)", r"\1 .", text)
    text = re.sub(r"(?<=[A-Za-z])\s+-(?=[a-z]{2,}\b)", "-", text)
    text = re.sub(r"\s+([,?!:;%]|\.(?![a-zA-Z]))", r"\1", text.strip())
    text = re.sub(r"([a-zA-Z])\s+(['’](?:s|re|t|ll|d|ve|m))\b", r"\1\2", text)
    return re.sub(r"\s+", " ", text)


def sentences(words: list[dict], duration: int) -> list[Cue]:
    """Minimize bad breaks globally. Never skip words to meet a length target."""
    words = [w for w in words if w["text"].strip()]
    if not words:
        raise DubError("没有识别到英文讲话。请检查音轨，或试用 --no-separate。")
    # ASR chunk boundaries can put a full stop between a negation and its predicate.
    # Only remove weak punctuation before a prompt lower-case continuation.
    for i, (left, right) in enumerate(zip(words, words[1:])):
        if (
            (right.get("inferred_pause") or right["start"] - left["end"] < 350)
            and re.fullmatch(r"(?i)(?:not|cannot|[a-z]+n['’]t)\.", left["text"])
            and re.match(r"(?!(?:and|but|or|so|well|then|now|yet)\b)[a-z]", right["text"])
        ):
            words[i] = {**left, "text": left["text"][:-1]}
    cues = [
        Cue(
            w["start"],
            min(w["end"], words[i + 1]["start"] if i + 1 < len(words) else duration),
            w["text"],
        )
        for i, w in enumerate(words)
    ]
    result = []
    inferred = {i for i, w in enumerate(words) if i and w.get("inferred_pause")}
    for part in reversed(_partition(cues, supplied=False, inferred=inferred)):
        text = clean_english(" ".join(c.text for c in part))
        next_start = result[-1].start if result else duration
        end = min(next_start, max(part[-1].end + 95, part[0].start + 200))
        start = max(0, min(part[0].start - 40, end - 60))
        if start >= end:
            raise DubError("识别时间戳异常。")
        result.append(Cue(start, end, text))
    return result[::-1]


def _partition(cues: list[Cue], *, supplied: bool, inferred=(), boundaries=()):
    """Pick whole spans of timed words or captions. No timestamps inside a cue are inferred."""
    # Unlike ASR words, caption blocks already span pauses within a phrase.
    # A new block of speech costs as much as joining two full sentences so
    # short orphaned captions can stay with their neighbours.
    max_gap = 550 if supplied else 1050
    sentence_cost = 2.7
    start_cost = sentence_cost if supplied else 0.95
    n = len(cues)
    tokens = []
    offsets = [0]
    readable = [0]
    for c in cues:
        tokens.extend(c.text.split() if supplied else [c.text])
        offsets.append(len(tokens))
        readable.append(readable[-1] + bool(re.search(r"\w", c.text)))
    stops = [
        bool(re.search(r"""[.?!]["'’”)]*$""", w.text))
        and not re.fullmatch(
            r"(?i)(mr|ms|mrs|dr|st|e\.g|i\.e|prof|vs|etc)\.", tokens[offsets[i + 1] - 1]
        )
        for i, w in enumerate(cues)
    ]
    pauses = [cues[i + 1].start - cues[i].end if i + 1 < n else 0 for i in range(n)]
    # A dip in level alone should not split a sentence or defeat a grammatical
    # boundary. Its benefit never pays more than the cost of one new cue.
    for j in inferred:
        pauses[j - 1] = 0
    for j in boundaries:
        if j:
            pauses[j - 1] = max(max_gap, pauses[j - 1])
    # Preserve scalar tokens and connected bounds in an ASR word stream.
    # A break before "and" is desirable between clauses but not inside an interval.
    numeric_edges = set()
    if not supplied:
        for i, word in enumerate(tokens):
            if i and tokens[i - 1][-1:].isdigit() and re.match(r"^[.,]\d", word):
                numeric_edges.add(i)
            if (
                i + 3 < n
                and (word.lower(), tokens[i + 2].lower()) in {("between", "and"), ("from", "to")}
                and all(
                    re.fullmatch(r"[-−]?\d+(?:[,.]\d+)*[.,;?!]?", v)
                    for v in (tokens[i + 1], tokens[i + 3])
                )
            ):
                numeric_edges.update((i + 1, i + 2, i + 3))
    cost = [0.0] + [float("inf")] * n
    prev = [-1] * (n + 1)
    for j in range(1, n + 1):
        last = j - 1
        br = 0.0
        if j < n and not stops[last] and pauses[last] < 500:
            edge = offsets[j]
            tail = tokens[edge - 1].rstrip("\"'”")
            next_word = tokens[edge].lower()
            after_number = j - 1 in numeric_edges and tokens[edge][:1].isupper()
            if tail.endswith((",", ";", "-", ":")):
                br = 2.2
            elif after_number or next_word in {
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
                "at",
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
            # Avoid cutting a list in the middle of “A and B and C”.
            if (
                next_word in {"and", "or"}
                and (
                    edge + 2 < len(tokens)
                    and tokens[edge + 2].lower() == next_word
                    or edge >= 2
                    and tokens[edge - 2].lower() == next_word
                )
                and not tail.endswith((",", ";"))
            ):
                br += 8
            if j in numeric_edges:
                br += 16
            br *= max(0.1, 1 - pauses[last] / 480)
            if j in inferred:
                br = max(0.0, br - start_cost)
        extra = 0.0
        for i in range(last, -1, -1):
            seconds = (cues[last].end - cues[i].start) / 1000
            count = offsets[j] - offsets[i]
            if i < last and (seconds > 9.2 or pauses[i] >= max_gap or count > 32):
                break
            if i < last:
                extra += sentence_cost * stops[i] + max(0, pauses[i] - 300) / 150
            if readable[i] == readable[j]:
                continue
            score = (
                cost[i]
                + start_cost
                + br
                + extra
                + max(0, 2.2 - seconds) ** 2 * 2.2
                + max(0, seconds - 5.3) ** 2 * 0.64
                + max(0, count - 19) ** 2 * 0.08
            )
            if score < cost[j]:
                cost[j], prev[j] = score, i
    groups = []
    j = n
    while j > 0:
        i = prev[j]
        if i < 0:
            raise DubError("英文时间戳无法分句。")
        groups.append(cues[i:j])
        j = i
    return groups[::-1]


def import_subtitles(data: str, duration: int) -> list[Cue]:
    """Normalize a local SRT or WebVTT track, rejecting rolling/overlapping cues."""
    data = data.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    vtt = data.startswith("WEBVTT")
    cues = []
    previous_end = 0
    for n, block in enumerate(re.split(r"\n[ \t]*\n+", data), 1):
        lines = block.strip().splitlines()
        if not lines or vtt and re.match(r"^(?:WEBVTT|NOTE|STYLE|REGION)(?:\s|$)", lines[0]):
            continue
        if len(lines) >= 2 and "-->" not in lines[0] and "-->" in lines[1]:
            lines = lines[1:]
        if lines[0].count("-->") != 1:
            raise DubError(f"字幕第 {n} 块缺少时间或条目间空行，请提供标准 SRT 或 WebVTT。")
        start, end = lines[0].split("-->", 1)
        start, end = start.strip(), re.split(r"\s+", end.strip(), maxsplit=1)[0]
        if vtt:
            start, end = (("00:" + t if t.count(":") == 1 else t) for t in (start, end))
        # Lecture captions can encode silence as an empty timed cue. Check
        # the whole timeline, including gaps, before dropping non-speech.
        start, end = parse_time(start), parse_time(end)
        if duration < end <= duration + 200:
            end = duration
        _check_interval(n, start, end, previous_end, duration)
        previous_end = end
        line = " ".join(lines[1:])
        # Do not remove '<', '>' or angle brackets used in programming lessons.
        if vtt:
            line = prose(
                line,
                lambda s: re.sub(
                    r"</?(?:c(?:\.[\w.-]+)?|v|lang|ruby|rt)(?:\s+[^>]*)?>|<[\d:.]+>", "", s
                ),
            )
        line = compact(prose(line, unescape))
        if "-->" in line:
            raise DubError(f"字幕第 {n} 块含时间分隔符，请检查条目间空行。")
        if not line or line == "--":
            continue
        if re.fullmatch(r"(?:>> )?(?:\[[^\]]+\]|\([^)]*\)|[♪♫\s]+)", line) and re.search(
            r"(?i)\b(?:applause|laughter|music|silence|cheering|laughs|sighs)\b|[♪♫]", line
        ):
            continue
        if not has_text(line):
            raise DubError(f"字幕第 {n} 块没有可读文字。")
        cues.append(Cue(start, end, line))
    if not cues:
        raise DubError("字幕中没有讲话内容。")
    return cues


def join_phrases(cues: list[Cue], *, isolated=()) -> list[Cue]:
    """Join incomplete caption lines without fabricating word timestamps."""
    boundaries = set(turns(cues))
    for i in isolated:
        boundaries.update((i, i + 1))
    return [
        Cue(part[0].start, part[-1].end, " ".join(c.text for c in part))
        for part in _partition(cues, supplied=True, boundaries=boundaries)
    ]


def supplied_tracks(src, media, english, chinese):
    """Resolve explicitly supplied tracks, an exact sidecar or one tagged English stream."""
    from .common import ff, video_input

    implicit = english is None
    if implicit:
        english = next(
            (p for ext in (".en.srt", ".en.vtt") if (p := src.with_suffix(ext)).is_file()), None
        )
    tracks = {}
    for key, path in (("english", english), ("chinese", chinese)):
        try:
            if path is not None:
                data = path.read_text(encoding="utf-8-sig")
            elif key == "english" and (stream := media.get("english_stream")) is not None:
                data = ff(
                    *video_input(src, media),
                    "-map",
                    f"0:{stream}",
                    "-c:s",
                    "srt",
                    "-f",
                    "srt",
                    "pipe:1",
                ).decode("utf-8-sig")
            else:
                continue
            cues = import_subtitles(data, media["duration"])
        except (OSError, UnicodeError, DubError) as e:
            if key == "english" and implicit and path is None:
                print(f"  内嵌英文字幕无法直接使用，改用语音识别。{e}")
                continue
            raise DubError(f"无法导入字幕 {path}。{e}") from e
        tracks[key] = [c.json() for c in cues]
    return tracks


def accept_track(job, path, incoming, previous):
    """Import once. Local edits win until the supplied file also changes."""
    rows = [Cue(**x) for x in incoming]
    if path.exists():
        current = read_srt(path, job.duration)
        if previous == incoming or current == rows:
            return current
        if [c.json() for c in current] != previous:
            raise DubError(
                f"{path.name} 和外部字幕同时被修改。已保留两份，请先合并或用 -o 另建任务。",
                kind="conflict",
            )
    job.save_user_file(path, srt(rows))
    return rows
