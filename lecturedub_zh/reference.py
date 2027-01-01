"""Pick a stable, clean English reference, independent of editable subtitles."""

from __future__ import annotations

import re
from pathlib import Path

from .common import (
    Job,
    DubError,
    atomic,
    checked_audio,
    digest,
    ff,
    file_identity,
    read,
    record,
    samples,
    sha,
    valid,
    write,
)
from .subtitles import Cue, dialogue, turns


RATE = 16000


def median_pitch(x, sr):
    """Pitch of voiced frames from window-corrected autocorrelation."""
    import numpy as np

    x = np.asarray(x, dtype=np.float32)
    size, step = sr // 20, sr // 50
    if len(x) < size * 4:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(x, size)[::step]
    frames = frames[:: max(1, len(frames) // 500)]
    rms = np.sqrt((frames**2).mean(1))
    frames = frames[rms > max(0.001, 0.09 * np.percentile(rms, 92))]
    if len(frames) < 8:
        return None
    window = np.hanning(size).astype("float32")
    values = (frames - frames.mean(axis=1, keepdims=True)) * window
    span = 2 * size
    ac = np.fft.irfft(abs(np.fft.rfft(values, n=span)) ** 2, n=span)
    a, b = int(sr / 400), int(sr / 62)
    weights = np.correlate(window, window, mode="full")[size - 1 : size + b]
    ac = ac[:, : b + 1] * (weights[0] / weights[None, :]) / (ac[:, :1] + 1e-8)
    peaks = (ac[:, 1:b] > ac[:, : b - 1]) & (ac[:, 1:b] >= ac[:, 2:])
    ac = np.where(peaks[:, a - 1 :], ac[:, a:b], 0)
    candidates = ac >= np.maximum(0.48, ac.max(axis=1, keepdims=True) * 0.88)
    lags = candidates.argmax(axis=1)[candidates.any(axis=1)] + a
    if len(lags) < 8:
        return None
    return round(float(np.median(sr / lags)), 1)


def _windows(candidates):
    """Sample clear speech across the lecture, with no repeated audio."""
    left = min(c[1] for c in candidates)
    span = max(c[2] for c in candidates) - left
    windows = []
    bins = set()
    for candidate in sorted(candidates, reverse=True):
        _, start, end, _ = candidate
        band = 11 * (start + end - 2 * left) // (2 * span)
        if band in bins or any(a < end and start < b for _, a, b, _ in windows):
            continue
        bins.add(band)
        windows.append(candidate)
        if len(windows) == 11:
            break
    return windows


def _representative(vectors):
    """Override acoustic rank only for a clear outlier relative to this recording."""
    import numpy as np

    # One minus cosine is half the squared distance between unit vectors.
    # A median across windows tolerates isolated questions and short cameos.
    x = np.stack(vectors)
    distances = np.median(np.maximum(0, 1 - x @ x.T), axis=1)
    typical = np.median(distances)
    if distances[0] <= 3 * typical:
        return 0
    return int(np.flatnonzero(distances <= typical)[0])


def _pick(job, cues, speech16, labels):
    import numpy as np
    import soundfile as sf

    cues = dialogue(cues, labels)
    candidates = []
    with sf.SoundFile(job.voice) as audio:
        rate = audio.samplerate
        for i, c in enumerate(cues):
            for j in range(i, min(i + 4, len(cues))):
                last = cues[j]
                length = last.end - c.start
                if j > i and (j in labels or last.start - cues[j - 1].end > 550 or length > 9000):
                    break
                if length < 2900 or length > 9000:
                    continue
                text = " ".join(v.text for v in cues[i : j + 1])
                a, b = round(rate * c.start / 1000), round(rate * last.end / 1000)
                audio.seek(a)
                x = audio.read(b - a, dtype="float32")
                step = rate // 50
                frames = x[: len(x) // step * step].reshape(-1, step)
                if not len(frames):
                    continue
                rms = np.sqrt(np.mean(frames**2, axis=1))
                level = np.percentile(rms, 88)
                if level < 0.002:
                    continue
                active = np.mean(rms > 0.087 * level)
                # Prefer complete sentences with moderate pace, steady energy
                # and little clipping. Score uses only the source audio.
                score = (
                    4 * active
                    - abs(length - 6400) / 2100
                    - abs(len(text.split()) * 1000 / length - 2.75) * 0.65
                    + 0.7 * bool(re.search(r"[.?!][\"']?$", last.text))
                    + 0.45 * bool(re.match(r"[A-Z]", c.text))
                    - 50 * np.mean(np.abs(x) > 0.99)
                    - 0.35 * bool(re.search(r"[\d_]", text))
                )
                # A single abrupt click in a reference may be copied into every utterance.
                # Down-rank short, isolated bursts of high-frequency energy.
                hop = rate // 500
                dx = np.diff(x, n=2)
                hi = np.sqrt(np.mean(dx[: len(dx) // hop * hop].reshape(-1, hop) ** 2, axis=1))
                q = np.percentile(hi, 95)
                gain = float(np.max(hi) / max(0.015, q))
                score -= min(1.5, max(0.0, gain - 4) * 0.16)
                candidates.append((score, c.start, last.end, text))
    if candidates:
        windows = _windows(candidates)
        choice = 0
        review = {}
        if len(windows) >= 5:
            from .speech_backend import speaker_encoder

            with sf.SoundFile(checked_audio(job.asr_wav, speech16)) as audio:
                if audio.samplerate != RATE or audio.channels != 1:
                    raise DubError("识别音轨格式应为单声道 16 kHz。")
                embed = speaker_encoder()
                choice = _representative(
                    [embed(samples(audio, a * 16, b * 16)) for _, a, b, _ in windows]
                )
            review = dict(speaker_windows=len(windows), reselected=bool(choice))
        _, start, end, text = windows[choice]
        return start, end, text, review
    if not cues:
        raise DubError("未找到参考人声，请检查音轨。")
    c = max(cues, key=lambda x: x.length)
    start = max(0, c.start - 100)
    return start, min(job.duration, c.end + 120, start + 9000), c.text, {}


def reference_samples(src, start, end):
    import numpy as np

    pcm = ff(
        "-protocol_whitelist",
        "file,pipe",
        "-ss",
        start / 1000,
        "-i",
        src,
        "-t",
        (end - start) / 1000,
        "-vn",
        "-ac",
        1,
        "-ar",
        RATE,
        "-af",
        f"highpass=f=65,aresample={RATE}:resampler=soxr:precision=24",
        "-f",
        "f32le",
        "pipe:1",
    )
    x = np.frombuffer(pcm, dtype="<f4")
    peak = float(np.abs(x).max(initial=0))
    if len(x) < 0.6 * RATE or not 0.0005 < peak < float("inf"):
        raise DubError("参考声音为空或太短，建议用 --reference 指定 4 至 8 秒有效人声。")
    return x * (0.8 / peak)


def reference(job: Job):
    tag = job.cache / "reference.json"
    custom = job.cfg["reference"]
    old = read(tag, {})
    proposal = old.pop("proposal", {})
    if not isinstance(proposal, dict):
        proposal = {}
    if custom:
        src = Path(custom)
        before = file_identity(src)
        key = digest("external-16k-soxr", sha(src))
    else:
        src = job.voice
        stems = read(job.cache / "separate.json", {})
        voice, speech16 = stems.get("voice"), stems.get("speech16")
        original = read(job.asr)["original"]
        cues = [Cue(**x) for x in original]
        labels = turns(cues)
        key = digest("select-vocal-campplus-53cab20b-v3", voice, speech16, original)
        if labels:
            key = digest(key, labels)
    if old.get("key") == key and valid(job.reference, old.get("file")):
        return dict(summary="已复用参考音频", cached=True, reference=old)
    import soundfile as sf

    reused = False
    if custom:
        window = dict(start=0, end=9000, text="", external=True)
    else:
        checked_audio(src, voice)
        window = proposal.get("window")
        reused = isinstance(window, dict) and proposal.get("digest") == digest(key, window)
        if not reused:
            start, end, text, review = _pick(job, cues, speech16, labels)
            window = dict(start=start, end=end, text=text, external=False, **review)
    if job.cfg.get("stop_after") == "translate":
        # A silent source with supplied captions can still be translated.
        # Preserve the last WAV receipt until a new WAV actually exists.
        if not custom and not reused:
            write(tag, dict(old, proposal=dict(window=window, digest=digest(key, window))))
        return dict(
            summary="已确定参考区间，暂不提取音色",
            cached=reused,
            reference=window,
        )
    x = reference_samples(src, window["start"], window["end"])
    with atomic(job.reference) as tmp:
        sf.write(tmp, x, RATE, subtype="PCM_16")
        if custom and (
            file_identity(src) != before or digest("external-16k-soxr", sha(src)) != key
        ):
            raise DubError("提取期间参考音频发生变化，请确认文件后重试。", kind="conflict")
    info = dict(
        window,
        key=key,
        file=record(job.reference),
        end=window["start"] + round(len(x) * 1000 / RATE),
    )
    write(tag, info)
    return dict(
        cached=False,
        reference=info,
        summary=f"参考片段 {info['start'] / 1000:.2f}–{info['end'] / 1000:.2f} 秒",
    )
