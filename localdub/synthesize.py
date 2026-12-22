"""Serial Qwen3-TTS clone generation. One atomic file per spoken cue/take."""

from __future__ import annotations

import math
import re
import time

from .common import (
    AUDIO_THREADS,
    MODELS,
    SR,
    DubError,
    Job,
    atomic,
    cuda_stats,
    digest,
    progress,
    read,
    record,
    valid,
    write,
)
from .subtitles import read_srt
from .translate import units

VERSION = "qwen3-0.6b-5d839924-faster054-v2"


def spoken(text):
    """Make punctuation and common code constructs pronounceable, leaving SRT intact."""
    text = re.sub(r"[「」『』“”\"《》]", "", text)
    text = re.sub(r"([A-Za-z0-9])\.(?=[A-Za-z])", r"\1 点 ", text)
    text = re.sub(r"(?i)(?<![A-Za-z0-9.])\.(?=(?:py|js|ts|sh|css|php)(?![a-z]))", "点 ", text)
    text = re.sub(
        r"(?i)(?<=点 )([a-z]{2,3})(?![a-z])",
        lambda m: " ".join(m[1].upper())
        if m[1].lower() in {"py", "js", "ts", "sh", "rb", "php", "cpp", "css"}
        else m[1],
        text,
    )
    text = re.sub(
        r"(?<![A-Za-z])([A-Z]{2,4})(?=\s+[A-Z][a-z]|\d)", lambda m: " ".join(m[1]) + " ", text
    )
    text = re.sub(r"(?<![\d.])(\d+(?:\.\d+)?)\s*[%％]", r"百分之\1", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])(?=[A-Za-z])|(?<=[A-Za-z])(?=[\u3400-\u9fff])", " ", text)
    text = re.sub(r"[（(][）)]", "，左右括号，", text)
    text = re.sub(r"[（(）)【】]", "，", text)
    text = re.sub(r"\s+", " ", text).strip(" ，,、；;：:…—")
    if text and text[-1] not in ".。？！!?":
        text += "。"
    return text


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
    reference = read(job.cache / "reference.json")
    mode = job.cfg["voice"]
    if mode == "auto":
        mode = "icl" if reference["text"] else "xvector"
    prompt = reference["text"] if mode == "icl" else ""
    cues = read_srt(job.zh, job.duration)
    rows = []
    for idx, cue in enumerate(cues):
        line = spoken(cue.text)
        if not units(line):
            raise DubError(f"字幕第 {idx + 1} 条没有可朗读的中英文或数字。")
        key = digest(VERSION, reference["file"]["sha256"], prompt, mode, line)
        rows.append(dict(index=idx + 1, **cue.json(), spoken=line, key=key, take=0, mode=mode))
    return rows


def wav(job, item):
    return job.cache / "tts" / (item["key"] + ".wav")


def metadata(job, item):
    return read(wav(job, item).with_suffix(".json"), {})


def available(job, item):
    old = metadata(job, item)
    return old.get("key") == item["key"] and valid(wav(job, item), old.get("audio"))


def _load_model():
    import torch
    from faster_qwen3_tts import FasterQwen3TTS

    if not torch.cuda.is_available():
        raise DubError("Qwen3-TTS 需要可用的 CUDA 设备。")
    torch.set_num_threads(AUDIO_THREADS)
    torch.set_num_interop_threads(2)
    torch.backends.cuda.matmul.allow_tf32 = True
    from functools import partial

    model = FasterQwen3TTS.from_pretrained(
        str(MODELS / "tts"),
        device="cuda:0",
        dtype=torch.bfloat16,
        max_seq_len=512,
        attn_implementation="sdpa",
        local_files_only=True,
    )
    # Use the upstream causal decoder with a smaller work buffer. Each pass
    # sees 48 new frames plus at most the original 25 frames of left context.
    decoder = model.model.model.speech_tokenizer.model.decoder
    decoder.chunked_decode = partial(decoder.chunked_decode, chunk_size=48)
    return model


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


def _generate(model, job, item, prompt):
    import numpy as np
    import torch
    import soundfile as sf

    voice = item["mode"]
    chunks = []
    cutoff = False
    started = time.monotonic()
    for i, part in enumerate(pieces(item["spoken"])):
        cap = min(265, max(56, math.ceil(units(part) * 5.4 + 26)))
        for attempt in range(2):
            seed = int(digest(item["key"], i, attempt)[:8], 16)
            torch.manual_seed(seed)
            waves, rate = model.generate_voice_clone(
                text=part,
                language="Chinese",
                ref_audio=str(job.reference),
                ref_text=prompt if voice == "icl" else "",
                xvec_only=voice == "xvector",
                max_new_tokens=cap,
                temperature=0.72 if not item["take"] else 0.86,
                top_k=40,
                top_p=0.92,
                repetition_penalty=1.05,
                non_streaming_mode=bool(item["take"]),
            )
            if rate != SR:
                raise DubError(f"预期 {SR} Hz，实际生成 {rate} Hz。")
            try:
                audio = trim(waves[0])
            except DubError:
                if not attempt:
                    continue
                raise
            if len(waves[0]) / SR >= (cap - 2) / 12.5:
                if not attempt:
                    continue
                cutoff = True
            break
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
        mode=voice,
        audio=record(out),
        ms=round(len(x) * 1000 / SR),
        limit=cutoff,
        seconds=round(time.monotonic() - started, 3),
    )
    write(out.with_suffix(".json"), info)


def _run(job: Job, rows):
    job.cache_dir("tts")
    queue = {r["key"]: r for r in rows if not available(job, r)}
    generated = []
    if queue:
        model = _load_model()
        prompt = read(job.cache / "reference.json")["text"]
        for pos, item in enumerate(queue.values(), 1):
            progress("配音", pos, len(queue), f"（字幕 {item['index']}）")
            _generate(model, job, item, prompt)
            generated.append(item["index"])
        stats = cuda_stats()
    else:
        stats = {}
    return dict(
        summary=f"新合成 {len(queue)} 条，复用 {len(rows) - len(queue)} 条",
        total=len(rows),
        generated=len(queue),
        generated_lines=sorted(generated),
        cached=not queue,
        **stats,
    )


def tts(job: Job):
    rows = make_plan(job)
    write(job.run / "plan.json", rows)
    result = _run(job, rows)
    write(job.run / "selected.json", rows)
    return result


def retry(job: Job):
    queue = read(job.run / "retry-lines.json")
    return _run(job, queue)
