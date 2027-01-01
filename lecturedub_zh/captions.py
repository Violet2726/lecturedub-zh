"""Lay out timed pairs of Chinese/English subtitles around slide content."""

from __future__ import annotations

import math
import os
import re
from itertools import groupby
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from .common import (
    ROOT,
    CommandError,
    DubError,
    failure_kind,
    ff_stream,
    sha,
    read,
    write,
    digest,
    video_input,
)
from .notation import technical_spans, verbal_spans
from .subtitles import Cue, clean_english, overlaps, read_srt

CLOSE = "，。、；：！？：」』）】”’…,.!?:;)]%"
OPEN = "《〈「『（【“‘(["
HAN = re.compile(r"[\u3400-\u9fff]")
LATIN = re.compile(r"[\w.+#@:/\\-]+", re.ASCII)
FOCUS = re.compile(
    r"\b(?:but|so|or|and|if|which|because|when|where|while|though|that|as|then|even|however|instead|since)\b",
    re.I,
)
WEAK = re.compile(
    r"(?:^|\s)(?:it|the|a|an|to|of|and|or|but|my|these|those|any|its|their|our|his|some|at|in|your|this|on|for|that|which|is|are|with|as|from|by|very|more|you|not|we|I)$",
    re.I,
)
CONNECT = re.compile(
    r"(?:而且|或者|因为|但是|如果|我们|你们|那个|就会|也就是|也可以|其实|然后|还能|比如|所以|这样|通过|也能|但|而|让|把|将|来|可|是|就|又|和|也|用|在)"
)
WINDOWS = (
    Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
    if os.name == "nt"
    else Path("/mnt/c/Windows/Fonts")
)
CJK = Path("/usr/share/fonts/opentype/noto")
NOTO = ROOT / ".tools/fonts/NotoSansCJKsc-Bold.otf"


@dataclass(frozen=True)
class Page:
    start: int
    end: int
    zh: str
    en: str
    index: int
    lift_pct: float = 0.0
    scale: float = 1.0
    offset: int = 0

    @property
    def duration(self):
        return self.end - self.start


def paired(zh: list[Cue], en: list[Cue]):
    """Pair by time even when a split and a merge cancel out in the counts."""
    for n, (cue, links) in enumerate(zip(zh, overlaps(zh, en), strict=True), 1):
        yield Page(cue.start, cue.end, cue.text, " ".join(en[j].text for j in links), n)


def apply_layout(pages: list[Page], rules) -> list[Page]:
    """Lift selected source cues, including every page of a split cue."""
    if not isinstance(rules, list):
        raise DubError("subtitle-layout.json 必须是由上移规则组成的 JSON 数组。")
    shifts = {}
    count = max((page.index for page in pages), default=0)
    for n, rule in enumerate(rules, 1):
        message = f"subtitle-layout.json 第 {n} 条规则"
        if not isinstance(rule, dict) or set(rule) != {"first", "last", "lift_pct"}:
            raise DubError(f"{message} 需要 first、last 和 lift_pct。")
        a, b, lift = rule["first"], rule["last"], rule["lift_pct"]
        if type(a) is not int or type(b) is not int or not 1 <= a <= b <= count:
            raise DubError(f"{message} 的起止序号须在 1 到 {count} 之间。")
        if type(lift) not in (float, int) or not 0 <= lift <= 20:
            raise DubError(f"{message} 的 lift_pct 须在 0 到 20 之间。")
        for index in range(a, b + 1):
            if index in shifts:
                raise DubError(f"{message} 与其他规则在第 {index} 句重叠。")
            shifts[index] = float(lift)
    return [
        replace(p, lift_pct=shifts[p.index], scale=1.0, offset=0) if p.index in shifts else p
        for p in pages
    ]


