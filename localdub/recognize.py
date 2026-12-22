"""Parakeet with a mixed-precision CUDA encoder or an INT8 CPU graph. Save every window before decoding the next."""

from __future__ import annotations

import re

from .common import THREADS, MODELS, Job, DubError, digest, progress, read, write
from . import speech_backend as speech
from .subtitles import read_srt, sentences, srt

RATE = 16000
VERSION = "sherpa-2.0.4-parakeet-v3-acfc2b44-int8-1"


def time_ranges(audio):
    """Place boundaries in local energy minima around 35 seconds apart."""
    import numpy as np

    start = 0
    while len(audio) - start > RATE * 43:
        a, b = start + 26 * RATE, start + 39 * RATE
        step = RATE // 100
        window = audio[a:b].reshape(-1, step)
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


def tokens_to_words(tokens, starts, ends, offset_ms, upper):
    result = []
    space = True
    for token, t0, t1 in zip(tokens, starts, ends):
        token = token.replace("▁", " ")
        new = token.startswith(" ") or space
        space = token.endswith(" ")
        token = token.strip()
        if not token:
            continue
        start = max(0, min(upper - 1, round(1000 * t0) + offset_ms))
        end = max(start + 1, min(upper, round(1000 * t1) + offset_ms))
        if result and (not new or not re.search(r"\w", token)):
            result[-1]["text"] += token
            result[-1]["end"] = max(result[-1]["end"], end)
        else:
            result.append(dict(text=token, start=start, end=end))
    return result


def _model():
    sherpa_onnx = speech.load_sherpa()
    cuda = speech.device() == "cuda"

    path = MODELS / "parakeet"
    model = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(speech.GRAPHS / "enc.onnx" if cuda else path / "encoder.int8.onnx"),
        decoder=str(path / "decoder.int8.onnx"),
        joiner=str(path / "joiner.int8.onnx"),
        tokens=str(path / "tokens.txt"),
        sample_rate=RATE,
        feature_dim=128,
        model_type="nemo_transducer",
        num_threads=2 if cuda else THREADS,
        decoding_method="greedy_search",
        provider=speech.device(),
        debug=False,
    )

    speech.check_provider()
    return model


def _decode(model, pcm, a, b):
    stream = model.create_stream()
    stream.accept_waveform(RATE, pcm)
    model.decode_stream(stream)
    result = stream.result
    tokens, starts, durations = result.tokens, result.timestamps, result.durations
    if result.text and (not tokens or len(tokens) != len(starts)):
        raise DubError("Parakeet 未返回有效时间戳。")
    ends = [t + (durations[n] if n < len(durations) else 0.14) for n, t in enumerate(starts)]
    words = tokens_to_words(
        tokens, starts, ends, round(a * 1000 / RATE) - 240, round(b * 1000 / RATE)
    )
    if words and not re.search(r"\w", words[0]["text"]):
        words = words[1:]
    return words


def _recognize(job, key):
    import soundfile as sf
    import numpy as np

    audio, rate = sf.read(job.asr_wav, dtype="float32")
    if rate != RATE or audio.ndim != 1:
        raise DubError("识别音轨格式应为单声道 16 kHz。")
    folder = job.cache_dir("asr")
    intervals = list(time_ranges(audio))
    words, model, count = [], None, 0
    for idx, (a, b) in enumerate(intervals):
        tag = folder / f"{idx:04d}.json"
        info = read(tag, {})
        cut = digest(key, int(a), int(b), speech.device())
        if info.get("key") != cut or not isinstance(info.get("words"), list):
            part = audio[a:b]
            chunk = []
            if np.max(np.abs(part), initial=0) > 0.0004:
                if model is None:
                    model = _model()
                pad = int(RATE * 0.24)
                pcm = np.pad(part, (pad, pad))
                pcm *= min(10, 0.90 / max(0.01, float(np.max(np.abs(pcm)))))
                chunk = _decode(model, pcm, a, b)
            info = {"key": cut, "words": chunk}
            write(tag, info)
            count += 1
        words.extend(info["words"])
        progress("识别块", idx + 1, len(intervals))
    return words, count


def asr(job: Job):
    key = digest(VERSION, read(job.cache / "separate.json")["speech16"])
    tag = job.cache / "asr.json"
    old = read(tag, {})
    if old.get("key") == key and old.get("words") and job.en.exists():
        cues = read_srt(job.en, job.duration)
        return dict(summary=f"已复用英文字幕 {len(cues)} 条", cached=True, total=len(cues))
    if old.get("key") == key and old.get("words"):
        words, count = old["words"], 0
    else:
        words, count = _recognize(job, key)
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
        read_srt(job.en, job.duration)
    return dict(
        summary=f"{len(words)} 词，{len(cues)} 条字幕，新识别 {count} 块",
        words=len(words),
        total=len(cues),
        generated=count,
        cached=False,
    )
