"""Offline faster-whisper, with fixed English decoding and word timestamps."""

from __future__ import annotations

import re
import time

from .common import Job, DubError, activity, checked_audio, digest, progress, read, samples, write
from . import speech_backend as speech
from .subtitles import Cue, accept_track, dialogue, join_phrases, read_srt, sentences, srt, turns

RATE = 16000
VERSION = "large-v2-17a1b1d4-int8-acoustic-windows-v5"
# A quarter-second of uncovered voiced 10 ms frames can hide an entire word.
_MISSED_FRAMES = 25
# Whisper's timestamp grid and short-word anomaly threshold, in ms.
_FRAME_MS = 20
_SHORT_MS = 133


def time_ranges(audio, seconds=270):
    """Place boundaries in local energy minima around 270 seconds apart."""
    import numpy as np

    start = 0
    while len(audio) - start > RATE * (seconds + 70):
        a, b = start + (seconds - 15) * RATE, start + (seconds + 15) * RATE
        step = RATE // 100
        window = samples(audio, a, b).reshape(-1, step)
        energy = np.mean(window**2, axis=1)
        # Choose a quiet 220 ms interval. In continuous speech, prefer the
        # shortest low-energy gap near the centre to avoid splitting syllables.
        score = np.convolve(energy, np.ones(22) / 22, mode="valid")
        score = score + np.abs(np.linspace(-1, 1, len(score))) * (1e-9 + score.min() * 0.15)
        end = a + (int(np.argmin(score)) + 11) * step
        yield start, end
        start = end
    if start < len(audio):
        yield start, len(audio)


def _timestamped(model, pcm, *, carry):
    segments, _ = model.transcribe(
        pcm,
        language="en",
        beam_size=5,
        temperature=0,
        word_timestamps=True,
        condition_on_previous_text=carry,
        vad_filter=False,
    )
    return segments


def _decode(model, pcm, a, b):
    return _words(_timestamped(model, pcm, carry=True), a, b)


def _words(segments, a, b, *, origin=None):
    lower, upper = round(a * 1000 / RATE), round(b * 1000 / RATE)
    offset = lower if origin is None else round(origin * 1000 / RATE)
    through = lower
    result = []
    for segment in segments:
        if segment.text.strip() and not segment.words:
            raise DubError("Whisper 没有为文本返回词级时间，请检查音频或提供英文字幕。")
        for word in segment.words or []:
            text = word.word.strip()
            if not text:
                continue
            start = max(lower, min(upper - 1, offset + round(word.start * 1000)))
            end = min(upper, max(start + 1, offset + round(word.end * 1000)))
            if result and (
                not re.search(r"\w", text)
                or (text.startswith(("-", ".")) and not word.word.startswith(" "))
            ):
                result[-1]["text"] += text
                result[-1]["end"] = max(result[-1]["end"], end)
            else:
                result.append(dict(text=text, start=start, end=end))
        # A single CPU window can span several minutes of speech. Signal
        # progress as Whisper yields it, without publishing a partial window.
        if result and result[-1]["end"] > through:
            through = result[-1]["end"]
            activity()
    return result


def _quiet_frames(rms, level):
    import numpy as np

    # Ignore isolated clicks, but not a run of active speech frames.
    quiet = rms < max(0.00025, min(0.007, level * 0.055))
    quiet = np.convolve(quiet.astype("int32"), np.ones(7, dtype="int32"), "same") >= 6
    return np.flatnonzero(np.diff(np.r_[0, quiet, 0])).reshape(-1, 2)


