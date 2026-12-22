"""Offline post-run verification. Reference subtitles are *only* read here."""

from __future__ import annotations

import argparse
import fcntl
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from localdub.common import (
    ROOT,
    AUDIO_THREADS,
    MODELS,
    SR,
    Job,
    DubError,
    ff,
    probe,
    read,
    sha,
    write,
)
from localdub.offline import local_environment, deny_ip
from localdub.subtitles import compact, parse_srt, parse_time, read_srt


def official_cues(example):
    from scripts.sample import DOWNLOADS, CUTS, SRT_SUM

    _, start, length = next(s for s in CUTS if s[0] == example)
    path = DOWNLOADS / "cs50.srt"
    if sha(path) != SRT_SUM:
        raise DubError("参考字幕版本与测试基准不符。")
    texts = []
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    for i, line in enumerate(lines):
        if "-->" not in line:
            continue
        a, b = map(parse_time, line.strip().split(" --> "))
        if start * 1000 <= (a + b) / 2 < (start + length) * 1000:
            body = []
            for row in lines[i + 1 :]:
                if not row.strip():
                    break
                body.append(row.strip())
            text = re.sub(r"\[[^]]*\]|^[A-Z ]+:\s*", "", " ".join(body))
            if text:
                texts.append((max(0, round(a - start * 1000)), text))
    return texts


def official(example):
    return " ".join(s for _, s in official_cues(example))


def timing_stats(example, words):
    """Compare independent caption anchors to token times at exact lexical matches."""
    from rapidfuzz.distance import Levenshtein

    def norm(s):
        return re.findall(r"[a-z0-9]+", s.lower().replace("’", "'").replace("'", ""))

    ref, hyp, anchors, stamps = [], [], {}, []
    for ts, text in official_cues(example):
        tokens = norm(text)
        if tokens:
            anchors[len(ref)] = ts
            ref.extend(tokens)
    for word in words:
        tokens = norm(word["text"])
        hyp.extend(tokens)
        stamps.extend([word["start"]] * len(tokens))
    diff = []
    for op in Levenshtein.opcodes(ref, hyp):
        if op.tag == "equal":
            for pos in range(op.src_start, op.src_end):
                if pos in anchors:
                    diff.append(stamps[op.dest_start + pos - op.src_start] - anchors[pos])
    return dict(
        reference_cues=len(anchors),
        matched=len(diff),
        abs_error_ms=describe([abs(d) for d in diff]),
        signed_ms=describe(diff),
    )


def intro_audio(job):
    import numpy as np

    def audio(path):
        return np.frombuffer(
            ff(
                "-i",
                path,
                "-t",
                20,
                "-map",
                "0:a:0",
                "-ac",
                1,
                "-ar",
                16000,
                "-f",
                "f32le",
                "pipe:1",
            ),
            dtype="<f4",
        )

    src, out = audio(job.source), audio(job.mp4)
    size = min(len(src), len(out))

    def signal(x):
        return float(np.sqrt(np.mean(x * x)))

    return dict(
        intro_s=20,
        correlation=round(float(np.corrcoef(src[:size], out[:size])[0, 1]), 4),
        delta_db=round(float(20 * np.log10(signal(out) / signal(src))), 2),
    )


def asr_stats(example, en):
    from rapidfuzz.distance import Levenshtein

    def normalize(s):
        s = s.lower().replace("’", "'").replace("'", "")
        return re.findall(r"[a-z0-9]+", s)

    ref = normalize(official(example))
    hyp = normalize(" ".join(x.text for x in en))
    ops = Levenshtein.opcodes(ref, hyp)
    deletions = sum(op.src_end - op.src_start for op in ops if op.tag == "delete")
    insertions = sum(op.dest_end - op.dest_start for op in ops if op.tag == "insert")
    substitutions = sum(op.src_end - op.src_start for op in ops if op.tag == "replace")
    word_errors = Levenshtein.distance(ref, hyp)
    return dict(
        reference_words=len(ref),
        recognized_words=len(hyp),
        edits=word_errors,
        wer=round(word_errors / len(ref), 5),
        insertions=insertions,
        deletions=deletions,
        substitutions=substitutions,
        long_deletions=[
            dict(offset=op.src_start, length=op.src_end - op.src_start)
            for op in ops
            if op.tag == "delete" and op.src_end - op.src_start >= 4
        ],
    )


def video_hash(path):
    return (
        ff("-i", path, "-map", "0:V:0", "-c:v", "copy", "-f", "hash", "-hash", "sha256", "-")
        .decode()
        .strip()
    )


def describe(values, digits=2):
    import numpy as np

    if not values:
        return {}
    return {
        key: round(float(np.percentile(values, q)), digits)
        for key, q in [("min", 0), ("p50", 50), ("p95", 95), ("max", 100)]
    }


