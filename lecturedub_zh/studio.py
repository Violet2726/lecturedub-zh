"""One request per local pipe. Media, revisions and quality checks belong to the engine."""

from __future__ import annotations

import base64
from contextlib import ExitStack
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
    PROTOCOL,
    ROOT,
    DubError,
    Job,
    atomic,
    digest,
    failure_kind,
    file_identity,
    flush_file,
    hold_reader,
    sync_file,
    move_new,
    sync_directory,
    ff,
    notify,
    read,
    reading_fingerprint,
    sha,
    source_info,
    valid,
    write,
    write_backup,
)
from .language import read_overrides, spoken
from .offline import deny_ip, local_environment
from .project import attempt_warning, latest, locked
from .paths import destination, local_path
from .review import _draft, _source_timing, checked_report, published_report
from .subtitles import Cue, has_text, overlaps, parse_srt, read_srt, srt
from .translate import read_origin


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
    payload = data.encode("utf-8")
    with atomic(path) as tmp:
        tmp.write_bytes(payload)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = job.path / "edits" / f"{stamp}-{path.name}"
        previous = path.read_bytes() if path.exists() else None
        if previous is not None:
            write_backup(backup, previous)
        # Both flushes can block. Check the staged bytes and the live revision
        # after them, just before the atomic replacement.
        sync_file(tmp)
        if previous is not None and (backup.is_symlink() or backup.read_bytes() != previous):
            raise DubError("备份已改变，工作稿未替换。", kind="conflict")
        if tmp.read_bytes() != payload:
            raise DubError("暂存稿与提交内容不符，工作稿未替换。", kind="conflict")
        require_revision(job, before)
    sync_directory(path.parent)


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
    origin = {}
    if en and zh:
        stage = "edited"
        receipt = read(job.run / "translate.json", {})
        expected = receipt.get("artifacts", {}).get(".cache/translation.json")
        origin = read_origin(job, expected)
        script_matches = job.cfg.get("spoken_sha256") == reading_fingerprint(job.path)
        source_matches = read(job.run / "asr.json", {}).get("english_sha256") == sha(job.en)
        text_matches = receipt.get("chinese_sha256") == sha(job.zh)
        current = source_matches and text_matches and script_matches
        if status == "complete" and current:
            try:
                report = checked_report(job)
                if "keep_original" in job.cfg and "edition" not in report:
                    from .render import _validate

                    _validate(job.mp4, job)
                stage = "mux"
            except DubError as exc:
                report, warning = None, str(exc)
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
            report = _draft(job, origin=origin)
        if source_matches and stage != "mux":
            _source_timing(job, report)
        if not origin and (expected or job.translation.exists()):
            warning += (
                "译稿来源记录缺失或不符，无法识别手改。请还原记录或在新任务中导入核对后的定稿。"
            )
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
            row.get("audio_sha256", row.get("raw_key")),
            row.get("speed"),
            row["qc"].get("transcript"),
            row["notes"],
        )
    require_revision(job, token)
    return dict(
        stage=stage,
        edition=job.run.name,
        warning=warning or attempt_warning(job),
        revision=token,
        media={**job.info, "source_sha256": job.cfg["sha256"]},
        # A guarded script edit cannot change the original audio. Null keeps the
        # open waveform and viewport, while an empty string clears missing audio.
        waveform=waveform(job.asr_wav) if include_waveform else None,
        options=job.cfg.get("studio_options")
        or {
            key: job.cfg.get(key)
            for key in (
                "no_separate",
                "keep_original",
                "subtitles",
                "bg_db",
                "reference",
                "audio_track",
            )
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


def publish_directory(staging, target):
    """A concurrent creator wins even if their new directory is still empty."""
    move_new(staging, target)
    try:
        sync_directory(target.parent)
    except OSError as exc:
        raise DubError(f"交付目录已生成，但未确认目录写入。请核对 {target}", kind="io") from exc


def deliver(job, request):
    """Verify the copy in a private staging directory before publishing a new folder."""
    require_revision(job, request["revision"])
    if request.get("edition", job.run.name) != job.run.name:
        raise DubError("当前成片已由另一轮生成更新，请重新载入后再导出。", kind="conflict")
    target = destination(request["destination"])
    if target.exists() or target.is_relative_to(job.path):
        raise DubError("请指定任务目录外的新文件夹，已有文件不会被覆盖。", kind="conflict")
    names = ["dubbed.mp4", "zh.srt", "en.srt"]
    if request.get("voice"):
        names.append(".cache/mandarin.wav")
    before = {name: file_identity(job.path / name) for name in names}
    total = sum((job.path / name).stat().st_size for name in names)
    if shutil.disk_usage(target.parent).free < total:
        raise DubError(f"交付盘可用空间不足，需要至少 {total / 2**20:.1f} MiB。", kind="disk_full")
    notify("stage", label="正在核对成片与工作稿")
    report = checked_report(job, timeline=bool(request.get("voice")))
    if "keep_original" in job.cfg:
        from .render import _validate

        _validate(job.mp4, job)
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
                flush_file(writer)
            hashes[dest.name] = report["files"][name]
        receipt = dict(
            version=__version__,
            edition=job.run.name,
            revision=request["revision"],
            ai_dub=True,
            sha256=hashes,
        )
        write(staging / "delivery.json", receipt, durable=True)
        # A later readback (especially a long WAV) can take minutes. Protect
        # earlier copies until the final checks. NTFS requires all handles
        # inside the directory to be closed before renaming the directory.
        with ExitStack() as locks:
            stamps = {}
            for name in (*hashes, "delivery.json"):
                dest = staging / name
                if dest.is_symlink() or not dest.is_file():
                    raise DubError(f"交付文件缺失或类型已变。{name}", kind="conflict")
                if os.name == "nt":
                    hold_reader(locks, dest)
                stamps[dest] = file_identity(dest)
            for name, checksum in hashes.items():
                notify("stage", label=f"核验副本 {name}")
                if sha(staging / name) != checksum:
                    raise DubError(f"复制校验失败，{name} 已改变。", kind="conflict")
            current = latest(job.path)
            if (
                current.cfg != job.cfg
                or published_report(current) != report
                or any(file_identity(job.path / n) != stamp for n, stamp in before.items())
            ):
                raise DubError("导出期间生成记录或成片已改变，请重新核对。", kind="conflict")
            require_revision(job, request["revision"])
            if (
                read(staging / "delivery.json") != receipt
                or set(staging.iterdir()) != stamps.keys()
                or any(p.is_symlink() or file_identity(p) != stamp for p, stamp in stamps.items())
            ):
                raise DubError("交付清单或文件集合已改变。", kind="conflict")
        publish_directory(staging, target)
    return receipt


def run(request):
    options = request.get("options") or {}
    args = [request["input"], "--output", request["output"]]
    for key in ("english", "chinese", "glossary", "reference", "subtitles", "bg_db", "audio_track"):
        if options.get(key) is not None:
            args.extend(["--" + key.replace("_", "-"), str(options[key])])
    for flag in ("no_separate", "keep_original"):
        if options.get(flag):
            args.append("--" + flag.replace("_", "-"))
    if request.get("stop"):
        args.extend(["--stop-after", request["stop"]])
    parsed = cli.parser().parse_args(args)
    parsed.studio_options = options
    parsed.source_sha256 = request.get("source_sha256")
    edition = cli.execute(parsed)
    doc = dispatch(dict(op="open", input=request["input"], output=request["output"]))
    if doc["edition"] != edition or doc["stage"] != (request.get("stop") or "mux"):
        raise DubError("生成后工作稿或成片已变化，请重新载入核对。", kind="conflict")
    return doc


def health(verify):
    from .gpu import Gpu, engine_device
    from .offline import (
        MODEL_GROUPS,
        OFFLINE,
        native_files,
        native_issues,
        installed_trees,
        tree_hash,
    )
    from .voxcpm import library_path

    backend = engine_device()
    gpu = Gpu(backend)
    try:
        device, free = gpu.name, gpu.free()
    finally:
        gpu.close()
    missing, models = [], []
    verification = "files" if verify else "quick"
    groups = MODEL_GROUPS | {"fonts"}
    assets = [a for a in read(CODE / "assets.lock.json") if a["group"] in groups]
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
        elif entry["group"] in MODEL_GROUPS and entry["size"] > 10_000_000:
            models.append(path.name)
    from .common import TOOLS

    for path in [
        library_path(backend),
        *(TOOLS / (name + (".exe" if os.name == "nt" else "")) for name in ("ffmpeg", "ffprobe")),
    ]:
        if not path.is_file():
            missing.append(path.name)
    if os.name == "nt":
        import importlib.util

        receipt = read(ROOT / "installed.json", {})
        files = native_files()
        recorded = receipt.get("files")
        trees = installed_trees(receipt)
        if (
            receipt.get("requirements") != sha(CODE / "requirements.lock")
            or receipt.get("resources") != sha(CODE / "assets.lock.json")
            or not isinstance(recorded, dict)
            or not recorded
            or any(name not in files or files[name][1] != value for name, value in recorded.items())
            or "installation" in receipt
            and recorded.keys() != files.keys()
            or ("digest" in receipt or "trees" in receipt)
            and not trees
            or (ROOT / "work/installing.json").exists()
        ):
            missing.append("运行库安装记录")
        problems = native_issues(ROOT, files, verify=verify)
        missing.extend(problems)
        if verify and trees and not problems:
            verification = "tree"
            verified = {ROOT / name: value[1] for name, value in files.items()}
            for name, expected in trees.items():
                if tree_hash(ROOT / name, verified) != expected:
                    missing.append(f"运行库目录 {name}")

        for package in (
            "ctranslate2",
            "faster_whisper",
            "demucs",
            "torch",
            "llama_cpp",
            "PIL",
            "rjieba",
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
        verification=verification,
        offline=OFFLINE,
    )


def check_source(path, expected=None):
    try:
        before = file_identity(path)
        if path.is_file():
            actual = sha(path)
            if (not expected or actual == expected) and file_identity(path) == before:
                return actual
    except FileNotFoundError:
        pass
    raise DubError("找不到原片或文件内容已改变，请重新定位同一份原片。", kind="source")


def dispatch(request):
    op = request["op"]
    if op == "health":
        return health(request.get("verify", False))
    if op == "probe":
        source = local_path(request["input"])
        if not source.is_file():
            raise DubError("找不到源视频，请确认位置和文件访问权限。")
        initial = file_identity(source)
        expected = None
        if request.get("output"):
            identity = read(local_path(request["output"]) / "job.json", {})
            expected = identity.get("sha256")
            if not expected:
                raise DubError("工作记录缺少原片摘要。", kind="cache")
        checksum = check_source(source, expected)
        media = source_info(source)
        media["source_sha256"] = checksum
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
        if initial != file_identity(source):
            raise DubError("读取时片源已变化，请重新导入。", kind="source")
        return media
    if op == "run":
        return run(request)
    folder = destination(request["output"])
    with locked(folder):
        job = latest(folder)
        check_source(local_path(request.get("input") or job.source), job.cfg["sha256"])
        if op == "open":
            return snapshot(job)
        if op in ("save", "spoken"):
            (save if op == "save" else save_spoken)(job, request)
            return snapshot(job, include_waveform=False)
        if op == "deliver":
            return deliver(job, request)
    raise DubError("未知操作，请检查工作站和引擎版本。")


REQUEST_LIMIT = 16 * 1024 * 1024


def decode_request(raw):
    """Validate the single bounded UTF-8 command before accessing project state."""

    def require(condition):
        if not condition:
            raise DubError("工作站和引擎的通信格式不匹配，请检查安装版本。", kind="protocol")

    require(len(raw) <= REQUEST_LIMIT and raw.endswith(b"\n"))
    try:
        packet = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise DubError("引擎请求不是有效的 UTF-8 JSON。", kind="protocol") from exc
    require(isinstance(packet, dict) and packet.get("protocol") == PROTOCOL)
    r = packet.get("request")
    require(isinstance(r, dict))
    op = r.get("op")
    require(op in ("health", "probe", "open", "save", "spoken", "run", "deliver"))
    if op == "health":
        require(type(r.get("verify", False)) is bool)
        return r

    def text(key):
        return isinstance(r.get(key), str) and r[key].strip() and "\0" not in r[key]

    require(text("input"))
    if op != "probe" or "output" in r:
        require(text("output"))
    if op in ("save", "spoken", "deliver"):
        require(text("revision"))
    if op == "run":
        options = r.get("options", {})
        require(isinstance(options, dict) and r.get("stop") in (None, "translate", "align"))
        if "source_sha256" in r:
            require(text("source_sha256") and len(r["source_sha256"]) == 64)
        for k, v in options.items():
            if k in ("english", "chinese", "glossary", "reference"):
                require(isinstance(v, str) and v.strip() and "\0" not in v)
            elif k in ("no_separate", "keep_original"):
                require(type(v) is bool)
            elif k == "audio_track":
                require(type(v) is int and 1 <= v <= 2**31 - 1)
            elif k == "bg_db":
                require(type(v) in (float, int) and -90 <= v <= 6)
            else:
                require(k == "subtitles" and v in ("bilingual", "existing"))
    if op == "save":
        require(r.get("track") in ("en", "zh") and isinstance(r.get("cues"), list) and r["cues"])
        for row in r["cues"]:
            require(
                isinstance(row, dict)
                and isinstance(row.get("text"), str)
                and type(row.get("start")) is int
                and type(row.get("end")) is int
            )
    if op == "spoken":
        require(type(r.get("index")) is int and isinstance(r.get("spoken"), str))
    if op == "deliver":
        require(text("destination") and text("edition") and type(r.get("voice", False)) is bool)
    return r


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
        request = decode_request(sys.stdin.buffer.readline(REQUEST_LIMIT + 1))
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
