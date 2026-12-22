"""INT8 Parakeet on the CPU. Save every window before decoding the next."""
from __future__ import annotations

import re

from .common import MODELS, Job, DubError, digest, progress, read, write
from .subtitles import read_srt, sentences, srt

RATE = 16000
VERSION = "parakeet-v3-2b137ccb-int8-2"


def time_ranges(audio):
    """Place boundaries in local energy minima around 35 seconds apart."""
    import numpy as np
    start = 0
    while len(audio)-start > RATE*43:
        a, b = start + 26*RATE, start + 39*RATE
        step = RATE//100
        window = audio[a:b].reshape(-1, step)
        energy = np.mean(window**2, axis=1)
        # Choose a quiet 220 ms interval. In continuous speech, prefer the
        # shortest low-energy gap near the centre to avoid splitting syllables.
        score = np.convolve(energy, np.ones(22)/22, mode="valid")
        score = score + np.abs(np.linspace(-1, 1, len(score))) * (1e-9+score.min()*0.15)
        end = a + (int(np.argmin(score)) + 11)*step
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
        start = max(0, min(upper-1, round(1000*t0)+offset_ms))
        end = max(start+1, min(upper, round(1000*t1)+offset_ms))
        if result and (not new or not re.search(r"\w", token)):
            result[-1]["text"] += token
            result[-1]["end"] = max(result[-1]["end"], end)
        else:
            result.append(dict(text=token, start=start, end=end))
    return result


def _model():
    import onnxruntime as ort
    import onnx_asr
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 6
    opts.inter_op_num_threads = 1
    return onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", path=MODELS/"asr",
                               quantization="int8", providers=["CPUExecutionProvider"],
                               sess_options=opts).with_timestamps()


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
        cut = digest(key, int(a), int(b))
        if info.get("key") != cut or not isinstance(info.get("words"), list):
            part = audio[a:b]
            chunk = []
            if np.max(np.abs(part), initial=0) > 0.0004:
                if model is None:
                    model = _model()
                pad = int(RATE*.24)
                pcm = np.pad(part, (pad, pad))
                pcm *= min(10, .90 / max(.01, float(np.max(np.abs(pcm)))))
                result = model.recognize(pcm, sample_rate=RATE)
                if result.text and (not result.tokens or not result.timestamps):
                    raise DubError("Parakeet 未返回时间戳。")
                if result.tokens:
                    ends = result.end_timestamps or [x+.10 for x in result.timestamps]
                    chunk = tokens_to_words(result.tokens, result.timestamps, ends,
                                            round(a*1000/RATE)-240, round(b*1000/RATE))
                    # Ignore an initial punctuation-only token.
                    if chunk and not re.search(r"\w", chunk[0]["text"]):
                        chunk = chunk[1:]
            info = {"key": cut, "words": chunk}
            write(tag, info)
            count += 1
        words.extend(info["words"])
        progress("识别块", idx+1, len(intervals))
    return words, count


def asr(job: Job):
    key = digest(VERSION, read(job.cache/"separate.json")["speech16"])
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
    write(tag, {"key": key, "words": words, "original": [c.json() for c in cues]})
    if not job.en.exists():
        job.save_user_file(job.en, data)
    else:
        read_srt(job.en, job.duration)
    return dict(summary=f"{len(words)} 词，{len(cues)} 条字幕，新识别 {count} 块",
                words=len(words), total=len(cues), generated=count, cached=False)
