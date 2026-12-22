"""Pick a stable, clean English reference, independent of editable subtitles."""

from __future__ import annotations

import re
from pathlib import Path

from .common import Job, SR, DubError, atomic, digest, ff, read, record, sha, valid, write
from .subtitles import Cue


def _pick(job, cues):
    import numpy as np
    import soundfile as sf

    candidates = []
    with sf.SoundFile(job.voice) as audio:
        rate = audio.samplerate
        for i, c in enumerate(cues):
            for j in range(i, min(i + 4, len(cues))):
                last = cues[j]
                length = last.end - c.start
                if j > i and (last.start - cues[j - 1].end > 550 or length > 8500):
                    break
                if length < 2800 or length > 9700:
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
                    - abs(length - 5800) / 1700
                    - abs(len(text.split()) * 1000 / length - 2.75) * 0.65
                    + 0.7 * bool(re.search(r"[.?!][\"']?$", last.text))
                    + 0.45 * bool(re.match(r"[A-Z]", c.text))
                    - 50 * np.mean(np.abs(x) > 0.99)
                    - 0.35 * bool(re.search(r"[\d_]", text))
                )
                candidates.append((score, c.start, last.end, text))
    if candidates:
        return max(candidates)[1:]
    if not cues:
        raise DubError("未找到参考人声，请检查音轨。")
    c = max(cues, key=lambda x: x.length)
    return max(0, c.start - 100), min(job.duration, c.end + 120), c.text


def reference(job: Job):
    tag = job.cache / "reference.json"
    custom = job.cfg["reference"]
    old = read(tag, {})
    if custom:
        src = Path(custom)
        key = digest("external-v1", sha(src), job.cfg["reference_text"])
    else:
        src = job.voice
        key = digest(
            "pick-v2",
            read(job.cache / "separate.json")["voice"],
            read(job.cache / "asr.json")["original"],
        )
    if old.get("key") == key and valid(job.reference, old.get("file")):
        return dict(summary="已复用参考音频", cached=True, reference=old)
    import numpy as np
    import soundfile as sf

    if custom:
        start, end, text = 0, 12000, job.cfg["reference_text"] or ""
    else:
        cues = [Cue(**x) for x in read(job.cache / "asr.json")["original"]]
        start, end, text = _pick(job, cues)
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
        SR,
        "-af",
        "highpass=f=65",
        "-f",
        "f32le",
        "pipe:1",
    )
    x = np.frombuffer(pcm, dtype="<f4")
    peak = float(np.abs(x).max(initial=0))
    if len(x) < 0.6 * SR or not 0.0005 < peak < float("inf"):
        raise DubError("参考声音为空或太短，建议用 --reference 指定 4 至 8 秒有效人声。")
    with atomic(job.reference) as tmp:
        sf.write(tmp, x * (0.8 / peak), SR, subtype="PCM_16")
    info = dict(
        key=key,
        file=record(job.reference),
        text=text,
        external=bool(custom),
        start=start,
        end=start + round(len(x) * 1000 / SR),
    )
    write(tag, info)
    return dict(
        cached=False,
        reference=info,
        summary=f"参考片段 {info['start'] / 1000:.2f}–{info['end'] / 1000:.2f} 秒",
    )
