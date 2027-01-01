"""Persistent synthesis session within one process. Each completed line is atomic."""

from __future__ import annotations

import hashlib
import io
import math
import re
import time

from .common import (
    SR,
    DubError,
    Job,
    atomic,
    checked_audio,
    digest,
    progress,
    read,
    record,
    valid,
    write,
)
from .language import read_overrides, spoken
from .subtitles import read_srt
from .translate import units
from .voxcpm import VoxCPM

VERSION = "voxcpm2-8df1faf2-audio099-cn48-enc-patches-v2"


def pieces(text, limit=42):
    """Bound codec memory for long user-edited lines without dropping text."""
    while units(text) > limit or len(text) > 125:
        cap = min(len(text), 125)
        while cap > 1 and units(text[:cap]) > limit:
            cap -= 1
        split = max(
            (
                m.end()
                for m in re.finditer(r"[。！？；，、,.!?:：\s]", text[:cap])
                if m.end() >= cap * 0.5
            ),
            default=cap,
        )
        a, text = text[:split].strip(), text[split:].strip()
        if units(a):
            yield a
    if units(text):
        yield text


def make_plan(job):
    identity = read(job.cache / "reference.json")["file"]["sha256"]
    cues = read_srt(job.zh, job.duration)
    rows = []
    overrides = read_overrides(job)
    for idx, cue in enumerate(cues):
        line = overrides.get(cue) or spoken(cue.text, job.cfg.get("readings"))
        if not units(line):
            raise DubError(f"字幕第 {idx + 1} 条没有可朗读的中英文或数字。")
        key = digest(VERSION, identity, line)
        if job.cfg.get("engine_device") == "cpu":
            key = digest(key, "cpu")
        row = dict(index=idx + 1, **cue.json(), spoken=line, key=key, take=0)
        if cue in overrides:
            row["custom_reading"] = True
        rows.append(row)
    return rows


def wav(job, item):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item["key"]):
        raise DubError("无效的配音缓存键，请重新运行。", kind="cache")
    return job.cache / "tts" / (item["key"] + ".wav")


def recording(path, expected):
    """Decode the exact verified bytes of one take, never a whole lecture."""
    if valid(path, expected, full=False):
        with path.open("rb") as stream:
            data = stream.read(expected["bytes"] + 1)
        if len(data) == expected["bytes"] and hashlib.sha256(data).hexdigest() == expected.get(
            "sha256"
        ):
            return io.BytesIO(data)
    raise DubError(f"录音 {path.name} 在读取前已改变，请重新生成。", kind="cache")


