"""One request per local pipe. Media, revisions and quality checks belong to the engine."""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import traceback
import wave

from . import __version__
from . import cli
from .common import (
    CODE,
    ROOT,
    DubError,
    Job,
    atomic,
    digest,
    failure_kind,
    ff,
    notify,
    read,
    reading_fingerprint,
    sha,
    source_info,
    valid,
    write,
)
from .language import read_overrides, spoken
from .offline import deny_ip, local_environment, exclusive
from .paths import local_path
from .review import _draft, _source_timing, checked_report
from .subtitles import Cue, has_text, overlaps, parse_srt, read_srt, srt


def latest(folder: Path) -> Job:
    """Only use files under the chosen task, never follow output paths from a run log."""
    identity = read(folder / "job.json", {})
    run = max(folder.glob("runs/*/config.json"), default=None)
    config = read(run, {}) if run else {}
    if not identity.get("sha256") or config.get("sha256") != identity["sha256"]:
        raise DubError("未找到完整的任务记录，请重新运行生成。", kind="cache")
    if run.is_symlink() or run.resolve().parent.parent.parent != folder:
        raise DubError("任务记录指向了其他目录。", kind="conflict")
    for name in ("en.srt", "zh.srt", "dubbed.mp4", "edits", ".cache", "runs", "job.json"):
        if (folder / name).is_symlink():
            raise DubError(f"工作文件 {name} 不能是链接。", kind="conflict")
    return Job({**config, "output": str(folder), "run": str(run.parent)})


def revision(job: Job):
    return digest(
        job.cfg["sha256"],
        reading_fingerprint(job.path),
        *(sha(p) if p.is_file() else None for p in (job.en, job.zh)),
    )


def require_revision(job, expected):
    if revision(job) != expected:
        raise DubError("工作稿已在其他窗口或程序中修改。请重载并核对草稿。", kind="conflict")


def save(job: Job, request):
    """Commit exactly one language. Never rewrite the other track by row number."""
    paths = {"en": job.en, "zh": job.zh}
    path = paths[request["track"]]
    before = request["revision"]
    require_revision(job, before)
    original = read_srt(path, job.duration)
    cues = []
    for i, row in enumerate(request["cues"], 1):
        cue = Cue(row["start"], row["end"], row["text"].strip())
        if (
            type(cue.start) is not int
            or type(cue.end) is not int
            or not 0 <= cue.start < cue.end <= job.duration
            or any(c in cue.text for c in ("\n", "\r", "\0", "-->"))
        ):
            raise DubError(f"第 {i} 句时间或文字格式有误，请使用单行字幕。")
        cues.append(cue)
    data = srt(cues)
    normalized = parse_srt(data, job.duration)
    if len(normalized) != len(cues):
        raise DubError("字幕条目不完整，请检查换行。")
    if normalized == original:
        return
    commit_edit(job, path, srt(normalized), before)


def save_spoken(job, request):
    before = request["revision"]
    require_revision(job, before)
    cues = read_srt(job.zh, job.duration)
    index = request["index"]
    if type(index) is not int or not 1 <= index <= len(cues):
        raise DubError("指定读稿的位置已变化，请重载工作稿。", kind="conflict")
    cue = cues[index - 1]
    edits = read_overrides(job)
    script = request["spoken"].strip()
    if not script or script == spoken(cue.text, job.cfg.get("readings")):
        if cue not in edits:
            return
        del edits[cue]
    else:
        if not script.isprintable() or not has_text(script):
            raise DubError("请输入一行可读文字。")
        if edits.get(cue) == script:
            return
        edits[cue] = script
    data = [dict(**key.json(), spoken=value) for key, value in edits.items()]
    commit_edit(
        job, job.path / "spoken.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n", before
    )


def commit_edit(job, path, data, before):
    with atomic(path) as tmp:
        tmp.write_bytes(data.encode("utf-8"))
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = job.path / "edits" / f"{stamp}-{path.name}"
        backup.parent.mkdir(exist_ok=True)
        if path.exists():
            with backup.open("xb") as f:
                f.write(path.read_bytes())
        require_revision(job, before)