class Face:
    def __init__(self, lang):
        from PIL import ImageFont

        zh = lang == "zh"
        env = "LECTUREDUB_ZH_" + lang.upper() + "_FONT"
        candidates = (
            [
                (WINDOWS / "msyhbd.ttc", 0),
                (WINDOWS / "msyh.ttc", 0),
                (NOTO, 0),
                (CJK / "NotoSansCJK-Bold.ttc", 2),
                (CJK / "NotoSansCJK-Regular.ttc", 2),
                (Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"), 0),
            ]
            if zh
            else [
                (WINDOWS / "seguisb.ttf", 0),
                (WINDOWS / "arial.ttf", 0),
                (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), 0),
                (NOTO, 0),
            ]
        )
        if os.environ.get(env):
            candidates = [(Path(os.environ[env]).expanduser().resolve(), 0)]
        for path, idx in candidates:
            if not path.is_file():
                continue
            try:
                f = ImageFont.truetype(str(path), 128, index=idx)
                if zh and bytes(f.getmask("汉")) == bytes(f.getmask("译")):
                    continue
            except (OSError, ValueError):
                continue
            self.font = f
            family, weight = f.getname()
            self.family = "Segoe UI Semibold" if path.name.lower() == "seguisb.ttf" else family
            self.bold = -1 if "bold" in weight.lower() and zh else 0
            self.path = path
            self.hash = sha(path)
            self.em = sum(f.getmetrics())
            if re.search(r"[,\\\r\n{}]", self.family):
                raise DubError(f"字体名称不适用于 ASS，请换用其他 {env} 文件。")
            return
        raise DubError(
            f"缺少{'中文' if zh else '英文'}字体，请设置 {env} 指向本地字体，或运行 .venv/bin/python scripts/assets.py --groups fonts。"
        )

    @lru_cache(maxsize=4096)
    def width(self, text):
        # libass uses the full ascender-to-descender span as its nominal size.
        return self.font.getlength(text) / self.em


def _boundary(text, k, zh):
    a, b = text[:k].rstrip(), text[k:].lstrip()
    if not a or not b or b[0] in CLOSE or a[-1] in OPEN or not a[-1:].strip():
        return None
    if not any(c.isalnum() for c in a) or not any(c.isalnum() for c in b):
        return None
    if LATIN.fullmatch(a[-1]) and LATIN.fullmatch(b[0]) and not text[k - 1].isspace():
        return None
    if not zh and not text[k - 1].isspace() and a[-1] not in "，。？！":
        return None
    if re.search(r"(?i)\b(?:one|two|three)$", a) and b.lower().startswith("or more"):
        return 1.9
    if a[-1] in ".!?。？！" and not re.search(r"(?i)\b(?:mr|dr|ms|vs|mrs)\.$", a):
        return 0
    if a[-1] in ",;:，；：":
        return 0.09
    if a[-1] in "、—":
        return 0.22
    if zh:
        if b[0] in "的着了过" or a[-1] in "你我他她它":
            return 1.55
        if a[-1] in "的与和在是对把被用从让这那还就很到":
            return 1.3
        if CONNECT.match(b):
            return 0.27
    else:
        if WEAK.search(a):
            return 1.3
        if FOCUS.match(b):
            return 0.24
    return 0.72


def _options(text, face, zh, ideal=0.5, *, balanced=True):
    """Balanced cuts with a bias toward punctuation and clause boundaries."""
    if not text:
        return []
    width = max(0.001, face.width(text))
    protected = {i for m in technical_spans(text) for i in range(m.start + 1, m.end)}
    inside = set()
    if zh:
        from rjieba import tokenize

        # Word boundaries are estimates. Prefer them at both line and page
        # breaks, but allow a narrow column to split an unfamiliar name.
        inside = {i for word, a, b in tokenize(text) if HAN.search(word) for i in range(a + 1, b)}
    else:
        for start, end, _ in verbal_spans(text):
            protected.update(range(start + 1, end))
    options = []
    for k in range(1, len(text)):
        if k in protected or text[k].isspace():
            continue
        if balanced and abs(k / len(text) - ideal) > 0.38:
            continue
        cost = _boundary(text, k, zh)
        if cost is None:
            continue
        a, b = text[:k].strip(), text[k:].strip()
        f = face.width(a) / width
        if balanced and not 0.17 <= f <= 0.83:
            continue
        options.append((cost + 2 * (k in inside) + 3.75 * (f - ideal) ** 2, f, a, b))
    return sorted(options, key=lambda item: item[0])[:16]


def _shared(text):
    return {
        t.lower().rstrip(".,:")
        for t in re.findall(r"[A-Za-z][A-Za-z0-9.+#_-]*|[0-9]+", text)
        if len(t) >= 2 or t.isdigit()
    }