def _abrupt(pcm):
    """A take should have a quiet margin beyond both ends of the speech."""
    import numpy as np

    step = SR // 100
    power = np.square(np.frombuffer(pcm, dtype="<i2"), dtype=np.float32)
    if len(power) < 4 * step:
        return True
    peak = power[: len(power) // step * step].reshape(-1, step).mean(axis=1).max()
    # Trim normally keeps 42 ms below -33 dB. A loud final vowel may be
    # truncated despite a perfect ASR transcript. Allow ample room for fades.
    edge = max(power[: 2 * step].mean(), power[-2 * step :].mean())
    return bool(edge > peak * 0.01)


def load_take(job, item) -> tuple[dict, bytes] | None:
    """Return the verified metadata and PCM16 bytes of just this take."""
    import wave

    path = wav(job, item)
    old = read(path.with_suffix(".json"), {})
    if not (
        old.get("key") == item["key"]
        and old.get("spoken") == item["spoken"]
        and old.get("delivery") == item.get("delivery")
        and type(old.get("take")) is int
        and old["take"] == item["take"]
        and type(old.get("limit")) is bool
        and type(old.get("ms")) is int
        and old["ms"] > 0
    ):
        return None
    try:
        with wave.open(recording(path, old.get("audio")), "rb") as audio:
            n = audio.getnframes()
            if (
                audio.getnchannels() == 1
                and audio.getsampwidth() == 2
                and audio.getframerate() == SR
                and old["ms"] == round(n * 1000 / SR)
            ):
                pcm = audio.readframes(n)
                if len(pcm) == 2 * n:
                    return dict(old, abrupt=_abrupt(pcm)), pcm
    except (DubError, FileNotFoundError, EOFError, wave.Error):
        return None
    return None


def available(job, item):
    return load_take(job, item) is not None


def trim(x, pad_ms=42):
    import numpy as np

    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if not np.isfinite(x).all() or len(x) < SR // 8:
        raise DubError("配音模型未生成有效语音。")
    x = x - x.mean()
    step = SR // 100
    frames = x[: len(x) // step * step].reshape(-1, step)
    rms = np.sqrt(np.mean(frames**2, axis=1))
    active = np.flatnonzero(rms > max(0.0005, float(rms.max()) * 0.022))
    if not len(active):
        raise DubError("配音模型生成了静音。")
    pad = round(pad_ms * SR / 1000)
    start, end = max(0, active[0] * step - pad), (active[-1] + 1) * step + pad
    x = x[start:end].copy()
    fade = min(SR // 150, len(x) // 3)
    x[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
    x[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
    return x


def _speak(model, text, seed, *, pauses=0):
    # Each codec step spans 160 ms. Keep room for pauses and spelling.
    count = units(text)
    cap = min(144, max(42, math.ceil(count * 2.9 + 19)))
    for attempt in range(2):
        wave = model.speak(text, (seed + attempt) % (2**31), cap)
        try:
            audio = trim(wave)
        except DubError:
            if attempt:
                raise
            continue
        cutoff = len(wave) / SR >= (cap - 1) * 0.16
        if (
            attempt
            or not cutoff
            and count * SR <= 9.3 * len(audio)
            # A deliberate break can take the time of a syllable. It
            # shouldn't force a new seed before we even hear the result.
            and len(audio) / SR <= max(4, (count + pauses) * 0.52)
        ):
            return audio, cutoff
    raise DubError("未生成有效语音。")


def _generate(model, job, item):
    import numpy as np
    import soundfile as sf

    chunks = []
    cutoff = False
    started = time.monotonic()
    prompt = item.get("delivery", item["spoken"])
    # Vary one thing per candidate. A new pause pattern can use the first
    # reading's seed. A repeat of the same prompt needs a different seed.
    paced = prompt != item["spoken"]
    for i, part in enumerate(pieces(prompt)):
        seed = int(digest(item["key"], i)[:8], 16) if item["take"] and not paced else 42
        pauses = part.count("……") - item["spoken"].count("……") if paced else 0
        audio, limited = _speak(model, part, seed, pauses=pauses)
        cutoff |= limited
        if chunks:
            chunks.append(np.zeros(int(0.080 * SR), dtype=np.float32))
        chunks.append(audio)
    x = np.concatenate(chunks)
    x *= min(0.92 / max(0.001, float(np.abs(x).max())), 8.0)
    out = wav(job, item)
    with atomic(out) as tmp:
        sf.write(tmp, x, SR, subtype="PCM_16")
    info = dict(
        key=item["key"],
        spoken=item["spoken"],
        take=item["take"],
        audio=record(out),
        ms=round(len(x) * 1000 / SR),
        limit=cutoff,
        seconds=round(time.monotonic() - started, 3),
    )
    if paced:
        info["delivery"] = prompt
    write(out.with_suffix(".json"), info)


def _run(job: Job, rows):
    job.cache_dir("tts")
    queue = {r["key"]: r for r in rows if not available(job, r)}
    generated = []
    load_s = 0
    generate_s = 0
    if queue:
        checked_audio(job.reference, read(job.cache / "reference.json", {}).get("file"))
        started = time.monotonic()
        with VoxCPM(job.reference, job.cfg.get("engine_device", "cuda")) as model:
            load_s = time.monotonic() - started
            started = time.monotonic()
            for pos, item in enumerate(queue.values(), 1):
                progress("配音", pos, len(queue), f"（字幕 {item['index']}）")
                try:
                    _generate(model, job, item)
                except DubError as e:
                    raise DubError(f"字幕第 {item['index']} 条。{e}") from e
                generated.append(item["index"])
            generate_s = time.monotonic() - started
    return dict(
        summary=f"新合成 {len(queue)} 条，复用 {len(rows) - len(queue)} 条",
        total=len(rows),
        generated=len(queue),
        generated_lines=sorted(generated),
        cached=not queue,
        device=job.cfg.get("engine_device", "cuda") if queue else None,
        load_seconds=round(load_s, 3),
        generate_seconds=round(generate_s, 3),
    )


def tts(job: Job):
    rows = make_plan(job)
    write(job.run / "plan.json", rows)
    result = _run(job, rows)
    write(job.run / "selected.json", rows)
    return result


def retry(job: Job):
    return _run(job, read(job.run / "retry-lines.json"))
