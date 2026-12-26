"""Offline faster-whisper, with fixed English decoding and word timestamps."""

from __future__ import annotations

import re

from .common import Job, DubError, digest, progress, read, samples, write
from . import speech_backend as speech
from .subtitles import read_srt, sentences, srt

RATE = 16000
VERSION = "large-v2-17a1b1d4-int8-timing-v2"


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


def _decode(model, pcm, a, b):
    segments, _ = model.transcribe(
        pcm,
        language="en",
        beam_size=5,
        temperature=0,
        word_timestamps=True,
        condition_on_previous_text=True,
        vad_filter=False,
    )
    lower, upper = round(a * 1000 / RATE), round(b * 1000 / RATE)
    result = []
    for segment in segments:
        if segment.text.strip() and not segment.words:
            raise DubError("Whisper 没有为文本返回词级时间，请检查音频或提供英文字幕。")
        for word in segment.words or []:
            text = word.word.strip()
            if not text:
                continue
            start = max(lower, min(upper - 1, lower + round(word.start * 1000)))
            end = min(upper, max(start + 1, lower + round(word.end * 1000)))
            if result and (
                not re.search(r"\w", text)
                or (text.startswith(("-", ".")) and not word.word.startswith(" "))
            ):
                result[-1]["text"] += text
                result[-1]["end"] = max(result[-1]["end"], end)
            else:
                result.append(dict(text=text, start=start, end=end))
    return result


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
        quiet = rms < max(0.00025, min(0.007, level * 0.055))
        # Ignore very short clicks during a demonstration pause.
        quiet = np.convolve(quiet.astype("int32"), np.ones(7, dtype="int32"), "same") >= 6
        spans = np.flatnonzero(np.diff(np.r_[0, quiet, 0])).reshape(-1, 2)
        onset = word["start"]
        for left, right in spans:
            if left <= 3 and right - left >= 50 and len(rms) - right >= 7:
                word["start"] = min(word["end"] - 1, word["start"] + int(right) * 10 - 50)
            elif left >= 10 and right - left >= 40:
                word["end"] = min(word["end"], onset + int(left) * 10 + 40)
                break


def _recognize(job, key):
    import soundfile as sf
    import numpy as np

    folder = job.cache_dir("asr")
    words, model, count = [], None, 0
    with sf.SoundFile(job.asr_wav) as audio:
        if audio.samplerate != RATE or audio.channels != 1:
            raise DubError("识别音轨格式应为单声道 16 kHz。")
        intervals = list(time_ranges(audio))
        for idx, (a, b) in enumerate(intervals):
            tag = folder / f"{idx:04d}.json"
            info = read(tag, {})
            cut = digest(key, int(a), int(b), speech.device())
            chunk = info.get("words") if isinstance(info, dict) else None
            if not isinstance(chunk, list) or info.get("digest") != digest(cut, chunk):
                part = samples(audio, a, b)
                chunk = []
                if max(np.max(part, initial=0), -np.min(part, initial=0)) > 0.0004:
                    if model is None:
                        model = speech.model()
                    chunk = _decode(model, part, a, b)
                del part
                write(tag, {"digest": digest(cut, chunk), "words": chunk})
                count += 1
            words.extend(chunk)
            progress("识别块", idx + 1, len(intervals))
        trim_word_pauses(audio, words)
    return words, count


def asr(job: Job):
    from .subtitles import accept_track

    tag = job.cache / "asr.json"
    old = read(tag, {})
    if supplied := job.cfg.get("english") or old.get("imported"):
        previous = old.get("imported", old.get("original"))
        cues = accept_track(job, job.en, supplied, previous)
        # Keep the selection transcript frozen. Text edits must not change the voice.
        write(
            tag,
            dict(
                backend="subtitles",
                imported=supplied,
                original=old.get("original", supplied),
                words=[],
            ),
        )
        return dict(
            summary=f"使用本地英文字幕 {len(cues)} 条，跳过识别",
            total=len(cues),
            generated=0,
            cached=previous == supplied,
        )
    raw = digest(VERSION, read(job.cache / "separate.json")["speech16"])
    key = digest(raw, "pause-aware-segmentation-v2")
    if old.get("key") == key and old.get("words") and job.en.exists():
        cues = read_srt(job.en, job.duration)
        return dict(summary=f"已复用英文字幕 {len(cues)} 条", cached=True, total=len(cues))
    if old.get("key") == key and old.get("words"):
        words, count = old["words"], 0
    else:
        words, count = _recognize(job, raw)
    cues = sentences(words, job.duration)
    data = srt(cues)
    write(
        tag,
        {
            "key": key,
            "words": words,
            "backend": speech.device() if count else old.get("backend"),
            "original": [c.json() for c in cues],
        },
    )
    if not job.en.exists():
        job.save_user_file(job.en, data)
    else:
        cues = read_srt(job.en, job.duration)
    return dict(
        summary=f"{len(words)} 词，{len(cues)} 条字幕，新识别 {count} 块",
        words=len(words),
        total=len(cues),
        generated=count,
        cached=False,
    )