class Layout:
    def __init__(self, aspect, height=None):
        if not 0.08 < aspect < 15:
            raise DubError("视频宽高比异常，无法生成双语字幕。")
        self.h = round(720 / min(1, aspect))
        self.w = round(self.h * aspect)
        self.width = self.w * 0.862
        self.bottom = self.h - round(self.h * 0.047)
        self.scale = min(1.0, self.w / 940)
        self.zh = Face("zh")
        self.en = Face("en")
        # ASS scales every dimension from PlayResY. At 180p, 37 script units
        # produce a 9.25 px em and thin strokes can be entirely antialiased.
        self.pixel = self.h / (height or self.h)
        self.cn_size = max(50 * self.scale, 18 * self.pixel)
        self.en_size = max(37 * self.scale, 16 * self.pixel)

    def widths(self, a, b):
        return (
            self.zh.width(a) * self.cn_size / self.width,
            self.en.width(b) * self.en_size / self.width,
        )

    def _choose_split(self, p):
        common = _shared(p.zh) & _shared(p.en)
        best = None
        zh_opts = _options(p.zh, self.zh, True)
        en_opts = _options(p.en, self.en, False)
        for cost_z, rz, za, zb in zh_opts:
            left_z = _shared(za) & common
            for cost_e, re_, ea, eb in en_opts:
                if left_z != (_shared(ea) & common):
                    continue
                if abs(rz - re_) > 0.29:
                    continue
                overflow = max(*self.widths(za, ea), *self.widths(zb, eb)) - 1.04
                score = cost_e + cost_z + 6.0 * (rz - re_) ** 2 + max(0, overflow) * 7
                if not best or score < best[0]:
                    best = (score, 0.55 * re_ + 0.45 * rz, za, zb, ea, eb)
        return best

    def split(self, p: Page, anchors=None, depth=0, offset=0):
        wide = max(self.widths(p.zh, p.en))
        if wide <= 1.115 or p.duration < 2800 or depth >= 5 or not p.zh or not p.en:
            return [p]
        best = self._choose_split(p)
        if not best:
            return [p]
        _, fraction, za, zb, ea, eb = best
        middle = round(p.start + fraction * p.duration)
        cut = offset + len("".join(ea.split()))
        boundary = anchors.get(cut) if anchors else None
        if boundary is not None and abs(boundary - middle) < p.duration * 0.19:
            middle = boundary
        middle = max(p.start + 1250, min(p.end - 1250, middle))
        left = replace(p, end=middle, zh=za, en=ea)
        right = replace(p, start=middle, zh=zb, en=eb)
        return self.split(left, anchors, depth + 1, offset) + self.split(
            right, anchors, depth + 1, cut
        )

    def pages(self, zh, en, words=()):
        pages = []
        k = 0
        for p in paired(zh, en):
            while k < len(words) and words[k]["start"] < p.start:
                k += 1
            last = k
            while last < len(words) and words[last]["start"] < p.end:
                last += 1
            # An imported caption can contain many words but only one known
            # start. Match the entire source before using any of its anchors.
            pieces = words[k:last]
            raw = " ".join(w["text"] for w in pieces)
            anchors = {}
            if raw == p.en or clean_english(raw) == p.en:
                offset = 0
                for piece in pieces:
                    anchors[offset] = piece["start"]
                    offset += len("".join(piece["text"].split()))
            pages.extend(self.split(p, anchors))
        return pages

    def lines(self, text, lang, *, offset=0):
        zh = lang == "zh"
        face = self.zh if zh else self.en
        base = self.cn_size if zh else self.en_size
        column = abs(offset) in _COLUMNS
        width = (0.90 - 2 * abs(offset) / _W) * self.w if column else self.width
        if not text:
            return [], base
        if len(text) <= 3:
            base = max(base, 18 * self.pixel)
        parts = [text]
        capacity = 1.115 * width / base

        def row_count(value):
            return math.ceil(face.width(value) / capacity)

        while any(face.width(s) > capacity for s in parts):
            k = max(range(len(parts)), key=lambda i: face.width(parts[i]))
            s = parts[k]
            candidates = _options(s, face, zh, balanced=False)
            if not candidates:
                # Preserve identifiers and complete expressions. Scale this line
                # only as far as a readable font permits.
                break
            # A midpoint cut can turn a three-line phrase into two pairs
            # of short lines. Prefer a break that needs fewer rows.
            _, _, a, b = min(candidates, key=lambda z: row_count(z[2]) + row_count(z[3]))
            parts[k : k + 1] = [a, b]
            if len(parts) > 6:
                raise DubError("单条字幕过长，无法清晰显示。请拆成较短的字幕。")
        size = min(base, width / max(0.01, max(face.width(s) for s in parts)))
        floor = max(12 * self.pixel, base * 0.42)
        if column:
            floor = max((18 if zh else 16) * self.pixel, base * 0.88)
        if size < floor:
            raise DubError("单个标识符或公式超出可读宽度，请调整该条字幕的表达。")
        return parts, size


