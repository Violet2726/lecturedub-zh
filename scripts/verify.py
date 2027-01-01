"""Offline post-run verification. Reference subtitles are *only* read here."""

from __future__ import annotations

import argparse
import bisect
import math
from contextlib import ExitStack
from dataclasses import replace
import tempfile
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lecturedub_zh.common import (
    ROOT,
    video_packets,
    digest,
    SR,
    DubError,
    CommandError,
    ff,
    ff_stream,
    probe,
    read,
    sha,
    samples,
    write,
)
from lecturedub_zh.gpu import engine_device
from lecturedub_zh.offline import local_environment, deny_ip, exclusive
from lecturedub_zh.review import checked_report
from lecturedub_zh.project import latest, locked
from lecturedub_zh.render import validate_tracks
from lecturedub_zh.subtitles import parse_time, read_srt
from lecturedub_zh.captions import ass, ass_time_ms, compose, prepare_files


def official_cues(example):
    from scripts.sample import DOWNLOADS, CUTS, SRT_SUM, LECTURES

    _, start, length = next(s for s in CUTS if s[0] == example)
    lecture = LECTURES.get(example)
    path = lecture.captions(example) if lecture else DOWNLOADS / "cs50.srt"
    if not path.is_file() or sha(path) != (lecture.checksum if lecture else SRT_SUM):
        raise DubError("参考字幕版本与测试基准不符。")
    texts = []
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    for i, line in enumerate(lines):
        if "-->" not in line:
            continue
        # WebVTT permits positioning settings after the cue end.
        begin, end = line.strip().split(" --> ")
        a, b = parse_time(begin), parse_time(end.split()[0])
        if start * 1000 <= (a + b) / 2 < (start + length) * 1000:
            body = []
            for row in lines[i + 1 :]:
                if not row.strip():
                    break
                body.append(row.strip())
            line = " ".join(body).removeprefix(">>").lstrip()
            text = re.sub(r"\[[^]]*\]|^[A-Z ]+:\s*", "", line).strip()
            if text:
                texts.append((max(0, round(a - start * 1000)), text))
    return texts


def official(example):
    return " ".join(s for _, s in official_cues(example))


def _tokens(text):
    return re.findall(r"[a-z0-9]+", text.lower().replace("’", "'").replace("'", ""))


def example_info(job, example):
    """Catch mismatched cuts before comparing to a perfectly valid, unrelated transcript."""
    from scripts.sample import CUTS, LECTURES, SRT_SUM

    _, start, length = next(cut for cut in CUTS if cut[0] == example)
    lecture = LECTURES.get(example)
    title = probe(job.source)["format"].get("tags", {}).get("title", "")
    # The two 600 s CS50P excerpts have distinct reference clocks. Earlier
    # inputs and independent re-encodes may have no title identifying the cut.
    stamp = re.fullmatch(r"(.+) excerpt, (\d+\.\d{3})s", title)
    name = lecture.speaker if lecture else "CS50P"
    if abs(job.duration - round(length * 1000)) > 40 or (
        stamp and (stamp[1] != name or float(stamp[2]) != start)
    ):
        raise DubError("样例时长或裁切标记与 --example 不一致。")
    return dict(
        name=example,
        start_s=start,
        duration_s=length,
        cut_tag_matched=bool(stamp),
        transcript_sha256=lecture.checksum if lecture else SRT_SUM,
    )


def _timed_tokens(entries):
    tokens, starts, anchors = [], [], {}
    for ts, text in entries:
        line = _tokens(text)
        if line:
            anchors[len(tokens)] = ts
            tokens.extend(line)
            starts.extend([ts] * len(line))
    return tokens, starts, anchors


def _asr_comparison(reference, words):
    """One alignment for error counts, exact timing anchors and reviewable disagreements."""
    from rapidfuzz.distance import Levenshtein

    ref, cues, anchors = reference
    hyp, stamps, _ = _timed_tokens((w["start"], w["text"]) for w in words)
    ops = Levenshtein.opcodes(ref, hyp)
    counts = _word_errors(ref, hyp, ops)
    diff = []
    spans = []
    for op in ops:
        if op.tag == "equal":
            for pos in range(op.src_start, op.src_end):
                if pos in anchors:
                    diff.append(stamps[op.dest_start + pos - op.src_start] - anchors[pos])
        elif spans and spans[-1][1] == op.src_start and spans[-1][3] == op.dest_start:
            spans[-1] = spans[-1][0], op.src_end, spans[-1][2], op.dest_end
        else:
            spans.append((op.src_start, op.src_end, op.dest_start, op.dest_end))
    # A caption clock only locates the whole reference cue. Never infer a
    # deleted word's time from the neighbouring recognized word or vice versa.
    counts["differences"] = [
        dict(
            reference_cue_ms=cues[a] if a < b else None,
            recognized_word_ms=stamps[i] if i < j else None,
            reference=" ".join(ref[a:b]),
            recognized=" ".join(hyp[i:j]),
        )
        for a, b, i, j in spans
    ]
    return (
        hyp,
        counts,
        dict(
            reference_cues=len(anchors),
            matched=len(diff),
            abs_error_ms=describe([abs(d) for d in diff]),
            signed_ms=describe(diff),
        ),
    )


