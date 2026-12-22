"""Independent Mandarin ASR for spot checks and conservative per-line re-generation."""

from __future__ import annotations

import re

from .common import AUDIO_THREADS, MODELS, Job, digest, progress, read, write
from . import speech_backend as speech
from .synthesize import metadata, wav

VERSION = "sv-int8-355f4d48-v2"


def _recognizer():
    sherpa_onnx = speech.load_sherpa()
    cuda = speech.device() == "cuda"

    model = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(speech.GRAPHS / "qc.onnx" if cuda else MODELS / "qc" / "model.int8.onnx"),
        tokens=str(MODELS / "qc" / "tokens.txt"),
        num_threads=2 if cuda else AUDIO_THREADS,
        use_itn=True,
        language="zh",
        provider=speech.device(),
        debug=False,
    )

    speech.check_provider()
    return model


def _tokens(text):
    from pypinyin import lazy_pinyin

    # Compare Mandarin pronunciation, ignoring punctuation, tones, homophones
    # and spaces in English identifiers. The score is a diagnostic, not WER.
    text = text.lower().replace("〇", "零")
    pieces = re.findall(r"[\u3400-\u9fff]+|[a-z]+|[0-9]+", text)
    numbers = str.maketrans("0123456789", "零一二三四五六七八九")
    seq = []
    for value in pieces:
        if value.isascii() and value.isalpha():
            seq.extend("@" + c for c in value)
        else:
            seq.extend(lazy_pinyin(value.translate(numbers)))
    return seq


def compare(text, transcript):
    from rapidfuzz.distance import Levenshtein

    ref, hyp = _tokens(text), _tokens(transcript)
    edits = Levenshtein.distance(ref, hyp)
    error = edits / max(1, len(ref))
    return {
        "transcript": transcript,
        "edits": edits,
        "units": len(ref),
        "error": round(error, 4),
        "suspect": not hyp or (edits >= 2 and error > 0.095) or error > 0.33,
    }


def _listen(recognizer, path, text):
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly

    x, sr = sf.read(path, dtype="float32")
    x = resample_poly(x, 16000, sr).astype("float32")
    stream = recognizer.create_stream()
    stream.accept_waveform(16000, np.pad(x, (2560, 3200)))
    recognizer.decode_stream(stream)
    return compare(text, stream.result.text)


def _assess(job, rows):
    folder = job.cache_dir("listen")
    recognizer = None
    fresh = 0
    for i, item in enumerate(rows, 1):
        info = metadata(job, item)
        key = digest(VERSION, info["audio"], item["spoken"], speech.device())
        path = folder / (key + ".json")
        result = read(path, {})
        # When an edit takes an auto batch across the CPU/CUDA size
        # threshold, the previous reading of identical audio remains valid.
        # Explicit device requests still use that device's own cache.
        accepted_key = key
        if result.get("key") != key and job.cfg.get("speech_device") == "auto":
            other = "cuda" if speech.device() == "cpu" else "cpu"
            previous = digest(VERSION, info["audio"], item["spoken"], other)
            saved = read(folder / (previous + ".json"), {})
            if saved.get("key") == previous:
                result, accepted_key = saved, previous
        if result.get("key") != accepted_key:
            if recognizer is None:
                recognizer = _recognizer()
            result = _listen(recognizer, wav(job, item), item["spoken"])
            result["key"] = key
            write(path, result)
            fresh += 1
            progress("回听", i, len(rows))
        item["qc"] = {**result, "limit": info["limit"]}
        item["raw_ms"] = info["ms"]
    return fresh


def _bad(item):
    ratio = item["raw_ms"] / max(1, item["end"] - item["start"])
    return item["qc"]["suspect"] or item["qc"]["limit"] or ratio > 1.62 or ratio < 0.48


def _rank(item):
    ratio = item["raw_ms"] / max(1, item["end"] - item["start"])
    return (
        bool(item["qc"]["limit"]),
        item["qc"]["error"] + 0.08 * max(0, ratio - 1.3) + 0.04 * max(0, 0.65 - ratio),
    )


def check(job: Job):
    rows = read(job.run / "plan.json")
    n = _assess(job, rows)
    retry = []
    for item in rows:
        if not _bad(item):
            continue
        mode = "xvector" if job.cfg["voice"] == "auto" else item["mode"]
        retry.append(
            {**item, "key": digest(item["key"], "alternate-2", mode), "take": 1, "mode": mode}
        )
    write(job.run / "retry-lines.json", retry)
    write(job.run / "selected.json", rows)
    return dict(
        summary=f"新回听 {n} 条，提示核对 {len(retry)} 条",
        total=len(rows),
        generated=n,
        retry_count=len(retry),
        cached=not n,
    )


def recheck(job: Job):
    alternatives = read(job.run / "retry-lines.json")
    rows = read(job.run / "selected.json")
    n = _assess(job, alternatives)
    replaced = []
    for alt in alternatives:
        index = alt["index"] - 1
        if _rank(alt) < _rank(rows[index]):
            replaced.append(index + 1)
            rows[index] = alt
    write(job.run / "alternates.json", alternatives)
    write(job.run / "selected.json", rows)
    remaining = [r["index"] for r in rows if _bad(r)]
    return dict(
        summary=f"采用重读 {len(replaced)} 条，仍建议核对 {len(remaining)} 条",
        generated=n,
        replaced=replaced,
        review=remaining,
        cached=not n,
    )