def _text_bands(image):
    """Detect rows of small high-contrast glyphs on a flat light or dark panel."""
    import numpy as np

    # Each tile looks for a short stack of many horizontal intensity
    # transitions, bounded by two flat margins. No OCR or extra model.
    p = image.astype(np.int16)
    h, w = p.shape
    dx = max(64, w // 8)
    x = np.arange(0, w - dx - 1, max(16, dx // 4))
    edges = (np.abs(p[:, 2:] - p[:, :-2]) >= 24).cumsum(axis=1, dtype=np.int16)
    counts = edges[:, x + dx - 1] - edges[:, x]
    active = (counts >= 7).T
    tiles, borders = np.nonzero(np.diff(np.pad(active, ((0, 0), (1, 1))), axis=1))
    boxes = []
    for tile, a, b in zip(tiles[::2], borders[::2], borders[1::2]):
        if not 4 <= b - a <= 24 or a < 4 or b + 4 >= h:
            continue
        if counts[a:b, tile].max() < 13:
            continue
        if counts[a - 4 : a, tile].min() > 2 or counts[b : b + 4, tile].min() > 2:
            continue
        i = x[tile]
        bg = p[[a - 3, b + 2], i : i + dx]
        level = np.median(bg)
        if np.mean(np.abs(bg - level) < 10) < 0.82:
            continue
        inside = p[a:b, i : i + dx]
        ink = np.abs(inside - level) >= 30
        if not 0.06 <= ink.mean() <= 0.52:
            continue
        cols = np.nonzero(ink.any(axis=0))[0]
        if cols[-1] - cols[0] < 38:
            continue
        left, right = int(i + cols[0]), int(i + cols[-1])
        top, bot = int(a - 2), int(b + 2)
        # Adjacent horizontal tiles often see the same line of text.
        for q in boxes:
            if left <= q[2] + 12 and abs(q[1] - top) < 5:
                q[0] = min(q[0], left)
                q[1] = min(q[1], top)
                q[2] = max(q[2], right)
                q[3] = max(q[3], bot)
                break
        else:
            boxes.append([left, top, right, bot])
    return boxes


# Glyph boxes use the lower half of the preview. Blank strips use frame coordinates.
_W, _H = 768, 432
# Shared centres keep the column stable when a presenter moves.
# Each column leaves 5% of the picture clear at the outside edge.
_COLUMNS = tuple(round((0.90 - width) * _W / 2) for width in (0.40, 0.34, 0.28))


def _board_marks(image):
    """Sparse, large symbols on a dark board do not form printed lines."""
    import numpy as np
    from scipy import ndimage

    # A stroke has two darker flanks. A single step edge (e.g. a
    # presenter in a light shirt) is not evidence of handwriting.
    p = image.astype(np.int16)
    ink = np.zeros_like(image, dtype=bool)
    ink[:, 6:-6] = p[:, 6:-6] - np.maximum(p[:, :-12], p[:, 12:]) >= 72
    ink[6:-6] |= p[6:-6] - np.maximum(p[:-12], p[12:]) >= 72
    if np.count_nonzero(ink) < 90:
        return []
    labels, _ = ndimage.label(ink, np.ones((3, 3)))
    sizes = np.bincount(labels.ravel())
    boxes = []
    for i, (rows, cols) in enumerate(ndimage.find_objects(labels), 1):
        x, y, r, b = cols.start, rows.start, cols.stop, rows.stop
        w, h = r - x, b - y
        if sizes[i] < 30 or max(w, h) < 18 or (w > 64 and h < 11):
            continue
        if r <= 0.05 * _W or x >= 0.95 * _W or w > 0.45 * _W:
            continue
        patch = image[max(y - 6, 0) : b + 6, max(x - 6, 0) : r + 6]
        if np.count_nonzero(patch < 115) >= patch.size * 0.60:
            boxes.append([x, y, r, b])
    # Require several distinct symbols in addition to incidental
    # strokes. Once confirmed, keep the bars, brackets and signs too.
    symbols = [b for x, y, r, b in boxes if 13 <= r - x <= 96 and 17 <= b - y <= 150]
    return boxes if len(symbols) >= 3 and max(symbols) > _H / 4 else []


def _blank_strips(image):
    """Find empty horizontal space on a slide, without assuming light paper.

    Require flat rows across the *whole* picture, including regions where
    the small-glyph detector would miss a diagram, lecturer or equation.
    Exclude only dark pillarboxes and leave room for outlines and shadows.
    """
    import numpy as np

    # Only discard *symmetric*, full-height black bars. A black editor
    # margin or a person off to the side is not empty space.
    cols = np.flatnonzero(image.max(axis=0) > 32)
    panel = image
    if len(cols) and cols[-1] - cols[0] > _W * 0.58 and abs(cols[0] + cols[-1] - _W + 1) <= 6:
        panel = image[:, cols[0] + 4 : cols[-1] - 4]
    p = panel.astype(np.int16)
    level = p[:, ::10].mean(axis=1).astype(np.int16)
    flat = np.count_nonzero(np.abs(p - level[:, None]) > 16, axis=1) <= 1
    flat &= np.abs(np.diff(level, prepend=level[0])) < 10
    spans = np.flatnonzero(np.diff(np.r_[0, flat, 0])).reshape(-1, 2)
    return [[int(a) + 5, int(b) - 5] for a, b in spans if b - a > _H * 0.10]


def _scan(job, hardware):
    import numpy as np

    options = (
        ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
        if hardware
        else ["-skip_frame", "noref"]
    )
    scale = (
        f"scale_cuda={_W}:{_H}:format=yuv420p,hwdownload,format=yuv420p"
        if hardware
        else f"scale={_W}:{_H}:flags=area"
    )
    vf = f"fps=1:start_time=0,{scale},format=gray"
    command = [
        "-filter_threads",
        "2",
        *options,
        *video_input(job.source, job.info),
        "-map",
        f"0:{job.info['video']}",
        "-vf",
        vf,
        "-threads:v",
        "1",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    length = _W * _H
    frames = []
    try:
        with ff_stream(*command) as output:
            while frame := output.read(length):
                if len(frame) != length:
                    return None
                image = np.frombuffer(frame, dtype=np.uint8).reshape(_H, _W)
                lower = image[_H // 2 :]
                frames.append([_text_bands(lower) + _board_marks(lower), _blank_strips(image)])
    except CommandError as exc:
        if failure_kind(exc) != "media":
            raise
        return None
    return frames or None


def _screen_text(job):
    # Cache only the occupied rectangles and clear strips. Audio edits
    # and caption timing changes never need a second decode.
    path = job.cache / "screen.json"
    key = digest("screen-v4", job.cfg["sha256"])
    old = read(path, {})
    cached = old.get("frames")
    if isinstance(cached, list) and old.get("digest") == digest(key, cached):
        return cached
    if job.duration < 1000:
        return []
    for hardware in (False,) if job.cfg.get("engine_device") == "cpu" else (True, False):
        frames = _scan(job, hardware)
        if frames:
            write(
                path,
                dict(
                    digest=digest(key, frames),
                    frames=frames,
                    decoder="nvdec" if hardware else "cpu",
                ),
            )
            return frames
    print("未能检测画面文字，本次使用默认字幕位置。", flush=True)
    return []


def _scaled(rows, scale):
    if not rows or scale == 1:
        return rows
    bottom = rows[0][1]
    return [(x * scale, bottom + (y - bottom) * scale, h * scale) for x, y, h in rows]


def _fit_page(rows, boxes, lift, min_scale):
    # Prefer centered captions. Allow a small horizontal adjustment to leave
    # a terminal prompt at one side readable. Both languages move together.
    best = None
    for scale in (1, 0.94, 0.88, 0.82):
        if scale < min_scale:
            break
        edge = _W * 0.455 - max(r[0] for r in rows) * scale
        reach = max(0, min(_W * 0.07, edge))
        lo, hi = _W / 2 - reach, _W / 2 + reach
        for half, y, h in _scaled(rows, scale):
            y -= _H * lift / 100
            for x0, top, x1, bot in boxes:
                if top > y + 1 or bot < y - h * 0.91 - 1:
                    continue
                if x0 < _W / 2:
                    lo = max(lo, x1 + half + 5)
                else:
                    hi = min(hi, x0 - half - 5)
        if lo <= hi:
            offset = min(max(lo, _W / 2), hi) - _W / 2
            candidate = (abs(offset) / 220 + 1 - scale, scale, round(offset))
            if not best or candidate < best:
                best = candidate
            if best[0] == 0:
                break
    return best


def _obstruction(page, rows, grid, lift, *, envelope=False, style=(1, 0)):
    """Estimate seconds of overlap. Saturate on dense texture, which can be a graph."""
    area = visible = 0.0
    scale, dx = style
    mid = _W / 2 + dx
    rows = _scaled(rows, scale)
    for i in range(page.start // 1000, min(len(grid), (page.end + 999) // 1000)):
        overlap = 0
        boxes = grid[i]
        if envelope and len(boxes) > 1:
            # A group of labels can surround a diagram. Keep the space
            # between them free if a fully empty strip is available.
            left, top, right, bottom = zip(*boxes)
            boxes = [(min(left), min(top), max(right), max(bottom))]
        for half, y, h in rows:
            y -= _H * lift / 100
            for x0, top, x1, bottom in boxes:
                height = min(y, bottom) - max(y - h * 0.91, top)
                if height > 0:
                    width = min(mid + half, x1) - max(mid - half, x0)
                    overlap += height * max(0, width)
        if overlap:
            seconds = (min(page.end, (i + 1) * 1000) - max(page.start, i * 1000)) / 1000
            area += seconds * overlap
            visible += seconds
    # About two full-size Chinese glyphs in this preview occupy 0.5%
    # of the frame. Do not keep penalizing a texture after saturation.
    return min(visible, area / (_W * _H * 0.005))


def _empty_lifts(items, layout, lines, strips):
    """Require the whole bilingual group to fit, at full size, on every sample."""
    first, stop = items[0].start // 1000, (items[-1].end + 999) // 1000
    if stop > len(strips) or not all(strips[first:stop]):
        return
    top = min(y - h for rows, _ in lines for _, y, h in rows) + _H / 2
    bottom = layout.bottom * _H / layout.h
    for lift in range(46, 85, 2):
        shift = _H * lift / 100
        if top - shift < _H * 0.055:
            break
        if all(
            any(a <= top - shift and bottom - shift <= b for a, b in bands)
            for bands in strips[first:stop]
        ):
            yield lift


def _rows(layout, p, offset=0):
    bottom = layout.bottom
    minimum = 0.0
    rows = []
    for lang in ("en", "zh"):
        parts, size = layout.lines(getattr(p, lang), lang, offset=offset)
        if parts:
            # A wide identifier may have already shrunk to fit. Do not
            # reduce its type again on the basis of the nominal size.
            floor = 16 if lang == "en" and len(getattr(p, lang)) > 3 else 18
            minimum = max(minimum, floor * layout.pixel / size)
        face = getattr(layout, lang)
        for text in reversed(parts):
            half = face.width(text) * size / layout.w * _W / 2
            y = bottom / layout.h * _H - _H / 2
            rows.append((half, y, size / layout.h * _H))
            bottom -= round(size * 0.97)
    return rows, min(1.0, minimum)


def _columns(items, layout, grid):
    # A presenter and a column of pseudocode often share a wide picture.
    # Stay in the lower 35% of the frame. Require sustained text and an unobstructed
    # column for every row, including all parts of the same spoken cue.
    start, stop = items[0].start // 1000, (items[-1].end + 999) // 1000
    if stop > len(grid) or any(
        len(frame) < 3 or max(r[3] for r in frame) - min(r[1] for r in frame) < 0.1 * _H
        for frame in grid[start:stop]
    ):
        return
    for offset in _COLUMNS:
        try:
            lines = [_rows(layout, p, offset)[0] for p in items]
        except DubError:
            continue
        if any(
            not rows or len(rows) > 5 or rows[-1][1] - rows[-1][2] < 0.15 * _H for rows in lines
        ):
            continue
        for dx in (-offset, offset):
            mid = _W / 2 + dx
            if all(
                bot < y - h - 4 or top > y + 3 or left > mid + half + 6 or right < mid - half - 6
                for page, rows in zip(items, lines, strict=True)
                for frame in grid[page.start // 1000 : (page.end + 999) // 1000]
                for left, top, right, bot in frame
                for half, y, h in rows
            ):
                yield dx


def _placements(items, layout, grid, strips=()):
    lines = []
    min_scale = 0.0
    for p in items:
        boxes = {tuple(r) for frame in grid[p.start // 1000 : (p.end + 999) // 1000] for r in frame}
        rows, minimum = _rows(layout, p)
        min_scale = max(min_scale, minimum)
        lines.append((rows, boxes))

    plain = [(1.0, 0)] * len(items)
    if not any(boxes for _, boxes in lines):
        return {(0, 0): (0.0, plain)}
    candidates = {}
    for lift in range(0, 21, 2):
        if any(y - h - _H * lift / 100 < -0.08 * _H for rows, _ in lines for _, y, h in rows):
            break
        styles = [_fit_page(rows, boxes, lift, min_scale) for rows, boxes in lines]
        if all(styles):
            candidates[lift] = [(s[1], s[2]) for s in styles]
        else:
            candidates[lift] = None

    # Keep a clear solution in the normal subtitle band whenever possible.
    # On dense slides require a local improvement before trading off
    # continuity with neighbouring cues.
    clear = any(place for k, place in candidates.items() if k <= 12)
    upper = list(_empty_lifts(items, layout, lines, strips))
    options = {}
    baseline = ()
    for lift, styles in candidates.items():
        risk = 0.0
        if not styles:
            if clear:
                continue
            losses = [
                _obstruction(p, rows, grid, lift) for p, (rows, _) in zip(items, lines, strict=True)
            ]
            if not lift:
                baseline = losses
            elif any(x > b for x, b in zip(losses, baseline, strict=True)):
                continue
            risk = sum(losses)
            styles = plain
        if upper:
            risk = sum(
                _obstruction(p, rows, grid, lift, envelope=True, style=style)
                for p, (rows, _), style in zip(items, lines, styles, strict=True)
            )
        cost = risk + sum(
            p.duration / 1000 * (lift / 100 + abs(dx) / _W + 1 - scale)
            for p, (scale, dx) in zip(items, styles, strict=True)
        )
        if not clear and lift and cost >= options[0, 0][0]:
            continue
        options[lift, 0] = cost, styles
    length = sum(p.duration for p in items) / 1000
    for lift in upper:
        options[lift, 0] = 0.20 * length, plain
    if not clear and not upper:
        for dx in _columns(items, layout, grid):
            options[0, dx] = abs(dx) / _W * length, [(1.0, dx)] * len(items)
        # If the writing extends from the centre all the way to the
        # subtitle band, raising the text can obscure even more of it.
        # Try a compact group close to the bottom edge, keeping over
        # 3% clear below the English baseline and preserving legibility.
        if sum(baseline) > length * 0.15 and items[-1].end <= 1000 * len(grid):
            scale = max(0.88, min_scale)
            widest = max(half for rows, _ in lines for half, _, _ in rows)
            reach = max(0, round(min(0.07 * _W, 0.455 * _W - widest * scale)))
            for dx in (0, -reach, reach):
                style = (scale, dx)
                losses = [
                    _obstruction(p, rows, grid, -1.5, style=style)
                    for p, (rows, _) in zip(items, lines, strict=True)
                ]
                if any(x > b for x, b in zip(losses, baseline, strict=True)):
                    continue
                cost = sum(losses) + length * (1.02 - scale + abs(dx) / _W)
                if cost < options[0, 0][0]:
                    options[-1.5, dx] = cost, [style] * len(items)
    return options or {(0, 0): (0.0, plain)}


def _avoid_text(pages, layout, grid, strips=()):
    """Balance overlap, readability and motion over successive spoken cues."""
    if not grid:
        return pages

    def change(prev, pos):
        if pos == prev:
            return 0.0
        return 1 + min(abs(pos[0] - prev[0]), 20) / 5 + 2 * (pos[1] != prev[1])

    costs = {(0, 0): 0.0}
    path = []
    prev_end = -4000
    for _, group in groupby(pages, lambda p: p.index):
        items = list(group)
        close = items[0].start - prev_end < 1300
        choices = _placements(items, layout, grid, strips)
        current = {}

        for pos, (local, styles) in choices.items():
            cost, prior = min(
                (v + (change(prev, pos) if close else 0), prev) for prev, v in costs.items()
            )
            current[pos] = cost + local, prior, styles
        costs = {pos: value[0] for pos, value in current.items()}
        path.append((items, current))
        prev_end = items[-1].end
    pos = min(costs, key=costs.get)
    result = []
    for items, options in reversed(path):
        _, prior, styles = options[pos]
        for p, (scale, dx) in zip(reversed(items), reversed(styles), strict=True):
            result.append(replace(p, lift_pct=pos[0], scale=scale, offset=dx))
        pos = prior
    return result[::-1]


def ass_time_ms(ms):
    """The event clock seen by libass, rounded to integral centiseconds."""
    return (ms + 5) // 10 * 10


def _stamp(ms):
    secs, cs = divmod(ass_time_ms(ms) // 10, 100)
    mins, secs = divmod(secs, 60)
    hours, mins = divmod(mins, 60)
    return f"{hours}:{mins:02d}:{secs:02d}.{cs:02d}"


def _literal(text):
    return (
        text.replace("{", "｛")
        .replace("}", "｝")
        .replace("\\", "＼")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def ass(layout, pages):
    styles = []
    for key, face, size, color, outline in [
        ("ZH", layout.zh, layout.cn_size, "FFFFFF", 2.45),
        ("EN", layout.en, layout.en_size, "F7F7F7", 2.0),
    ]:
        styles.append(
            f"Style: {key},{face.family},{size:.2f},&H00{color},&H00FFFFFF,&H07080808,&H8A000000,{face.bold},0,0,0,100,100,0,0,1,{max(outline * layout.scale, 1.1 * layout.pixel):.2f},{1.10 * layout.scale:.2f},2,0,0,0,1"
        )
    result = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {layout.w}",
        f"PlayResY: {layout.h}",
        # The encoded width can differ from the display width (anamorphic
        # video). Tell libass which aspect ratio the glyph widths assume.
        f"LayoutResX: {layout.w}",
        f"LayoutResY: {layout.h}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        *styles,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    max_lines = 0
    for p in pages:
        bottom = layout.bottom - round(layout.h * p.lift_pct / 100)
        rows = 0
        for key, text in [("EN", p.en), ("ZH", p.zh)]:
            parts, size = layout.lines(text, key.lower(), offset=p.offset)
            step = round(size * 0.97 * p.scale)
            for segment in reversed(parts):
                center = round(layout.w * (0.5 + p.offset / _W))
                if len(segment) <= 3 and size < 24 * layout.pixel:
                    # A single centred stem (I, l) otherwise straddles two pixels.
                    center = round(center + layout.pixel / 2, 2)
                tags = rf"{{\an2\pos({center},{bottom})\fs{size * p.scale:.2f}\q2}}"
                result.append(
                    f"Dialogue: 0,{_stamp(p.start)},{_stamp(p.end)},{key},,0,0,0,,{tags}{_literal(segment)}"
                )
                bottom -= step
                rows += 1
        max_lines = max(max_lines, rows)
        if bottom < layout.h * (0.05 if p.lift_pct > 20 else 0.42):
            raise DubError(f"第 {p.index} 条字幕超出可读区域，请拆分文字后重试。")
    return "\n".join(result) + "\n", max_lines


def prepare_files(directory, layout, script):
    """Give FFmpeg fixed safe filter names even for user paths with quotes or colons."""
    directory = Path(directory)
    fonts = directory / "fonts"
    fonts.mkdir()
    for lang, font in (("zh", layout.zh), ("en", layout.en)):
        dest = fonts / (lang + font.path.suffix)
        if os.name == "nt":
            import shutil

            shutil.copyfile(font.path, dest)
        else:
            dest.symlink_to(font.path.resolve())
    (directory / "captions.ass").write_text(script, encoding="utf-8")


def compose(job, zh):
    """Build one shared plan used for the final render and its offline checks."""
    layout = Layout(job.info["aspect"], job.info.get("display_height", job.info["height"]))
    en = read_srt(job.en, job.duration)
    transcript = read(job.asr, {})
    anchors = transcript.get("words") or transcript.get("submitted", [])
    for entry in transcript.get("timing", []):
        if times := entry["after_ms"]:
            i = entry["index"] - 1
            anchors[i] = dict(anchors[i], start=times[0], end=times[1])
    scan = _screen_text(job)
    pages = _avoid_text(
        layout.pages(zh, en, anchors), layout, [b for b, _ in scan], [s for _, s in scan]
    )
    rules = job.path / "subtitle-layout.json"
    if rules.exists():
        pages = apply_layout(pages, read(rules))
    script, nlines = ass(layout, pages)
    return layout, pages, script, nlines