def waveform(path):
    """A bounded speech envelope for editing, independent of inference and export."""
    if not path.is_file() or path.is_symlink():
        return ""
    try:
        with wave.open(str(path), "rb") as f:
            if f.getsampwidth() != 2 or f.getnchannels() != 1:
                return ""
            # Retain roughly 20 ms detail until the overview reaches 96 KiB.
            # Mean rectified level preserves quiet gaps that disappear in peak holds.
            limit = 96 * 1024
            width = max(320, (f.getnframes() + limit - 1) // limit)
            step = max(1, width // 32)
            levels = []
            while block := f.readframes(width * 128):
                pcm = memoryview(block).cast("h")
                for start in range(0, len(pcm), width):
                    group = pcm[start : start + width : step]
                    levels.append(sum(map(abs, group)) // len(group))
            if not levels:
                return ""
            # Scale the display, never the audio. Sparse attacks should not flatten speech.
            reference = sorted(levels)[int(0.995 * len(levels))] or max(levels) or 1
            display = bytes(round(255 * min(1.0, level / reference) ** 0.6) for level in levels)
            return base64.b64encode(display).decode()
    except (wave.Error, OSError, EOFError, TypeError, ValueError):
        return ""


def snapshot(job, *, include_waveform=True):
    """Return evidence and audio only for the exact edition under review."""
    token = revision(job)
    metrics = read(job.run / "metrics.json", {})
    status = metrics.get("status")
    stage, warning = "source", ""
    en = read_srt(job.en, job.duration) if job.en.exists() else []
    zh = read_srt(job.zh, job.duration) if job.zh.exists() else []
    report = None
    if en and zh:
        stage = "edited"
        script_matches = job.cfg.get("spoken_sha256") == reading_fingerprint(job.path)
        source_matches = read(job.run / "asr.json", {}).get("english_sha256") == sha(job.en)
        text_matches = read(job.run / "translate.json", {}).get("chinese_sha256") == sha(job.zh)
        current = source_matches and text_matches and script_matches
        if status == "complete" and current:
            try:
                report = checked_report(job.path)
                stage = "mux"
            except DubError as exc:
                warning = str(exc)
        if status == "paused" and current:
            stop = job.cfg.get("stop_after")
            if stop == "translate":
                stage = "translate"
            if stop == "align":
                report = read(job.run / "review.json", {})
                audio = read(job.cache / "alignment.json", {}).get("file")
                result = read(job.run / "align.json", {})
                preview = result.get("preview")
                if (
                    report.get("lines")
                    and result.get("proof") == digest(report, audio, preview)
                    and valid(job.cache / "preview.mkv", preview)
                    and valid(job.cache / "mandarin.wav", audio)
                ):
                    stage = "align"
                else:
                    warning, report = "配音预览不完整，请重新生成。", None
        if not report:
            report = _draft(job)
        if source_matches and stage != "mux":
            _source_timing(job, report)
    origin = read(job.cache / "translation.json", {})
    initial = origin.get("auto") or origin.get("imported") or []
    baseline = {
        (c["start"], c["end"], c["text"])
        for c in initial
        if isinstance(c, dict) and {"start", "end", "text"} <= c.keys()
    }
    overrides = read_overrides(job)
    lines = (report or {}).get("lines", [])
    for row, indices in zip(lines, overlaps(zh if lines else [], en), strict=True):
        row["sources"] = list(indices)
        row["custom_spoken"] = Cue(row["start"], row["end"], row["chinese"]) in overrides
        row["manual"] = (
            bool(baseline) and (row["start"], row["end"], row["chinese"]) not in baseline
        )
        row["identity"] = digest(
            job.cfg["sha256"],
            row["start"],
            row["end"],
            row["english"],
            row["chinese"],
            row["spoken"],
            row.get("raw_key"),
            row.get("speed"),
            row["qc"].get("transcript"),
            row["notes"],
        )
    require_revision(job, token)
    return dict(
        stage=stage,
        warning=warning,
        revision=token,
        media=job.info,
        # A guarded script edit cannot change the original audio. Null keeps the
        # open waveform and viewport, while an empty string clears missing audio.
        waveform=waveform(job.asr_wav) if include_waveform else None,
        options=job.cfg.get("studio_options")
        or {
            key: job.cfg.get(key)
            for key in ("no_separate", "keep_original", "subtitles", "bg_db", "reference")
            if key in job.cfg
        },
        english=[cue.json() for cue in en],
        lines=lines,
        seconds=metrics.get("wall_seconds"),
        peak_mib=metrics.get("peak_mib"),
        stages=[
            {
                field: s.get(field)
                for field in (
                    "stage",
                    "seconds",
                    "peak_mib",
                    "generated",
                    "total",
                    "summary",
                    "cached",
                )
            }
            for s in metrics.get("stages", [])
        ],
    )


def deliver(job, request):
    """Verify the copy in a private staging directory before publishing a new folder."""
    require_revision(job, request["revision"])
    if read(job.run / "metrics.json", {}).get("status") != "complete":
        raise DubError("本次尚未完成混音，请先生成成片。", kind="conflict")
    target = local_path(request["destination"]).resolve()
    if target.exists() or target.is_relative_to(job.path):
        raise DubError("请指定任务目录外的新文件夹，已有文件不会被覆盖。", kind="conflict")
    names = ["dubbed.mp4", "zh.srt", "en.srt"]
    if request.get("voice"):
        names.append(".cache/mandarin.wav")
    total = sum((job.path / name).stat().st_size for name in names)
    if shutil.disk_usage(target.parent).free < total:
        raise DubError(f"交付盘可用空间不足，需要至少 {total / 2**20:.1f} MiB。", kind="disk_full")
    notify("stage", label="正在核对成片与工作稿")
    report = checked_report(job.path)
    done = 0
    with tempfile.TemporaryDirectory(prefix=".lecturedub-", dir=target.parent) as tmp:
        staging = Path(tmp)
        hashes = {}
        for name in names:
            source = job.path / name
            dest = staging / source.name
            if source.is_symlink():
                raise DubError("待导出的文件指向了其他位置。", kind="conflict")
            with source.open("rb") as reader, dest.open("xb") as writer:
                sent = -1
                while block := reader.read(2**20):
                    writer.write(block)
                    done += len(block)
                    percent = min(100, done * 100 // max(total, 1))
                    if sent != percent:
                        notify("progress", label=f"复制 {source.name}", current=percent, total=100)
                        sent = percent
            notify("stage", label=f"核验副本 {source.name}")
            if sha(dest) != report["files"].get(name):
                raise DubError(f"复制校验失败，{source.name} 已改变。", kind="conflict")
            hashes[dest.name] = report["files"][name]
        write(staging / "delivery.json", dict(version=__version__, ai_dub=True, sha256=hashes))
        require_revision(job, request["revision"])
        if target.exists() or target.is_symlink():
            raise DubError("交付目录刚被占用，请更换名称。", kind="conflict")
        staging.rename(target)
    return dict(files=list(hashes))


def run(request):
    options = request.get("options") or {}
    args = [request["input"], "--output", request["output"]]
    for key in ("english", "chinese", "glossary", "reference", "subtitles", "bg_db"):
        if options.get(key) is not None:
            args.extend(["--" + key.replace("_", "-"), str(options[key])])
    for flag in ("no_separate", "keep_original"):
        if options.get(flag):
            args.append("--" + flag.replace("_", "-"))
    if request.get("stop"):
        args.extend(["--stop-after", request["stop"]])
    parsed = cli.parser().parse_args(args)
    parsed.studio_options = options
    cli.execute(parsed)
    return snapshot(latest(local_path(request["output"]).resolve()))


def health(verify):
    from .gpu import Gpu
    from .offline import OFFLINE
    from .voxcpm import LIBRARY

    gpu = Gpu()
    try:
        device, free = gpu.name, gpu.free()
    finally:
        gpu.close()
    missing, models = [], []
    assets = [a for a in read(CODE / "assets.lock.json") if a["group"] in {"models", "fonts"}]
    for i, entry in enumerate(assets, 1):
        name = entry["path"]
        if verify:
            notify(
                "progress", label=f"模型和字体    {Path(name).name}", current=i, total=len(assets)
            )
        path = ROOT / name
        if (
            not path.is_file()
            or path.stat().st_size != entry["size"]
            or verify
            and sha(path) != entry["sha256"]
        ):
            missing.append(name)
        elif entry["group"] == "models" and entry["size"] > 10_000_000:
            models.append(path.name)
    from .common import TOOLS

    for path in [
        LIBRARY,
        *(TOOLS / (name + (".exe" if os.name == "nt" else "")) for name in ("ffmpeg", "ffprobe")),
    ]:
        if not path.is_file():
            missing.append(path.name)
    if os.name == "nt":
        import importlib.util

        receipt = read(ROOT / "installed.json", {})
        if (
            receipt.get("requirements") != sha(CODE / "requirements.lock")
            or receipt.get("resources") != sha(CODE / "assets.lock.json")
            or not isinstance(receipt.get("files"), dict)
            or not receipt["files"]
        ):
            missing.append("运行库安装记录")
        else:
            for i, (name, checksum) in enumerate(receipt["files"].items(), 1):
                path = ROOT / name
                if verify:
                    notify(
                        "progress",
                        label=f"关键运行库    {path.name}",
                        current=i,
                        total=len(receipt["files"]),
                    )
                if (
                    not path.resolve().is_relative_to(ROOT)
                    or not path.is_file()
                    or verify
                    and sha(path) != checksum
                ):
                    missing.append(name)

        for package in (
            "ctranslate2",
            "faster_whisper",
            "demucs",
            "torch",
            "llama_cpp",
            "PIL",
            "soundfile",
            "numpy",
        ):
            if importlib.util.find_spec(package) is None:
                missing.append(package)
    return dict(
        version=__version__,
        device=device,
        free_mib=free,
        missing=missing,
        models=models,
        offline=OFFLINE,
    )


def dispatch(request):
    op = request["op"]
    if op == "health":
        return health(request.get("verify", False))
    if op == "probe":
        source = local_path(request["input"])
        if not source.is_file():
            raise DubError("找不到源视频，请确认位置和文件访问权限。")
        media = source_info(source)
        if request.get("output"):
            identity = read(local_path(request["output"]) / "job.json", {})
            if not identity or identity.get("sha256") != sha(source):
                raise DubError("文件内容与任务记录不符，请选择同一份原片。", kind="conflict")
        try:
            frame = ff(
                "-ss",
                min(15.0, media["duration"] / 5000),
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                source,
                "-map",
                f"0:{media['video']}",
                "-frames:v",
                1,
                "-vf",
                "scale=192:108:force_original_aspect_ratio=decrease:reset_sar=1",
                "-c:v",
                "mjpeg",
                "-threads:v",
                1,
                "-f",
                "image2pipe",
                "pipe:1",
            )
            media["poster"] = base64.b64encode(frame).decode()
        except DubError:
            pass  # A missing library thumbnail must not prevent a valid import.
        return media
    if op == "run":
        return run(request)
    job = latest(local_path(request["output"]).resolve())
    if op == "open":
        return snapshot(job)
    with exclusive(job.cache / "edit.lock"):
        if op in ("save", "spoken"):
            (save if op == "save" else save_spoken)(job, request)
            return snapshot(job, include_waveform=False)
        if op == "deliver":
            return deliver(job, request)
    raise DubError("未知操作，请检查工作站和引擎版本。")


def watch_parent():
    # The client keeps its end open until the reply. EOF also covers an application crash.
    import _thread

    sys.stdin.buffer.raw.read(1)
    _thread.interrupt_main()


def main():
    os.environ["LECTUREDUB_ZH_EVENTS"] = "1"
    sys.stdout = sys.stderr
    try:
        local_environment()
        deny_ip()
        request = json.loads(sys.stdin.buffer.readline())
        if request["op"] in ("run", "deliver") or (
            request["op"] == "health" and request.get("verify")
        ):
            threading.Thread(target=watch_parent, daemon=True).start()
        result = dispatch(request)
        notify("result", data=result)
        return 0
    except KeyboardInterrupt:
        notify("error", kind="interrupted", message="已停止。重新生成时会复用已完成的部分。")
        return 130
    except Exception as exc:
        if not isinstance(exc, (DubError, OSError)):
            traceback.print_exc()
        notify("error", kind=failure_kind(exc), message=str(exc) or type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
