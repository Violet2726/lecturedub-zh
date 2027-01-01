"""Pitch-preserving fit per cue, absolute sample positions, then a single mux."""

from __future__ import annotations

import tempfile
import wave

from .common import (
    ROOT,
    THREADS,
    SR,
    MIN_TEMPO,
    AUDIO_TOLERANCE_MS,
    media_number,
    media_count,
    DubError,
    Job,
    atomic,
    checked_audio,
    digest,
    ff,
    failure_kind,
    file_identity,
    probe,
    progress,
    read,
    record,
    valid,
    video_input,
    write,
)
from .captions import compose, prepare_files
from .subtitles import Cue, read_srt
from .synthesize import metadata, recording, wav
from .review import annotate
from .translate import read_origin

FIT = "speech-wsola-48-pause-v2"
MUX = "dub-aac48-video-origin-v3"
# About 2 dB of sample headroom before lossy encoding. The decoded true
# peak still depends on programme content and is measured by verify.py.
LIMITER = "alimiter=limit=0.80:attack=5:release=60:level=0:latency=1"


def _retime(x, speed):
    """Time-domain overlap-add keeps speech pitch and avoids spectral smearing."""
    if speed == 1:
        return x.copy()
    import av
    import numpy as np

    # One frame per cue. Flushing is essential for the final analysis window.
    # Above 2x split the tempo so neither pass skips input samples.
    pcm = np.pad(x, (0, SR // 32)).astype("float32", copy=False)
    frame = av.AudioFrame.from_ndarray(pcm[None, :], format="flt", layout="mono")
    frame.sample_rate = SR
    frame.pts = 0
    parts = []
    try:
        graph = av.filter.Graph()
        graph.threads = 1
        factors = [speed] if speed <= 2 else [speed**0.5] * 2
        graph.link_nodes(
            graph.add_abuffer(format="flt", layout="mono", sample_rate=SR),
            *(graph.add("atempo", f"{f:.8f}") for f in factors),
            graph.add("abuffersink"),
        )
        graph.configure()
        graph.push(frame)
        graph.push(None)
        while True:
            try:
                parts.append(graph.pull().to_ndarray().reshape(-1))
            except av.error.EOFError:
                break
    except av.error.FFmpegError as exc:
        raise DubError(f"配音变速失败。{exc}", kind="media") from exc
    if not parts:
        raise DubError("变速后没有可用的音频。", kind="media")
    return np.concatenate(parts)


def _level(x):
    import numpy as np

    if len(x) < 480 or not np.isfinite(x).all() or np.abs(x).max() < 0.001:
        raise DubError("变速结果没有有效声音。请延长对应字幕时段或缩短台词。")
    windows = x[: len(x) // 480 * 480].reshape(-1, 480)
    rms = np.sqrt((windows**2).mean(axis=1))
    active = rms[rms > rms.max() * 0.065]
    target = 10 ** (-19 / 20)
    level = float(np.sqrt(np.mean(active**2)))
    x *= min(target / max(0.0001, level), 0.90 / np.abs(x).max())
    fade = min(len(x) // 4, SR // 125)
    x[:fade] *= np.linspace(0, 1, fade, dtype="float32")
    x[-fade:] *= np.linspace(1, 0, fade, dtype="float32")
    return x


def _quiet_spans(x):
    import numpy as np

    step = SR // 100
    if len(x) < step * 40:
        return ()
    frames = x[: len(x) // step * step].reshape(-1, step)
    rms = np.sqrt((frames**2).mean(axis=1))
    threshold = max(0.00025, min(0.010, float(rms.max()) * 0.027))
    quiet = (rms < threshold) & (np.max(np.abs(frames), axis=1) < threshold * 5)
    spans = np.flatnonzero(np.diff(np.r_[0, quiet, 0])).reshape(-1, 2)
    return [(int(a) * step, int(b) * step) for a, b in spans if a > 0 and b < len(quiet)]


def _lengthen_pauses(x, samples):
    """Spend spare time only at an existing quiet break, never mid-phoneme."""
    import numpy as np

    spare = int((samples - 0.45 * SR) * MIN_TEMPO) - len(x)
    if spare < 0.18 * SR:
        return x
    pauses = []
    for a, b in _quiet_spans(x):
        if a < SR // 8 or len(x) - b < SR // 8 or b - a < 0.07 * SR:
            continue
        capacity = int(min(0.11 * SR, (b - a) * 0.8, 0.36 * SR - (b - a)))
        if capacity >= 0.02 * SR:
            pauses.append(((a + b) // 2, capacity))
    if not pauses:
        return x
    fraction = min(1.0, min(spare, len(x) * 0.09) / sum(n for _, n in pauses))
    edge = SR // 200
    fade = np.linspace(0, 1, edge, dtype="float32")
    parts = []
    pos = 0
    for mid, n in pauses:
        n = int(n * fraction)
        if n < edge:
            continue
        parts.extend(
            (
                x[pos : mid - edge],
                x[mid - edge : mid] * (1 - fade),
                np.zeros(n, dtype="float32"),
                x[mid : mid + edge] * fade,
            )
        )
        pos = mid + edge
    return np.concatenate([*parts, x[pos:]])


def shorten_pauses(x, samples):
    """Shorten only the middle of sustained near-silence, before changing tempo.

    The speech on either side stays intact. Keep ordinary breaths and pauses, and
    only remove extra silence from shorter pauses when the cue needs speedup.
    """
    import numpy as np

    spans = _quiet_spans(x)
    ranges = []
    excess = len(x) - samples
    for a, b in sorted(spans, key=lambda ab: int(ab[0] - ab[1])):
        duration = b - a
        if duration >= SR * 0.90:
            target = int(SR * 0.36)
        elif excess > samples * 0.35 and duration >= SR * 0.23:
            target = int(SR * 0.17)
        elif excess > samples * 0.10 and duration >= SR * 0.52:
            target = int(SR * 0.28)
        else:
            continue
        # Crossfade in the silence, well beyond the bordering phonemes.
        removed = duration - target
        start = int(a + target // 2)
        ranges.append((start, start + removed))
        excess -= removed
    if not ranges:
        return x
    pos = 0
    chunks = []
    width = SR // 125
    fade = np.linspace(0, 1, width, endpoint=True, dtype="float32")
    for a, b in sorted(ranges):
        chunks.append(x[pos : a - width])
        chunks.append(x[a - width : a] * (1 - fade) + x[b - width : b] * fade)
        pos = b
    chunks.append(x[pos:])
    return np.concatenate(chunks)


def fit(x, samples):
    """Ensure the end never overlaps the next line. Never chop off a word."""
    if samples < int(SR * 0.15):
        raise DubError("可用时间不到 150 毫秒，请延长字幕时段。")
    if samples >= len(x):
        # Allow an ordinary pause instead of stretching every syllable.
        target = max(len(x), samples - int(SR * 0.45))
        speed = max(MIN_TEMPO, len(x) / target)
    else:
        speed = (len(x) + SR // 32) / max(samples - SR * 0.006, 1)
    if speed > 4:
        raise DubError("台词过长，需要超过 4 倍速。请缩短或拆分该条字幕并调整时间。")
    y = _retime(x, speed)
    for _ in range(3):
        if len(y) <= samples:
            break
        speed *= (len(y) + SR // 100) / samples
        if speed > 4:
            break
        y = _retime(x, speed)
    if len(y) > samples:
        raise DubError("变速后的音频仍然过长，请调整对应的字幕时长。")
    return _level(y), round(len(x) / max(1, len(y)), 3)


def _budget(item, next_start, raw_ms):
    # Spend part of a gap only when overlong. Keep an audible break and an
    # absolute start for the next utterance, even after thousands of lines.
    length = item["end"] - item["start"]
    gap = max(0, next_start - item["end"])
    slack = min(180, gap // 2)
    if raw_ms > 1.35 * (length + slack):
        slack = min(280, gap - min(110, gap // 2))
    return length + min(max(0, raw_ms - length), slack)


def _prepare(job, item, audio, budget):
    import soundfile as sf

    raw, rate = sf.read(recording(wav(job, item), audio), dtype="float32")
    if rate != SR or raw.ndim != 1:
        raise DubError("配音音频格式不匹配。")
    samples = round(budget * SR / 1000)
    prepared = shorten_pauses(raw, samples)
    return prepared, samples, len(raw)


def projected_timing(job, item, meta, next_start):
    """Measure pauses against this edit without stretching or caching the take."""
    budget = _budget(item, next_start, meta["ms"])
    prepared, _, _ = _prepare(job, item, meta["audio"], budget)
    return dict(prepared_ms=round(len(prepared) * 1000 / SR), budget_ms=budget)


def _line(job, item, next_start):
    import soundfile as sf

    meta = metadata(job, item)
    if not meta or item.get("qc") and item["qc"].get("recording") != meta["audio"]["sha256"]:
        raise DubError("录音与朗读稿或回听结果不符，请重新生成。", kind="cache")
    budget = _budget(item, next_start, meta["ms"])
    key = digest(FIT, meta["audio"]["sha256"], budget)
    folder = job.cache_dir("aligned")
    out, tag = folder / (key + ".wav"), folder / (key + ".json")
    prev = read(tag, {})
    checksum = prev.pop("digest", None)
    if prev.get("key") == key and checksum == digest(prev) and valid(out, prev.get("audio")):
        return out, prev, False
    prepared, samples, original = _prepare(job, item, meta["audio"], budget)
    if len(prepared) == original:
        prepared = _lengthen_pauses(prepared, samples)
    y, ratio = fit(prepared, samples)
    with atomic(out) as tmp:
        sf.write(tmp, y, SR, subtype="PCM_16")
    info = dict(
        key=key,
        raw_ms=meta["ms"],
        pause_removed_ms=round(max(0, original - len(prepared)) * 1000 / SR),
        pause_added_ms=round(max(0, len(prepared) - original) * 1000 / SR),
        fitted_ms=round(len(y) * 1000 / SR),
        samples=len(y),
        speed=ratio,
        audio=record(out),
    )
    write(tag, dict(info, digest=digest(info)))
    return out, info, True


def _timeline(job, lines):
    total = job.duration * (SR // 1000)

    def silence(writer, n):
        if n < 0:
            raise DubError("时间轴重叠。")
        while n > 0:
            block = min(n, SR * 5)
            writer.writeframesraw(bytes(2 * block))
            n -= block

    dest = job.work / ".cache/mandarin.wav"
    with atomic(dest) as tmp, wave.open(str(tmp), "wb") as writer:
        writer.setparams((1, 2, SR, total, "NONE", "not compressed"))
        for start, path, expected in lines:
            silence(writer, start * (SR // 1000) - writer.tell())
            with wave.open(recording(path, expected), "rb") as clip:
                writer.writeframesraw(clip.readframes(clip.getnframes()))
        silence(writer, total - writer.tell())
    return record(dest)


def _preview(job):
    """Put the source picture and fitted voice on one seekable clock without encoding."""
    path = job.work / ".cache/preview.mkv"
    with atomic(path) as tmp:
        ff(
            *video_input(job.source, job.info),
            "-i",
            job.result(".cache/mandarin.wav"),
            "-map",
            f"0:{job.info['video']}",
            "-map",
            "1:a:0",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-c",
            "copy",
            "-avoid_negative_ts",
            "disabled",
            "-metadata:s:a:0",
            "language=zho",
            tmp,
        )
        job.ensure_current()
    return record(path)


def align(job: Job):
    items = read(job.run / "selected.json")
    zh = read_srt(job.zh, job.duration)
    if [Cue(it["start"], it["end"], it["text"]) for it in items] != zh:
        raise DubError("运行期间字幕已被修改，请重新执行。已完成的语音会被复用。")
    en = read_srt(job.en, job.duration)
    from .captions import paired

    pairs = list(paired(zh, en))
    checks = read_origin(job).get("checks")
    aligned, report, generated = [], [], []
    for i, item in enumerate(items):
        next_start = items[i + 1]["start"] if i + 1 < len(items) else job.duration
        try:
            path, info, fresh = _line(job, item, next_start)
        except DubError as exc:
            raise DubError(f"字幕第 {i + 1} 条：{exc}", kind=exc.kind) from exc
        if fresh:
            generated.append(i + 1)
        aligned.append((item["start"], path, info["audio"]))
        english = pairs[i].en
        row = annotate(item, english, job.cfg.get("glossary", {}), info, checks=checks)
        report.append(row)
        progress("对齐", i + 1, len(items))
    mix_key = digest([(t, a["sha256"]) for t, _, a in aligned], job.duration)
    tag = job.cache / "alignment.json"
    last = read(tag, {})
    reuse = last.get("key") == mix_key and valid(
        job.result(".cache/mandarin.wav"), last.get("file")
    )
    if not reuse:
        last = dict(key=mix_key, file=_timeline(job, aligned))
        write(job.work / ".cache/alignment.json", last)
    flags = [r["index"] for r in report if r["notes"]]
    metrics = dict(video_ms=job.duration, count=len(items), review=flags, lines=report)
    write(job.run / "review.json", metrics, durable=True)
    preview = None
    if job.cfg.get("stop_after") == "align" and "studio_options" in job.cfg:
        preview = _preview(job)
    return dict(
        summary=f"新对齐 {len(generated)}/{len(items)} 条，建议复核 {len(flags)} 条",
        generated=len(generated),
        generated_lines=generated,
        preview=preview,
        reused_timeline=bool(reuse),
        proof=digest(metrics, last["file"], preview),
        shortened_pauses={
            r["index"]: r["pause_removed_ms"] for r in report if r["pause_removed_ms"]
        },
        review=flags,
        total=len(items),
        cached=not generated,
    )


def _encode(job, tmp, backend, directory, burn):
    """Mix once. Copy compatible streams whenever their content is unchanged."""
    args = [*video_input(job.source, job.info), "-i", job.result(".cache/mandarin.wav")]
    if backend == "nvdec+nvenc":
        args[:0] = ["-hwaccel", "cuda"]
    graph = "[1:a]aresample=48000,pan=stereo|c0=c0|c1=c0[voice];"
    current = "[voice]"
    extra = 2
    if not job.cfg["no_separate"]:
        args += ["-i", job.music]
        graph += (
            f"[2:a]aresample=48000,volume={job.cfg['bg_db']:.3f}dB[music];"
            "[voice][music]amix=inputs=2:duration=first:normalize=0[mix];"
        )
        current, extra = "[mix]", 3
    video = f"0:{job.info['video']}"
    if backend == "remux":
        # Only take video from the verified render. Both audio tracks must
        # come from their original sources, never a previous AAC mix.
        args += video_input(job.mp4, {})
        video = f"{extra}:v:0"
        extra += 1
    second = []
    if job.cfg["keep_original"]:
        if job.info["copy_audio"]:
            second = ["-map", f"0:{job.info['audio']}", "-c:a:1", "copy"]
        else:
            args += ["-i", job.cache / "source.flac"]
            second = ["-map", f"{extra}:a:0", "-c:a:1", "aac", "-b:a:1", "192k"]
        second += [
            "-metadata:s:a:1",
            f"language={job.info['audio_language']}",
            "-metadata:s:a:1",
            "handler_name=Original",
            "-disposition:a:1",
            "0",
        ]
    graph += current + LIMITER + "[out]"
    args += [
        "-filter_complex",
        graph,
        "-map",
        video,
        "-map",
        "[out]",
        *second,
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-c:a:0",
        "aac",
        "-b:a:0",
        "192k",
        "-ar:a:0",
        "48000",
        "-disposition:a:0",
        "default",
        "-metadata:s:a:0",
        "language=zho",
        "-metadata:s:a:0",
        "handler_name=中文 · AI 配音",
        "-metadata",
        "comment=AI-generated Mandarin dub / LectureDub-ZH",
    ]
    if job.info.get("copyright"):
        args += ["-metadata", "copyright=" + job.info["copyright"]]
    if backend in ("copy", "remux"):
        args += ["-c:v", "copy"]
        if backend == "copy" and (lead := job.info.get("decode_lead")):
            count, step = lead
            args += [
                "-bsf:v",
                f"setts=pts=PTS:dts='if(lt(N,{count}),(N-{count})*{step:.9f}/TB,DTS)'",
            ]
    else:
        if backend in ("nvdec+nvenc", "nvenc"):
            args += ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", 17, "-b:v", 0]
        else:
            args += ["-c:v", "libx264", "-preset", "veryfast", "-threads:v", THREADS, "-crf", 18]
        vf = "setpts=PTS-STARTPTS,pad=ceil(iw/2)*2:ceil(ih/2)*2"
        if burn:
            vf += ",ass=filename=captions.ass:fontsdir=fonts"
        args += [
            "-vf",
            vf,
            "-pix_fmt",
            "yuv420p",
            "-fps_mode",
            "passthrough",
            "-enc_time_base:v",
            "filter",
        ]
    ff(*args, "-movflags", "+faststart", tmp.resolve(), cwd=directory)


def _validate(path, job):
    return validate_tracks(probe(path), job)


def validate_tracks(meta, job):
    """A container duration is the longest track, not proof of any individual track."""
    streams = meta.get("streams") if isinstance(meta, dict) else None
    if not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
        raise DubError("输出轨道信息不完整。", kind="media")
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    expected = ["zho"]
    if job.cfg["keep_original"]:
        language = job.info.get("audio_language")
        if not language:
            raise DubError("缺少原声音轨的语言记录，请重新生成后再交付。", kind="media")
        expected.append(language)
    if len(video) != 1 or len(streams) != len(audio) + 1 or not video[0].get("codec_name"):
        raise DubError("输出必须为一条视频轨及指定音轨。", kind="media")
    if len(audio) != len(expected):
        raise DubError("输出音轨数量与生成设置不同。", kind="media")
    for i, (track, language) in enumerate(zip(audio, expected, strict=True)):
        tags, flags = track.get("tags"), track.get("disposition")
        if not (
            isinstance(tags, dict)
            and tags.get("language") == language
            and isinstance(flags, dict)
            and flags.get("default") == int(i == 0)
        ):
            raise DubError("输出音轨或默认中文音轨设置不正确。", kind="media")

    starts, durations = [], {}
    labels = ["video", "zho"]
    if len(expected) == 2:
        labels.append(f"original ({expected[1]})")
    for name, track in zip(labels, video + audio, strict=True):
        start = media_number(track.get("start_time"), name + ".start_time")
        length = media_number(track.get("duration"), name + ".duration")
        if start is None or abs(start * 1000) > 5:
            raise DubError(f"封装后 {name} 轨道起点缺失或偏移超过 5 ms。", kind="media")
        starts.append(round(start * 1000, 3))
        if length is None or length <= 0:
            raise DubError(f"无法核实 {name} 轨道时长。", kind="media")
        durations[name] = round(length * 1000)
        tolerance = 150 if name == "video" else AUDIO_TOLERANCE_MS
        if abs(durations[name] - job.duration) > tolerance:
            raise DubError(
                f"封装后 {name} 轨道为 {durations[name]} ms，预期 {job.duration} ms。",
                kind="media",
            )
    frames = media_count(video[0], "nb_frames", default=0)
    if job.info["frames"] and frames != job.info["frames"]:
        raise DubError(f"输出帧数 {frames} 与原片不一致。", kind="media")
    return dict(
        video_ms=durations["video"],
        audio_ms=durations["zho"],
        original_ms=durations[labels[2]] if len(labels) == 3 else None,
        stream_start_ms=starts,
        frames=frames,
        codec=video[0]["codec_name"],
        audio_tracks=len(audio),
    )


def mux(job: Job):
    zh = read_srt(job.zh, job.duration)
    chosen = read(job.run / "selected.json")
    if [Cue(x["start"], x["end"], x["text"]) for x in chosen] != zh:
        raise DubError("运行期间字幕已变化，请再次运行。")
    burn = job.cfg["subtitles"] == "bilingual"

    def state():
        paths = [job.mp4]
        if burn:
            paths.append(job.path / "subtitle-layout.json")
        return [file_identity(p) if p.exists() else None for p in paths]

    previous = state()
    caption_key = None
    detail = {}
    if burn:
        layout, pages, script, lines = compose(job, zh)
        caption_key = digest(script, layout.zh.hash, layout.en.hash)
        detail = dict(
            pages=len(pages), max_lines=lines, unpaired=sorted({p.index for p in pages if not p.en})
        )
    picture = digest(MUX, job.cfg["sha256"], job.info, caption_key)
    # A separation recipe alone does not identify the samples in the mix.
    audio = {}
    if not job.cfg["no_separate"]:
        audio[job.music] = read(job.cache / "separate.json", {}).get("background")
    if job.cfg["keep_original"] and not job.info["copy_audio"]:
        audio[job.cache / "source.flac"] = read(job.cache / "extract.json", {}).get("source")
    key = digest(
        picture,
        LIMITER,
        read(job.result(".cache/alignment.json")),
        {path.name: info for path, info in audio.items()},
        None if job.cfg["no_separate"] else job.cfg["bg_db"],
        job.cfg["keep_original"],
    )
    tag = job.cache / "mux.json"
    old = read(tag, {})
    ready = old.get("picture") == digest(picture, old.get("file")) and valid(
        job.mp4, old.get("file")
    )

    def check_inputs():
        # The controller rehashes the input at the edition switch.
        job.ensure_current()
        if previous != state():
            raise DubError(
                "封装期间成片或字幕布局已变化，保留现有文件。请重新运行。", kind="conflict"
            )

    if ready and old.get("key") == key:
        try:
            media = _validate(job.mp4, job)
        except DubError as exc:
            if failure_kind(exc) != "media":
                raise
            ready = False
        else:
            check_inputs()
            return dict(summary="成片已是最新", cached=True, media=media, **detail)
    for path, expected in audio.items():
        checked_audio(path, expected)
    backends = ["libx264"]
    if job.cfg.get("engine_device") != "cpu":
        backends[:0] = ["nvdec+nvenc", "nvenc"]
    if not burn and job.info["codec"] in {"h264", "hevc", "mpeg4", "av1"}:
        backends.insert(0, "copy")
    elif ready:
        backends.insert(0, "remux")
    fallbacks = []
    movie = job.work / "dubbed.mp4"
    with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as directory, atomic(movie) as tmp:
        if burn:
            prepare_files(directory, layout, script)
        for backend in backends:
            try:
                _encode(job, tmp, backend, directory, burn)
                media = _validate(tmp, job)
                break
            except DubError as exc:
                if backend == backends[-1] or failure_kind(exc) in (
                    "disk_full",
                    "permission",
                    "io",
                    "timeout",
                    "process",
                ):
                    raise
                fallbacks.append({"backend": backend, "error": str(exc)})
        check_inputs()
    output = record(movie)
    write(
        job.work / ".cache/mux.json",
        dict(
            key=key, file=output, picture=digest(picture, output), media=media, captions=caption_key
        ),
    )
    label = f"双语字幕 {len(pages)} 屏" if burn else "沿用原片字幕"
    return dict(
        summary=f"中文配音，{label}，{backend}",
        copied_video=backend == "copy",
        copied_original=job.cfg["keep_original"] and job.info["copy_audio"],
        backend=backend,
        fallbacks=fallbacks,
        media=media,
        cached=False,
        **detail,
    )