def trim_word_pauses(audio, words):
    """Recover a long silence attributed to a word before sentence grouping."""
    import numpy as np

    step = RATE // 100
    for word in words:
        if word["end"] - word["start"] < 850:
            continue
        a, b = word["start"] * 16, word["end"] * 16
        x = samples(audio, a, b)
        if len(x) < step * 80:
            continue
        rms = np.sqrt(np.mean(x[: len(x) // step * step].reshape(-1, step) ** 2, axis=1))
        level = float(
            max(np.percentile(rms[:45], 90), np.percentile(rms[-45:], 90), np.percentile(rms, 95))
        )
        if level < 0.001:
            continue
        onset = word["start"]
        for left, right in _quiet_frames(rms, level):
            if left <= 3 and right - left >= 50 and len(rms) - right >= 7:
                word["start"] = min(word["end"] - 1, word["start"] + int(right) * 10 - 50)
            elif left >= 10 and right - left >= 40:
                word["end"] = min(word["end"], onset + int(left) * 10 + 40)
                break


def _recover_pauses(audio, words):
    """Find a pause swallowed by the next word on an otherwise continuous clock."""
    import numpy as np

    step = RATE // 100
    for left, right in zip(words, words[1:]):
        origin = right["start"]
        if right["end"] - origin < 320 or not 0 <= origin - left["end"] <= 100:
            continue
        start = max(0, origin - 500)
        clip = samples(audio, start * 16, (min(right["end"], origin + 1350) + 500) * 16)
        rms = np.sqrt(np.mean(clip[: len(clip) // step * step].reshape(-1, step) ** 2, axis=1))
        if len(rms) < 32 or (level := np.percentile(rms, 95)) < 0.001:
            continue
        for i, j in _quiet_frames(rms, level):
            a, b = start + int(i) * 10, start + int(j) * 10
            if not (24 <= j - i and origin - 80 <= a <= origin + 350):
                continue
            if a < left["start"] + 50 or not origin < b <= right["end"] - 70:
                continue
            # Require 30 ms of activity on both sides, close to the gap.
            # A click or a breath well before the next word is insufficient.
            before = rms[max(0, i - 30) : i]
            after = rms[j : min(j + 30, (right["end"] - start) // 10)]
            if any(np.count_nonzero(side > level * 0.1) < 3 for side in (before, after)):
                continue
            left["end"], right["start"] = a + 40, b - 40
            right["inferred_pause"] = True
            break


def _windows(audio):
    """Cover every sample. Seek a 200 ms low-energy cut inside the model window."""
    import numpy as np

    step = RATE // 100
    start = 0
    while len(audio) - start > 29.7 * RATE:
        lo = start + 19 * RATE
        hi = min(start + 2920 * step, (len(audio) // step - 380) * step)
        scan = samples(audio, lo - 10 * step, hi + 9 * step)
        power = np.mean(scan.reshape(-1, step) ** 2, axis=1)
        energy = np.convolve(power, np.ones(20) / 20, mode="valid")
        # Prefer fuller windows only if the competing pauses are similarly quiet.
        energy += np.linspace(1, 0, len(energy)) * (np.percentile(energy, 10) + 1e-6) * 0.25
        cut = lo + int(np.argmin(energy)) * step
        yield start, cut
        start = cut
    if start < len(audio):
        yield start, len(audio)


def _width():
    if speech.device() != "cuda":
        return 1
    from .gpu import Gpu

    gpu = Gpu()
    try:
        # Full 30 s attention and beam five need more room than Mandarin checks.
        return max(1, min(8, ((gpu.free() or 0) - 2350) // 465))
    finally:
        gpu.close()


def _unreliable(segment):
    if not segment or not segment.words or not segment.text.strip():
        return True
    return (
        not segment.avg_logprob >= -1
        or not segment.no_speech_prob <= 0.6
        or not segment.compression_ratio <= 2.4
        or len(segment.tokens) >= 440
    )


def _uncertain(segment, data):
    """The batched decoder omits Whisper's fallback and no-speech checks."""
    import numpy as np

    if _unreliable(segment):
        return True
    # A fluent but prematurely terminated transcript may score highly. Find
    # sustained voiced energy left uncovered on either side of the words.
    frames = data[: len(data) // 160 * 160].reshape(-1, 160)
    if not len(frames):
        return True
    rms = np.sqrt(np.mean(frames**2, axis=1))
    active = rms > max(0.001, float(np.percentile(rms, 90)) * 0.15)
    first = round(segment.words[0].start * 100) - segment.seek
    last = round(segment.words[-1].end * 100) - segment.seek
    # A final word aligned against the cut (within one 20 ms model frame)
    # may have been completed by the decoder without acoustic support.
    if last + 2 >= len(frames):
        return True
    return bool(active[: max(0, first - 15)].sum() >= 25 or active[max(0, last + 15) :].sum() >= 25)


def _owned_words(words, data, origin, lo, hi):
    """Assign a straddling word to the side containing most of its signal.

    Whisper may attribute a preceding pause to a short word. Its time midpoint
    can then be in the other window, despite all speech following the cut.
    Never collapse repeated words based on spelling.
    """
    import numpy as np

    for word in words:
        a, b = word["start"], word["end"]
        if b <= lo or a >= hi:
            continue
        if a < lo or b > hi:
            left, right = max(0, a * 16 - origin), min(len(data), b * 16 - origin)
            # The absolute amplitude is less sensitive to clicks than power.
            mass = np.abs(data[left:right]).cumsum(dtype="float64")
            if len(mass) and mass[-1] > 0:
                center = origin + left + int(np.searchsorted(mass, mass[-1] / 2, side="right"))
            else:
                center = (a + b) * 8
            if not lo * 16 <= center < hi * 16:
                continue
            word = {**word, "start": max(lo, a), "end": min(hi, b)}
        yield word


def _unprompted(model, intervals, pcm):
    from faster_whisper import BatchedInferencePipeline

    origin = intervals[0][0]
    # The pinned frontend truncates seconds to integer samples. The quarter
    # sample protects an exact boundary from binary floating point roundoff.
    clips = [
        dict(start=(a - origin + 0.25) / RATE, end=(b - origin + 0.25) / RATE) for a, b in intervals
    ]
    segments, _ = BatchedInferencePipeline(model=model).transcribe(
        pcm,
        language="en",
        beam_size=5,
        temperature=0.0,
        word_timestamps=True,
        without_timestamps=True,
        vad_filter=False,
        clip_timestamps=clips,
        batch_size=len(clips),
    )
    by_seek = {}
    for segment in segments:
        by_seek.setdefault(segment.seek, []).append(segment)
    return by_seek


def _batch(model, audio, intervals, pcm):
    origin = intervals[0][0]
    by_seek = _unprompted(model, intervals, pcm)
    words, rescanned = [], []
    for a, b in intervals:
        seek = int((a - origin) / RATE * 100)
        candidates = by_seek.get(seek, [])
        segment = candidates[0] if len(candidates) == 1 else None
        if _uncertain(segment, pcm[a - origin : b - origin]):
            # Recover context across a quiet or truncated boundary, keeping
            # only the words belonging to this half-open window.
            left = max(0, a - 4 * RATE)
            right = min(len(audio), b + 4 * RATE)
            data = samples(audio, left, right)
            recovered = _decode(model, data, left, right)
            lo, hi = round(a * 1000 / RATE), round(b * 1000 / RATE)
            words.extend(_owned_words(recovered, data, left, lo, hi))
            rescanned.append([lo, hi])
        else:
            # The recognizer rounds seek down to a whole centisecond.
            words.extend(_words([segment], a, b, origin=a - seek * (RATE // 100)))
    return words, rescanned


def _gaps(audio, words):
    """Look for substantial speech inside an apparent pause, after trimming.

    A deletion can leave seconds of active speech aligned to one short word.
    A relative floor measured *outside* the hole rejects keyboard noise during
    a quiet demonstration. Use at most two small, disjoint decoding windows.
    """
    import numpy as np

    # Work backwards so inserting words never shifts an earlier boundary.
    for i in range(len(words) - 2, -1, -1):
        left, right = words[i : i + 2]
        a, b = left["end"] // 10, right["start"] // 10
        if not 100 <= b - a <= 1200:
            continue
        offset = max(0, a - 800)
        stop = min(len(audio) // 160, b + 800)
        x = samples(audio, offset * 160, stop * 160)
        power = np.mean(x.reshape(-1, 160) ** 2, axis=1)
        a, b = a - offset, b - offset
        around = np.r_[power[:a], power[b:]]
        if not len(around):
            continue
        floor = max(1e-6, float(np.percentile(around, 90)) * 0.15**2)
        active = power > floor
        if active[a + 10 : b - 10].sum() < 75:
            continue

        def cut(start, end):
            energy = np.convolve(power[start:end], np.ones(20) / 20, mode="valid")
            return start + 10 + int(np.argmin(energy))

        middle = cut(a + 10, b - 10)
        if i < 2 or i + 3 >= len(words) or active[middle - 10 : middle + 10].sum() >= 10:
            # No safe split or no context to check it against. Report only.
            yield i, [], active, offset
        else:
            start = 0 if a <= 620 else cut(0, a - 600)
            end = len(power) if b + 620 >= len(power) else cut(b + 600, len(power))
            bounds = [(offset + pos) * 160 for pos in (start, middle, end)]
            yield i, bounds, active, offset


def _word_key(word):
    # Case at a sentence start and terminal punctuation can change.
    # A sign, decimal point, apostrophe or token such as C++ cannot.
    text = word["text"].rstrip(".,;:!?").replace("’", "'")
    return text.lower() if len(text) > 1 and text.istitle() else text


def _anchor(words, idx, candidate):
    """Locate a unique pair of matching words on the same clock."""
    if idx < 0 or idx + 2 > len(words):
        return None
    matches = [
        n
        for n in range(len(candidate) - 1)
        if all(
            _word_key(u) and _word_key(u) == _word_key(v) and abs(u["end"] - v["end"]) <= 360
            for u, v in zip(words[idx : idx + 2], candidate[n : n + 2], strict=True)
        )
    ]
    return matches[0] if len(matches) == 1 else None


def _collapsed(words):
    """Consecutive lexical tokens assigned the same zero-length Whisper instant."""
    j = len(words)
    while j:
        i = j - 1
        t = words[i]["start"]
        if words[i]["end"] == t + 1:
            while i and words[i - 1]["start"] == t and words[i - 1]["end"] == t + 1:
                i -= 1
            if j - i >= 2:
                yield i, j
        # A cut may also remove the short onset just before this run.
        j = min(i, len(words))


def _repair_run(words, i, j, candidate, duration):
    """Accept only independently aligned original words. Never splice in a completion."""
    t = words[i]["start"]
    edge = j == len(words) and duration - t <= _FRAME_MS
    # At a hard cut the first guessed token can own a few frames before the
    # rest pile up at the last frame. Whisper flags words below 133 ms.
    if (
        edge
        and i
        and t - _SHORT_MS < words[i - 1]["start"] < t
        and words[i - 1]["end"] - words[i - 1]["start"] > 1
        and _word_key(words[i - 1]) == _word_key(words[i])
    ):
        i -= 1
    left = _anchor(words, i - 2, candidate)
    if left is None:
        return None
    if edge:
        # The two decodes can invent entirely different continuations. Keep
        # their common timed prefix. Never trim across the two-word anchor.
        keep = i
        for u, v in zip(words[i:], candidate[left + 2 :], strict=False):
            if _word_key(u) != _word_key(v) or v["end"] - v["start"] <= 1:
                break
            keep += 1
        if duration - min(words[i - 1]["end"], candidate[left + 1]["end"]) > _SHORT_MS + _FRAME_MS:
            return None
        if keep == j:
            return None
        del words[keep:]
        return j - keep

    # The first real word after the run may start at that same instant.
    # Include it for alignment, but never drop or rewrite it.
    stop = j + int(j < len(words) and words[j]["start"] == t)
    right = _anchor(words, stop, candidate)
    if right is None or right <= left + 2:
        return None
    block = candidate[left + 2 : right]
    first = stop - len(block)
    if first < i or first >= j:
        return None
    a, b = words[i - 1]["end"], words[stop]["start"]
    restored = []
    for old, new in zip(words[first:stop], block, strict=True):
        if not _word_key(old) or _word_key(old) != _word_key(new):
            return None
        start, end = max(a, new["start"]), min(b, new["end"])
        if start - new["start"] > _FRAME_MS or new["end"] - end > _FRAME_MS or end - start <= 1:
            return None
        restored.append(dict(text=old["text"], start=start, end=end))
        a = end
    words[i:stop] = restored
    return first - i


def _insert_words(words, i, candidate, active, offset):
    """Require two unique timed anchors and retain every existing spoken token."""
    # The two words touching the gap may themselves have been misaligned.
    lo, hi = _anchor(words, i - 2, candidate), _anchor(words, i + 2, candidate)
    if lo is None or hi is None or hi <= lo + 4:
        return 0
    block = candidate[lo + 2 : hi]
    a, b = words[i - 1]["end"], words[i + 2]["start"]
    if block[0]["start"] < a or block[-1]["end"] > b:
        return 0
    old = words[i : i + 2]
    tokens = iter(map(_word_key, block))
    if not all(_word_key(w) in tokens for w in old):
        return 0
    if a // 10 < offset or b // 10 > offset + len(active):
        return 0
    covered = active.copy()
    end = a
    for w in block:
        u, v = w["start"] // 10 - offset, w["end"] // 10 - offset
        if w["start"] < end or not (0 <= u < v <= len(covered)) or active[u:v].sum() < 3:
            return 0
        covered[u:v] = False
        end = w["end"]
    if covered[a // 10 - offset : b // 10 - offset].sum() >= _MISSED_FRAMES:
        return 0
    words[i : i + 2] = block
    return len(block) - 2


def _rescan_words(model, audio, data, a, b):
    parts = list(_timestamped(model, data, carry=False))
    if not parts or any(_unreliable(p) for p in parts):
        return []
    words = _words(parts, a, b)
    trim_word_pauses(audio, words)
    return words


def _recover_gap(model, audio, words, i, bounds, active, offset):
    """Decode each side separately, without the possibly faulty prior text."""
    candidate = []
    split = bounds[1] // (RATE // 100) - offset
    for a, b in zip(bounds, bounds[1:]):
        data = samples(audio, a, b)
        parts = _unprompted(model, [(a, b)], data).get(0, [])
        if len(parts) != 1 or _unreliable(parts[0]):
            return 0
        side = _words(parts, a, b)
        if not side:
            return 0
        trim_word_pauses(audio, side)
        # A fluent transcription without timestamp tokens can silently
        # drop speech next to the split, even at high decoder confidence.
        # Retry just that side, with timestamps and no preceding prompt.
        if b == bounds[1]:
            edge = max(words[i - 1]["end"], side[-1]["end"]) // 10 - offset
            missing = active[max(0, edge) : split]
        else:
            edge = min(words[i + 2]["start"], side[0]["start"]) // 10 - offset
            missing = active[split : max(split, edge)]
        if missing.sum() >= _MISSED_FRAMES:
            side = _rescan_words(model, audio, data, a, b)
            if not side:
                return 0
        candidate.extend(side)
    return _insert_words(words, i, candidate, active, offset)


def _recognize(job, key, stats=None):
    import soundfile as sf
    import numpy as np

    folder = job.cache_dir("asr")
    words, model, count = [], None, 0
    load_seconds = decode_seconds = 0.0
    rescanned = []
    gaps = []
    checks = []

    def decoder():
        nonlocal model, load_seconds
        if model is None:
            start = time.monotonic()
            model = speech.model()
            load_seconds = time.monotonic() - start
        return model

    with sf.SoundFile(job.asr_wav) as audio:
        if audio.samplerate != RATE or audio.channels != 1:
            raise DubError("识别音轨格式应为单声道 16 kHz。")
        width = _width() if len(audio) > 30 * RATE else 1
        intervals = list(_windows(audio) if width > 1 else time_ranges(audio))
        for idx in range(0, len(intervals), width):
            group = intervals[idx : idx + width]
            a, b = group[0][0], group[-1][1]
            tag = folder / f"{idx // width:04d}.json"
            info = read(tag, {})
            cut = digest(key, group, width, speech.device())
            chunk, review = info.get("words"), info.get("rescanned")
            if (
                not isinstance(chunk, list)
                or not isinstance(review, list)
                or info.get("digest") != digest(cut, chunk, review)
            ):
                part = samples(audio, a, b)
                chunk, review = [], []
                if max(np.max(part, initial=0), -np.min(part, initial=0)) > 0.0004:
                    engine = decoder()
                    start = time.monotonic()
                    if width == 1:
                        chunk = _decode(engine, part, a, b)
                    else:
                        chunk, review = _batch(engine, audio, group, part)
                    decode_seconds += time.monotonic() - start
                del part
                write(tag, dict(digest=digest(cut, chunk, review), words=chunk, rescanned=review))
                count += 1
            words.extend(chunk)
            rescanned.extend(review)
            progress("识别窗", min(idx + width, len(intervals)), len(intervals))
        trim_word_pauses(audio, words)
        duration = round(len(audio) * 1000 / RATE)
        # Read right to left as for gaps. Reuse a nearby context for dense
        # bursts so a pathological transcript cannot trigger a decode per word.
        candidate, reuse_from = [], duration + 1
        for i, j in _collapsed(words):
            t = words[i]["start"]
            removed = None
            if i >= 2:
                if t < reuse_from:
                    a, b = max(0, t - 5500) * 16, min(len(audio), (t + 5500) * 16)
                    engine = decoder()
                    start = time.monotonic()
                    candidate = _rescan_words(engine, audio, samples(audio, a, b), a, b)
                    decode_seconds += time.monotonic() - start
                    reuse_from = 0 if not a else a // 16 + 2000
                removed = _repair_run(words, i, j, candidate, duration)
            checks.append(
                dict(
                    at_ms=t,
                    interval_ms=[max(0, t - 600), min(duration, t + 600)],
                    collapsed=j - i,
                    removed=removed,
                )
            )
        for i, bounds, active, offset in _gaps(audio, words):
            region = [words[i]["end"], words[i + 1]["start"]]
            added = 0
            if bounds:
                engine = decoder()
                start = time.monotonic()
                added = _recover_gap(engine, audio, words, i, bounds, active, offset)
                decode_seconds += time.monotonic() - start
            split = bounds[1] // 16 if bounds else None
            gaps.append(dict(interval_ms=region, split_ms=split, added=added))
        _recover_pauses(audio, words)
    if stats is not None:
        stats.update(
            batch_size=width,
            windows=len(intervals),
            rescanned_ms=rescanned,
            speech_gaps=list(reversed(gaps)),
            word_checks=list(reversed(checks)),
            load_seconds=round(load_seconds, 3),
            decode_seconds=round(decode_seconds, 3),
        )
    return words, count


def _quiet(audio, cue):
    """Only trigger local verification on sustained absence of speech."""
    import numpy as np

    if cue.length < 500:
        return False
    count = 0
    start, end = cue.start * 16, cue.end * 16
    while start < end:
        stop = min(start + RATE * 4, end)
        block = samples(audio, start, stop)
        frames = block[: len(block) // 320 * 320].reshape(-1, 320)
        count += int(np.count_nonzero(np.mean(frames**2, axis=1) > 1e-6))
        if count >= 4:
            return False
        start = stop
    return True


def _matched_times(cues, words, lower, upper, *, labels=None):
    """Move only a complete, unique transcript match, never just equal cue counts."""

    def tokens(text):
        return re.findall("[a-z0-9]+", text.lower().replace("’", "").replace("'", ""))

    lines = [tokens(c.text) for c in dialogue(cues, turns(cues) if labels is None else labels)]
    wanted = [token for line in lines for token in line]
    if len(wanted) < 4 or not all(lines):
        return None
    heard = [(t, word) for word in words for t in tokens(word["text"])]
    text = [t for t, _ in heard]
    matches = [n for n in range(len(text) - len(wanted) + 1) if text[n : n + len(wanted)] == wanted]
    if len(matches) != 1:
        return None
    pos = matches[0]
    anchors = []
    for line in lines:
        first = heard[pos][1]
        pos += len(line)
        last = heard[pos - 1][1]
        anchors.append((first["start"], last["end"]))
    result = []
    for i, (cue, (a, b)) in enumerate(zip(cues, anchors, strict=True)):
        start = max(lower, a - 40)
        end = min(upper, b + 95, anchors[i + 1][0] - 40 if i + 1 < len(cues) else upper)
        if end - start < 150 or start > a or end < b - 40:
            return None
        result.append(Cue(start, end, cue.text))
    return result


def _check_track(job, rows):
    """Verify suspicious timestamps against unprompted local speech only."""
    import soundfile as sf

    model = None
    evidence = []
    cues = [Cue(**r) for r in rows]
    labels = turns(cues)
    with sf.SoundFile(job.asr_wav) as audio:
        missing = [i for i, c in enumerate(cues) if _quiet(audio, c)]
        regions = []
        for index in missing:
            left, right = index, index + 1
            if left and cues[left].start - cues[left - 1].end <= 1000:
                left -= 1
            if right < len(cues) and cues[right].start - cues[index].end <= 1000:
                right += 1
            if regions and left < regions[-1][1]:
                regions[-1] = (regions[-1][0], right)
            else:
                regions.append((left, right))
        quiet = set(missing)
        for left, right in regions:
            block = cues[left:right]
            fixed = None
            if not quiet.issuperset(range(left, right)) and block[-1].end - block[0].start <= 45000:
                start = max(0, block[0].start - 900) * 16
                stop = min(job.duration, block[-1].end + 900) * 16
                if model is None:
                    model = speech.model()
                heard = _decode(model, samples(audio, start, stop), start, stop)
                trim_word_pauses(audio, heard)
                fixed = _matched_times(
                    block,
                    heard,
                    cues[left - 1].end if left else 0,
                    cues[right].start if right < len(cues) else job.duration,
                    labels={i - left: labels[i] for i in range(left, right) if i in labels},
                )
                if fixed and not any(_quiet(audio, item) for item in fixed):
                    cues[left:right] = fixed
                else:
                    fixed = None
            for i in range(left, right):
                if not fixed and i not in quiet:
                    continue
                evidence.append(
                    dict(
                        index=i + 1,
                        before_ms=[rows[i]["start"], rows[i]["end"]],
                        after_ms=[cues[i].start, cues[i].end] if fixed else None,
                    )
                )
    # Keep each timing diagnostic attached to its exact source caption.
    # A voiced neighbour must not hide a caption placed over silence.
    joined = join_phrases(cues, isolated=(record["index"] - 1 for record in evidence))
    return [c.json() for c in joined], evidence


def _import(job, tag, old, supplied):
    previous = old.get("imported", old.get("original"))
    # Importing a revised Chinese script by itself does not turn an
    # already grouped English track back into a raw pair of subtitles.
    paired = bool(old.get("paired") or (job.cfg.get("english") and job.cfg.get("chinese")))
    speech_id = read(job.cache / "separate.json", {}).get("speech16")
    key = digest("caption-spans-v2", speech_id, supplied, paired)
    if not paired and (labels := turns([Cue(**r) for r in supplied])):
        key = digest(key, labels)
    baseline, evidence = old.get("imported"), old.get("timing")
    cached = baseline and old.get("clock") == digest(key, baseline, evidence)
    if not cached:
        if paired:
            baseline, evidence = supplied, []
        else:
            checked_audio(job.asr_wav, speech_id)
            baseline, evidence = _check_track(job, supplied)
    if (
        previous != baseline
        and old.get("submitted") == supplied
        and old.get("paired") == paired
        and job.en.exists()
        and [c.json() for c in read_srt(job.en, job.duration)] != previous
    ):
        # A new grouping of unchanged captions is not an external edit.
        # Keep the working copy, using the new grouping as the next baseline.
        previous = baseline
    cues = accept_track(job, job.en, baseline, previous)
    write(
        tag,
        dict(
            backend="subtitles",
            submitted=supplied,
            paired=paired,
            imported=baseline,
            original=old.get("original", baseline),
            words=[],
            clock=digest(key, baseline, evidence),
            timing=evidence,
        ),
    )
    if [c.json() for c in cues] != baseline:
        evidence = []
    moved = sum(e["after_ms"] is not None for e in evidence)
    detail = f"，校时 {moved} 条，时间待核对 {len(evidence) - moved} 条" if evidence else ""
    return dict(
        summary=f"导入英文字幕 {len(cues)} 条，跳过全片识别{detail}",
        total=len(cues),
        generated=0,
        cached=bool(cached),
        timing=evidence,
    )


def asr(job: Job):
    tag = job.asr
    old = read(tag, {})
    if supplied := job.cfg.get("english") or old.get("submitted"):
        return _import(job, tag, old, supplied)
    speech_id = read(job.cache / "separate.json", {}).get("speech16")
    raw = digest(VERSION, speech_id)
    key = digest(raw, "speech-coverage-v7")
    stats = {}
    if old.get("key") == key and old.get("words") and job.en.exists():
        cues = read_srt(job.en, job.duration)
        gaps = old.get("speech_gaps", [])
        checks = old.get("word_checks", [])
        if (gaps or checks) and digest([c.json() for c in cues], gaps, checks) != old.get(
            "coverage"
        ):
            gaps, checks = [], []
        return dict(
            summary=f"已复用英文字幕 {len(cues)} 条",
            cached=True,
            total=len(cues),
            speech_gaps=gaps,
            word_checks=checks,
        )
    if old.get("key") == key and old.get("words"):
        words, count = old["words"], 0
        stats["speech_gaps"] = old.get("speech_gaps", [])
        stats["word_checks"] = old.get("word_checks", [])
    else:
        checked_audio(job.asr_wav, speech_id)
        words, count = _recognize(job, raw, stats)
    # The recognition baseline also anchors the reference voice and import
    # conflicts. Repartitioning cannot change it underneath a retained script.
    existing = job.en.exists()
    original = old.get("original") if existing else None
    cues = sentences(words, job.duration)
    baseline = [c.json() for c in cues]
    gaps = stats.get("speech_gaps", [])
    checks = stats.get("word_checks", [])
    write(
        tag,
        {
            "key": key,
            "words": words,
            "speech_gaps": gaps,
            "word_checks": checks,
            "coverage": digest(baseline, gaps, checks) if gaps or checks else None,
            "backend": speech.device() if count or gaps or checks else old.get("backend"),
            "original": original or baseline,
        },
    )
    if not existing:
        job.save_user_file(job.en, srt(cues))
    else:
        retained = read_srt(job.en, job.duration)
        if cues != retained:
            # Do not claim an insertion in a protected working transcript.
            stats["speech_gaps"] = []
            stats["word_checks"] = []
        cues = retained
    return dict(
        summary=f"{len(words)} 词，{len(cues)} 条字幕，新识别 {count} 块",
        words=len(words),
        total=len(cues),
        generated=count,
        **stats,
        cached=count == 0 and not stats.get("decode_seconds"),
    )