def mix_sync(timeline, pcm, lines):
    """Locate each isolated voice window in decoded AAC via cross-correlation.

    This measures the mux/mix offset, separate from translation, speech onset
    and raw ASR timing. The isolated wave is 24 kHz, the stereo mix is 48 kHz.
    """
    import numpy as np
    from scipy.signal import correlate

    margin = SR // 3
    # Decimate the downmix for matching only. No resampling phase offset.
    mono = pcm.reshape(-1, 2)[::2].mean(axis=1)
    mono = np.pad(mono, (margin, margin + max(0, len(timeline) - len(mono))))
    offsets, scores = [], []
    for row in lines:
        start = row["start"] * (SR // 1000)
        end = min(row["speech_end"] * (SR // 1000), len(timeline))
        # Select up to two seconds of actual speech. The middle of a
        # sentence might be a pause, which would make the lag ambiguous.
        if end - start > 2 * SR:
            step = SR // 100
            span = timeline[start : start + ((end - start) // step) * step]
            energies = (span.reshape(-1, step) ** 2).sum(axis=1)
            index = int(np.argmax(np.convolve(energies, np.ones(200), mode="valid")))
            start += index * step
            end = start + 2 * SR
        ref = timeline[start:end]
        search = mono[start : end + 2 * margin]
        cc = correlate(search, ref, mode="valid", method="fft")
        index = int(np.argmax(cc))
        aligned = search[index : index + len(ref)]
        similarity = cc[index] / max(1e-9, float(np.linalg.norm(ref) * np.linalg.norm(aligned)))
        offsets.append(1000 * (index - margin) / SR)
        scores.append(float(similarity))
    return dict(
        windows=len(offsets),
        offset_ms=describe(offsets, 3),
        abs_offset_ms=describe([abs(x) for x in offsets], 3),
        normalized_correlation=describe(scores, 4),
    )


def verify(job, example=None):
    import numpy as np
    import soundfile as sf

    result = {}
    out = probe(job.mp4)
    video = next(x for x in out["streams"] if x["codec_type"] == "video")
    audio = next(x for x in out["streams"] if x["codec_type"] == "audio")
    sub = next(x for x in out["streams"] if x["codec_type"] == "subtitle")
    if audio["tags"]["language"] != "zho" or not audio["disposition"]["default"]:
        raise DubError("默认音轨不是中文。")
    if sub["tags"]["language"] != "zho" or not sub["disposition"]["default"]:
        raise DubError("默认字幕不是中文。")
    if sha(job.source) != job.cfg["sha256"]:
        raise DubError("原片已变化。")
    try:
        ff("-hwaccel", "cuda", "-i", job.mp4, "-map", "0:v:0", "-map", "0:a", "-f", "null", "-")
        result["decoder"] = "NVDEC"
    except DubError:
        ff("-i", job.mp4, "-map", "0:v:0", "-map", "0:a", "-f", "null", "-")
        result["decoder"] = "software"
    en, zh = read_srt(job.en, job.duration), read_srt(job.zh, job.duration)
    embedded = ff("-i", job.mp4, "-map", "0:s:0", "-f", "srt", "pipe:1").decode()
    displayed = parse_srt(embedded, job.duration + 2)

    def simplify(cues):
        return [(c.start, c.end, re.sub(r"\s", "", compact(c.text))) for c in cues]

    if simplify(displayed) != simplify(zh):
        raise DubError("内嵌字幕的时间或内容与外置版不符。")
    if example:
        result["english"] = asr_stats(example, en)
        result["asr_anchors"] = timing_stats(example, read(job.cache / "asr.json")["words"])
        if example == "ten-minutes":
            result["original_music"] = intro_audio(job)
    timeline, fs = sf.read(job.cache / "mandarin.wav", dtype="float32")
    if fs != SR or len(timeline) != round(job.duration * fs / 1000):
        raise DubError("不正确的时间轴长度。")
    report = read(job.path / "review.json")
    if not report or len(report["lines"]) != len(zh):
        raise DubError("质检清单与字幕条数不符。")
    starts, ends, speeds, mismatches = [], [], [], []
    qc_edits = qc_units = 0
    for i, (row, cue) in enumerate(zip(report["lines"], zh)):
        if row["chinese"] != cue.text or cue.start != row["start"] or cue.end != row["end"]:
            raise DubError("中文字幕已手改，请先重新合成。")
        t0, t1 = cue.start, row["speech_end"]
        if t1 > (zh[i + 1].start if i + 1 < len(zh) else job.duration):
            raise DubError(f"第 {i + 1} 条音频与后续重叠。")
        x = timeline[int(fs * t0 / 1000) : int(fs * t1 / 1000)]
        rms = np.sqrt((x[: len(x) // 240 * 240].reshape(-1, 240) ** 2).mean(axis=1))
        if not len(rms) or rms.max() < 0.002:
            raise DubError(f"第 {i + 1} 条静音。")
        voice = np.flatnonzero(rms >= rms.max() * 0.035)
        starts.append(int(voice[0]) * 10)
        ends.append(abs(int(voice[-1] + 1) * 10 + t0 - cue.end))
        speeds.append(row["speed"])
        if row.get("qc"):
            qc_edits += row["qc"]["edits"]
            qc_units += row["qc"]["units"]
            if row["qc"]["suspect"]:
                mismatches.append(i + 1)
    pcm = np.frombuffer(
        ff("-i", job.mp4, "-map", "0:a:0", "-ac", 2, "-ar", 48000, "-f", "f32le", "pipe:1"),
        dtype="<f4",
    )
    result.update(
        full_decode=True,
        decoded_mix_sync=mix_sync(timeline, pcm, report["lines"]),
        video_payload_identical=video_hash(job.source) == video_hash(job.mp4),
        video_s=float(video["duration"]),
        audio_s=float(audio["duration"]),
        subtitles_match=True,
        subtitle_count=len(zh),
        english_count=len(en),
        contains_han=sum(bool(re.search("[\u3400-\u9fff]", x.text)) for x in zh),
        voiced_lines=len(starts),
        onset_delay_ms=describe(starts),
        absolute_end_error_ms=describe(ends),
        tempo=describe(speeds, 3),
        above_1_45=sum(x > 1.45 for x in speeds),
        preview_flags=report["review"],
        speech_check_flags=mismatches,
        speech_check_units=qc_units,
        speech_check_edits=qc_edits,
        speech_check_error=round(qc_edits / qc_units, 5) if qc_units else None,
        audio_rms_dbfs=round(float(20 * np.log10(np.sqrt((pcm**2).mean()) + 1e-12)), 2),
        audio_peak=round(float(np.abs(pcm).max()), 5),
        sha256={"video": sha(job.mp4), "zh_srt": sha(job.zh), "source": sha(job.source)},
    )
    if example and (
        result["decoded_mix_sync"]["abs_offset_ms"]["p95"] > 40
        or len(en) != len(zh)
        or abs(result["video_s"] - job.duration / 1000) > 0.04
        or abs(result["audio_s"] - job.duration / 1000) > 0.04
    ):
        raise DubError("示例混音同步、时长或中英文覆盖检查未通过。")
    return result


def speaker_similarity(job):
    """A rough comparison, never a percentage of speaker identity or translation quality."""
    import numpy as np
    import sherpa_onnx

    path = MODELS / "eval" / "campplus.onnx"
    if not path.is_file():
        raise DubError("请先运行 .venv/bin/python scripts/assets.py --groups evaluation")
    c = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(path), num_threads=AUDIO_THREADS, debug=False, provider="cpu"
    )
    model = sherpa_onnx.SpeakerEmbeddingExtractor(c)

    def pcm(path):
        return np.frombuffer(
            ff("-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"),
            dtype="<f4",
        )

    def embed(x):
        stream = model.create_stream()
        stream.accept_waveform(16000, x)
        stream.input_finished()
        e = np.array(model.compute(stream))
        return e / np.linalg.norm(e)

    en, zh = pcm(job.voice), pcm(job.mp4)
    reference = embed(pcm(job.reference))
    samples = []
    for row in read(job.path / "review.json")["lines"]:
        a = row["start"] * 16
        b = row["end"] * 16
        if b - a < 2 * 16000 or row["fitted_ms"] < 2000:
            continue
        original = embed(en[a:b])
        dub = embed(zh[a : row["speech_end"] * 16])
        samples.append((float(original @ reference), float(dub @ reference), float(original @ dub)))
    if not samples:
        raise DubError("没有超过两秒的有效片段。")
    x, y, z = zip(*samples)
    return dict(
        model="3D-Speaker CAM++ zh_en",
        segments=len(samples),
        original_to_reference=describe(x, 4),
        dubbed_to_reference=describe(y, 4),
        paired=describe(z, 4),
    )


def open_job(directory):
    runs = sorted(directory.glob("runs/*/config.json"))
    if not runs:
        raise DubError("找不到任务记录。")
    config = read(runs[-1])
    if config["output"] != str(directory):
        raise DubError("任务目录已更名，请先重新运行。")
    return Job(config)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("job", type=Path)
    p.add_argument("--example", choices=["one-minute", "ten-minutes"])
    p.add_argument("--speaker", action="store_true")
    args = p.parse_args()
    local_environment()
    deny_ip()
    with (ROOT / "work/dub.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("另一任务正在使用本项目，请等它结束。")
        job = open_job(args.job.resolve())
        data = verify(job, args.example)
        if args.speaker:
            data["voice_similarity"] = speaker_similarity(job)
        write(job.path / "verification.json", data)
        print(json.dumps(data, ensure_ascii=False, indent=2))