def intro_audio(job):
    import numpy as np

    def audio(path, stream):
        return np.frombuffer(
            ff(
                "-i",
                path,
                "-t",
                20,
                "-map",
                stream,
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

    src, out = audio(job.source, f"0:{job.info['audio']}"), audio(job.mp4, "0:a:0")
    size = min(len(src), len(out))

    def signal(x):
        return float(np.sqrt(np.mean(x * x)))

    return dict(
        intro_s=20,
        correlation=round(float(np.corrcoef(src[:size], out[:size])[0, 1]), 4),
        delta_db=round(float(20 * np.log10(signal(out) / signal(src))), 2),
    )


def _word_errors(ref, hyp, ops=None):
    from rapidfuzz.distance import Levenshtein

    if not ref:
        raise DubError("参考字幕没有可用于计算词错误率的英文。")
    if ops is None:
        ops = Levenshtein.opcodes(ref, hyp)
    deletions = sum(op.src_end - op.src_start for op in ops if op.tag == "delete")
    insertions = sum(op.dest_end - op.dest_start for op in ops if op.tag == "insert")
    substitutions = sum(op.src_end - op.src_start for op in ops if op.tag == "replace")
    word_errors = deletions + insertions + substitutions
    return dict(
        reference_words=len(ref),
        hypothesis_words=len(hyp),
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


def english_evidence(job, example, en):
    """Compare working subtitles and ASR separately, even after manual correction."""
    receipt = read(job.run / "asr.json", {})
    path = job.cache / "asr.json"
    if not path.is_file() or sha(path) != receipt.get("artifacts", {}).get(".cache/asr.json"):
        raise DubError("英文识别记录与本次成片不一致，无法验证识别结果。")
    source = read(path)
    reference = _timed_tokens(official_cues(example))
    working = _tokens(" ".join(cue.text for cue in en))
    words = source["words"] if source["backend"] != "subtitles" else []
    recognized, counts, anchors = _asr_comparison(reference, words) if words else ([], None, None)
    return dict(
        english=dict(
            basis="en.srt",
            origin=source["backend"],
            matches_asr_tokens=(working == recognized) if words else None,
            **_word_errors(reference[0], working),
        ),
        asr_output=(
            dict(
                basis="recognized_words",
                reused=receipt["cached"],
                **counts,
            )
            if words
            else None
        ),
        asr_anchors=anchors,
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


def audio_windows(path, spans, *, rate=16000, channels=1, levels=None):
    """Decode once, retaining just the previous window for overlapping search margins."""
    import numpy as np

    with ff_stream(
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        path,
        "-map",
        "0:a:0",
        "-ac",
        channels,
        "-ar",
        rate,
        "-f",
        "f32le",
        "pipe:1",
    ) as stream:
        energy = peak = 0.0
        total = 0

        def read_block(frames):
            nonlocal energy, peak, total
            block = np.frombuffer(stream.read(4 * frames * channels), dtype="<f4").reshape(
                -1, channels
            )
            if levels is not None and block.size:
                energy += float(np.sum(block * block, dtype="float64"))
                peak = max(peak, float(np.max(np.abs(block))))
            total += len(block)
            return block

        cursor, previous = 0, None
        for start, end in spans:
            if end <= start or end < cursor:
                raise DubError("音频检查的时间窗无效或顺序错误。")
            while cursor < start:
                n = len(read_block(min(start - cursor, 65536)))
                if not n:
                    raise DubError("混音缺失对应的语音窗口。")
                cursor += n
            block = np.zeros((end - start, channels), dtype="float32")
            overlap = cursor - start
            if overlap and previous is not None:
                if overlap > len(previous):
                    raise DubError("音频检查的时间窗起点倒序。")
                block[:overlap] = previous[-overlap:]
            data = read_block(end - cursor)
            block[overlap : overlap + len(data)] = data
            if len(data) < end - cursor and end - total > rate // 3:
                raise DubError("音轨提前结束，请核对封装时长。")
            cursor, previous = end, block
            yield block[:, 0] if channels == 1 else block
        if levels is not None:
            while len(read_block(65536)):
                pass
            levels.update(peak=peak, dbfs=10 * np.log10(energy / max(1, total * channels) + 1e-12))


def programme_levels(path):
    """Measure the decoded first track, including the last partial 100 ms block."""
    # Flush both a partial 100 ms block and the oversampling filter delay.
    # Keep I and LRA from the last complete block before this zero padding.
    measured, previous, current = {}, {}, {}
    with ff_stream(
        "-i",
        path,
        "-map",
        "0:a:0",
        "-af",
        "apad=pad_dur=0.2,ebur128=peak=true:metadata=1,ametadata=print:file=-",
        "-f",
        "null",
        "-",
    ) as stream:
        for line in stream:
            if line.startswith(b"frame:"):
                measured, previous, current = previous, current, {}
            key, _, value = line.partition(b"=")
            if key in (b"lavfi.r128.I", b"lavfi.r128.LRA", b"lavfi.r128.true_peak"):
                current[key] = float(value)
    peak = current.get(b"lavfi.r128.true_peak", 0)
    if peak <= 0 or not math.isfinite(peak):
        raise DubError("未测到有效的成片真峰值。")
    integrated = measured.get(b"lavfi.r128.I", -70)
    return dict(
        integrated_lufs=round(integrated, 2) if integrated > -70 else None,
        range_lu=round(measured.get(b"lavfi.r128.LRA", 0), 2),
        true_peak_dbtp=round(20 * math.log10(peak), 2),
    )


def mix_sync(timeline, pcm, lines, levels=None):
    """Match absolute 48 kHz speech windows against the decoded stereo mix."""
    import numpy as np
    from scipy.signal import correlate

    margin = SR // 3
    spans = []
    for row in lines:
        start = row["start"] * (SR // 1000)
        end = min(row["speech_end"] * (SR // 1000), len(timeline))
        if end <= start:
            raise DubError("配音没有可对齐的语音窗口。")
        if end - start > 2 * SR:
            step = SR // 100
            span = samples(timeline, start, start + ((end - start) // step) * step)
            energies = (span.reshape(-1, step) ** 2).sum(axis=1)
            index = int(np.argmax(np.convolve(energies, np.ones(200), mode="valid")))
            start += index * step
            end = start + 2 * SR
        spans.append((start - margin, end + margin))
    if isinstance(pcm, np.ndarray):
        stereo = pcm.reshape(-1, 2)
        windows = (
            np.pad(stereo[max(0, a) : b], ((max(0, -a), max(0, b - len(stereo))), (0, 0)))
            for a, b in spans
        )
    else:
        windows = audio_windows(pcm, spans, rate=SR, channels=2, levels=levels)
    offsets, scores = [], []
    for (a, b), window in zip(spans, windows, strict=True):
        ref = samples(timeline, a + margin, b - margin)
        search = window.mean(axis=1)
        cc = correlate(search, ref, mode="valid", method="fft")
        # Use the energy of each shifted excerpt, not just the strongest peak.
        energy = np.cumsum(np.r_[0.0, search.astype("float64") ** 2])
        ref_power = max(float(np.dot(ref, ref)), 1e-9)
        scale = np.sqrt(np.maximum(energy[len(ref) :] - energy[: -len(ref)], ref_power * 1e-6))
        coefficients = cc / (scale * ref_power**0.5)
        index = int(np.argmax(coefficients))
        similarity = min(1.0, coefficients[index])
        offsets.append(1000 * (index - margin) / SR)
        scores.append(float(similarity))
    return dict(
        windows=len(offsets),
        offset_ms=describe(offsets, 3),
        abs_offset_ms=describe([abs(x) for x in offsets], 3),
        normalized_correlation=describe(scores, 4),
    )


def video_pts(path, stream="v:0"):
    """Presentation order, excluding preroll packets marked discard by the demuxer."""
    import numpy as np

    def values():
        for pts, _, _ in video_packets(path, stream):
            if pts is None:
                raise DubError("视频帧缺少显示时间戳。", kind="media")
            yield pts * 1000

    times = np.fromiter(values(), dtype="float64")
    if not len(times) or not np.isfinite(times).all():
        raise DubError("未获得有效视频时间戳。", kind="media")
    times.sort()
    return times


def check_timing(job):
    import numpy as np

    source = video_pts(job.source, job.info["video"])
    target = video_pts(job.mp4)
    if len(source) != len(target):
        raise DubError(f"视频包数量变化，原片 {len(source)}，成片 {len(target)}。", kind="media")
    errors = np.abs(target - (source - source[0]))
    if errors.max() > 2:
        i = int(np.argmax(errors))
        raise DubError(f"第 {i + 1} 帧相对源时间偏移 {errors[i]:.3f} ms。", kind="media")
    return target, dict(
        frames=len(source),
        first_ms=round(float(target[0]), 3),
        max_abs_error_ms=round(float(errors.max()), 3),
    )


def frame_numbers(path, pages, times=None):
    if times is None:
        times = video_pts(path)
    nums = []
    for page in pages:
        # libass tests start <= PTS < end on the serialized event clock.
        a = bisect.bisect_left(times, ass_time_ms(page.start))
        b = bisect.bisect_left(times, ass_time_ms(page.end))
        if b <= a:
            raise DubError(f"第 {page.index} 条字幕短于一个视频帧。")
        nums.append((a + b - 1) // 2)
    return nums


def _selector(ids):
    """FFmpeg evaluates only one branch of if(). Keep comparisons logarithmic."""
    if len(ids) <= 6:
        return "+".join(f"eq(n,{n})" for n in ids)
    mid = len(ids) // 2
    return f"if(lt(n,{ids[mid]}),{_selector(ids[:mid])},{_selector(ids[mid:])})"


def check_frames(movie, pages, layout, times=None):
    """One complete decode, with one isolated mask per language and visible page."""
    import numpy as np

    streams = probe(movie)["streams"]
    info = next(s for s in streams if s["codec_type"] == "video")
    w, h = info["width"], info["height"]
    roi = h if any(p.lift_pct > 20 for p in pages) else min(h, 2 * round(0.30 * h))
    if not pages:
        raise DubError("没有可验证的字幕。")
    ids = frame_numbers(movie, pages, times)
    crop = f"crop={w}:{roi}:0:{h - roi}"
    timed = [replace(p, start=i * 1000, end=(i + 1) * 1000) for i, p in enumerate(pages)]
    script, _ = ass(layout, timed)
    audio = (
        ["-map", "0:a", "-f", "null", "-"]
        if any(s["codec_type"] == "audio" for s in streams)
        else []
    )

    def check(directory, hw):
        scores = {"zh": [], "en": []}
        side, bottom, top = w, h, h
        with ExitStack() as stack:
            movie_reader = stack.enter_context(
                ff_stream(
                    *(["-hwaccel", "cuda"] if hw else []),
                    "-i",
                    movie.resolve(),
                    "-map",
                    "0:v:0",
                    "-/vf",
                    directory / "sample.vf",
                    "-fps_mode",
                    "passthrough",
                    "-pix_fmt",
                    "gray",
                    "-f",
                    "rawvideo",
                    "pipe:1",
                    *audio,
                )
            )
            masks = {
                lang: stack.enter_context(
                    ff_stream(
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=c=0x808080:s={w}x{h}:r=1:d={len(pages)}",
                        "-vf",
                        "ass=filename=captions.ass:fontsdir=fonts," + crop,
                        "-pix_fmt",
                        "gray",
                        "-f",
                        "rawvideo",
                        "pipe:1",
                        cwd=directory / lang,
                    )
                )
                for lang in scores
            }

            def frame(reader):
                data = reader.read(w * roi)
                if len(data) != w * roi:
                    raise CommandError("未能读出每屏的完整中间帧或字幕掩模。")
                return np.frombuffer(data, dtype="uint8").reshape(roi, w)

            for page in pages:
                visible = frame(movie_reader)
                for lang, reader in masks.items():
                    mask = frame(reader)
                    if not getattr(page, lang):
                        continue
                    white = mask > 222
                    black = mask < 49
                    if not white.any() or not black.any():
                        raise DubError(f"第 {page.index} 条 {lang} 缺少可辨认的文字或描边。")
                    yy, xx = np.nonzero(white | black)
                    side = min(side, int(xx.min()), w - 1 - int(xx.max()))
                    bottom = min(bottom, roi - 1 - int(yy.max()))
                    top = min(top, h - roi + int(yy.min()))
                    score = min(
                        float((visible[white] > 162).mean()), float((visible[black] < 125).mean())
                    )
                    if score < 0.86:
                        raise DubError(
                            f"第 {page.index} 条 {lang} 的实帧验证未通过，匹配度 {score:.3f}"
                        )
                    scores[lang].append(score)
            if movie_reader.read(1) or any(m.read(1) for m in masks.values()):
                raise DubError("抽帧数量与字幕屏数不同。")
        if min(side, bottom, top) < 1:
            raise DubError("字幕碰到视频边缘。")
        return {
            k: {"checked": len(v), "min_pixel_match": round(min(v), 5) if v else None}
            for k, v in scores.items()
        } | {
            "min_side_px": side,
            "min_bottom_px": bottom,
            "min_top_px": top,
            "decoder": "NVDEC" if hw else "software",
        }

    with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as name:
        directory = Path(name)
        # Read the filter graph from a file, avoiding ARG_MAX on long recordings.
        (directory / "sample.vf").write_text(f"select='{_selector(ids)}',{crop}", encoding="utf-8")
        for lang in ("zh", "en"):
            alone = (
                "\n".join(
                    s
                    for s in script.splitlines()
                    if not s.startswith("Dialogue:") or f",{lang.upper()},," in s
                )
                + "\n"
            )
            (directory / lang).mkdir()
            prepare_files(directory / lang, layout, alone)
        if engine_device() == "cuda":
            try:
                return check(directory, True)
            except CommandError:
                pass
        return check(directory, False)


def check_captions(job, zh, times, video_sha256):
    tag = read(job.cache / "mux.json", {})
    if tag.get("file", {}).get("sha256") != video_sha256:
        raise DubError("成片与生成记录不同。")
    if job.cfg["subtitles"] == "existing":
        if tag.get("captions") is not None:
            raise DubError("字幕模式已更改，请重新合成。")
        return None
    layout, pages, script, lines = compose(job, zh)
    if tag.get("captions") != digest(script, layout.zh.hash, layout.en.hash):
        raise DubError("原稿、字体或布局已经修改。请重新合成。")
    return dict(
        pages=len(pages),
        max_lines=lines,
        unpaired=sorted({p.index for p in pages if not p.en}),
        pixels=check_frames(job.mp4, pages, layout, times),
    )


def verify(job, example=None):
    import numpy as np
    import soundfile as sf

    result = {}
    out = probe(job.mp4)
    tracks = validate_tracks(out, job)
    video = next(x for x in out["streams"] if x["codec_type"] == "video")
    audio = next(x for x in out["streams"] if x["codec_type"] == "audio")
    if sha(job.source) != job.cfg["sha256"]:
        raise DubError("原片已变化。")
    if example:
        result["example"] = example_info(job, example)
    en, zh = read_srt(job.en, job.duration), read_srt(job.zh, job.duration)
    report = checked_report(job, timeline=True)
    files = report["files"]
    result.update(edition=job.run.name, video_sha256=files["dubbed.mp4"])
    times, result["frame_timing"] = check_timing(job)
    captions = check_captions(job, zh, times, files["dubbed.mp4"])
    if captions:
        result["decoder"] = captions["pixels"].pop("decoder")
    else:
        decode = ("-i", job.mp4, "-map", "0:v:0", "-map", "0:a", "-f", "null", "-")
        if engine_device() == "cuda":
            try:
                ff("-hwaccel", "cuda", *decode)
                result["decoder"] = "NVDEC"
            except CommandError:
                pass
        if "decoder" not in result:
            ff(*decode)
            result["decoder"] = "software"
    if job.cfg["keep_original"] and job.info["copy_audio"]:

        def packets(path, idx):
            return ff(
                "-i", path, "-map", idx, "-c", "copy", "-f", "hash", "-hash", "sha256", "pipe:1"
            )

        if packets(job.source, f"0:{job.info['audio']}") != packets(job.mp4, "0:a:1"):
            raise DubError("保留的原声与所选片源音轨不一致。")
        result["original_audio_identical"] = True
    if example:
        result.update(english_evidence(job, example, en))
        if example == "ten-minutes":
            result["original_music"] = intro_audio(job)
    with sf.SoundFile(job.cache / "mandarin.wav") as timeline:
        fs = timeline.samplerate
        if fs != SR or timeline.channels != 1 or len(timeline) != round(job.duration * fs / 1000):
            raise DubError("不正确的时间轴长度。")
        if len(report["lines"]) != len(zh):
            raise DubError("质检清单与字幕条数不符。")
        starts, ends, speeds, mismatches = [], [], [], []
        qc_edits = qc_units = 0
        for i, (row, cue) in enumerate(zip(report["lines"], zh)):
            if row["chinese"] != cue.text or cue.start != row["start"] or cue.end != row["end"]:
                raise DubError("中文字幕已手改，请先重新合成。")
            t0, t1 = cue.start, row["speech_end"]
            if t1 > (zh[i + 1].start if i + 1 < len(zh) else job.duration):
                raise DubError(f"第 {i + 1} 条音频与后续重叠。")
            x = samples(timeline, int(fs * t0 / 1000), int(fs * t1 / 1000))
            step = fs // 100
            rms = np.sqrt((x[: len(x) // step * step].reshape(-1, step) ** 2).mean(axis=1))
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
        levels = {}
        sync = mix_sync(timeline, job.mp4, report["lines"], levels)
    result.update(
        full_decode=True,
        decoded_mix_sync=sync,
        video_payload_identical=video_hash(job.source) == video_hash(job.mp4),
        video_s=float(video["duration"]),
        audio_s=float(audio["duration"]),
        original_audio_ms=tracks["original_ms"],
        captions=captions,
        subtitle_tracks=0,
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
        audio_rms_dbfs=round(float(levels["dbfs"]), 2),
        audio_peak=round(levels["peak"], 5),
        programme_levels=programme_levels(job.mp4),
        sha256={
            "video": files["dubbed.mp4"],
            "zh_srt": files["zh.srt"],
            "source": job.cfg["sha256"],
        },
    )
    if (
        result["decoded_mix_sync"]["abs_offset_ms"]["p95"] > 40
        or (example and len(en) != len(zh))
        or abs(result["video_s"] - job.duration / 1000) > 0.04
        or abs(result["audio_s"] - job.duration / 1000) > 0.04
    ):
        raise DubError("混音同步、时长或样例中英文覆盖检查未通过。")
    return result


def speaker_similarity(job):
    """A rough comparison, never a percentage of speaker identity or translation quality."""
    import numpy as np
    from lecturedub_zh.speech_backend import speaker_encoder

    embed = speaker_encoder()
    reference = embed(
        np.frombuffer(
            ff(
                "-i",
                job.reference,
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
    )
    samples = []
    rows = [
        r
        for r in read(job.path / "review.json")["lines"]
        if r["end"] - r["start"] >= 2000 and r["fitted_ms"] >= 2000
    ]
    english = audio_windows(job.voice, ((r["start"] * 16, r["end"] * 16) for r in rows))
    mandarin = audio_windows(job.mp4, ((r["start"] * 16, r["speech_end"] * 16) for r in rows))
    for en, zh in zip(english, mandarin, strict=True):
        original, dub = embed(en), embed(zh)
        samples.append((float(original @ reference), float(dub @ reference), float(original @ dub)))
    return _speaker_report(rows, samples)


def _speaker_report(rows, samples):
    if not samples:
        raise DubError("没有至少两秒的有效片段。")
    x, y, z = zip(*samples)
    return dict(
        model="3D-Speaker CAM++ zh_en",
        segments=len(samples),
        original_to_reference=describe(x, 4),
        dubbed_to_reference=describe(y, 4),
        paired=describe(z, 4),
        lines=[
            dict(
                index=row["index"],
                start_ms=row["start"],
                original_ms=row["end"] - row["start"],
                fitted_ms=row["fitted_ms"],
                original_to_reference=round(original, 4),
                dubbed_to_reference=round(dub, 4),
                paired=round(pair, 4),
            )
            for row, (original, dub, pair) in zip(rows, samples, strict=True)
        ],
    )


if __name__ == "__main__":
    from scripts.sample import CUTS

    p = argparse.ArgumentParser()
    p.add_argument("job", type=Path)
    p.add_argument("--example", choices=[name for name, _, _ in CUTS])
    p.add_argument("--speaker", action="store_true")
    args = p.parse_args()
    local_environment()
    deny_ip()
    with exclusive(ROOT / "work/dub.lock"), locked(args.job.resolve()):
        job = latest(args.job.resolve())
        data = verify(job, args.example)
        if args.speaker:
            data["voice_similarity"] = speaker_similarity(job)
        write(job.path / "verification.json", data)
        print(json.dumps(data, ensure_ascii=False, indent=2))
