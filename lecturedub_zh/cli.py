"""Lightweight orchestration, only stdlib in this process."""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, project, speech_backend as speech
from .common import (
    THREADS,
    SR,
    CODE,
    ROOT,
    TOOLS,
    DubError,
    digest,
    failure_kind,
    file_identity,
    notify,
    owned_process,
    reading_fingerprint,
    read,
    sha,
    source_info,
    write,
)
from .gpu import Gpu, engine_device
from .mt_backend import CUDA_LIBS, present
from .paths import destination, explorer_path, local_path
from .offline import OFFLINE, deny_ip, local_environment, exclusive, pin_models

STAGE_IDLE = 30 * 60
STOP_GRACE = 8

LABELS = {
    "extract": "提取音频",
    "separate": "人声分离",
    "asr": "英语识别",
    "reference": "选择音色参考",
    "translate": "翻译",
    "tts": "中文克隆配音",
    "check": "配音回听识别",
    "retry": "疑难句重读",
    "recheck": "复核重读",
    "align": "逐句对齐",
    "mux": "混音与视频输出",
}


def parser():
    p = argparse.ArgumentParser(
        prog="./dub", description="本地英译中，生成底部中英双语字幕的中文配音 MP4 和可编辑 SRT。"
    )
    p.add_argument("input", type=Path, help="本地英文视频，或包含一组未加密 .m4s 音视频轨的目录")
    p.add_argument("-o", "--output", type=Path, help="任务目录，默认 jobs/文件名-内容哈希")
    p.add_argument(
        "--english", type=Path, help="导入英文 SRT 或 VTT，跳过全片识别，仅核查人声缺失的时间段"
    )
    p.add_argument("--chinese", type=Path, help="导入已有中文 SRT 或 VTT，跳过翻译")
    p.add_argument("--no-separate", action="store_true", help="干声录音直接识别，不保留背景声")
    p.add_argument("--reference", type=Path, help="另选一段经授权的干净参考音频，建议 4–8 秒")
    p.add_argument(
        "--speech-device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="英文识别和中文回听，默认跟随安装的引擎",
    )
    p.add_argument(
        "--mt-device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="翻译默认跟随引擎，有 CUDA 翻译库时优先加速，设备故障可回退 CPU",
    )
    p.add_argument("--glossary", type=Path, help="频道术语 JSON 文件，指定保留、译法和读法")
    p.add_argument("--no-check", action="store_true", help="跳过中文回听和重读")
    p.add_argument("--no-retry", action="store_true", help="回听但不重读")
    p.add_argument(
        "--audio-track", type=int, help="指定讲解音轨，从 1 开始，只计音频流。省略时自动选择"
    )
    p.add_argument("--keep-original", action="store_true", help="附加所选的原声音轨")
    p.add_argument(
        "--subtitles",
        choices=("bilingual", "existing"),
        default="bilingual",
        help="默认将中英字幕压在画面底部。原片自带硬字幕时选 existing 避免叠字",
    )
    p.add_argument("--bg-db", type=float, default=-4.0, help="背景音量 dB，默认 -4")
    p.add_argument(
        "--stop-after",
        choices=("asr", "translate", "tts", "align"),
        help="此阶段完成后退出。再次执行相同命令并去掉该选项即可继续",
    )
    p.add_argument("--version", action="version", version=__version__)
    return p


def finalize_config(args):
    for name in ("input", "output", "reference", "glossary", "english", "chinese"):
        setattr(args, name, local_path(getattr(args, name)))
    original = args.input.resolve()
    src = original
    if src.is_dir():
        from .inputs import import_pair

        src = import_pair(src)
    if not src.is_file():
        raise DubError(f"找不到视频 {src}")
    if not -90 <= args.bg_db <= 6:
        raise DubError("--bg-db 范围为 -90 至 6。")
    if args.reference and not args.reference.is_file():
        raise DubError("指定的参考音频不存在。")
    from .language import parse_glossary

    glossary, readings = parse_glossary(read(args.glossary) if args.glossary else {})
    if not all(
        (TOOLS / (exe + (".exe" if os.name == "nt" else ""))).is_file()
        for exe in ("ffmpeg", "ffprobe")
    ):
        raise DubError("找不到项目内 FFmpeg，请先执行 ./install.sh。")
    if (
        not args.stop_after
        and args.subtitles == "bilingual"
        and not importlib.util.find_spec("rjieba")
    ):
        raise DubError("缺少字幕分词组件 rjieba，请按原设备类型更新引擎依赖。", kind="dependency")
    from .subtitles import supplied_tracks

    source_stat = file_identity(src)
    media = source_info(src, args.audio_track)
    # Only the chosen stream, clocks and language affect processing. Display
    # titles of other tracks must not invalidate a verified video.
    media.pop("audio_tracks", None)
    # The fitted timeline is mono PCM16. RIFF's 32-bit chunk length also
    # includes the 36 bytes after its size field and before the first sample.
    if args.stop_after in (None, "align") and media["duration"] * (SR // 1000) * 2 + 36 >= 2**32:
        raise DubError("普通话时间轴超过 WAV 格式的长度上限，请先分段处理。", kind="media")
    supplied = supplied_tracks(src, media, args.english, args.chinese)
    fingerprint = sha(src)
    expected = vars(args).pop("source_sha256", None)
    if expected and expected != fingerprint:
        raise DubError("文件内容和导入时不同，请定位原片或另建任务。", kind="source")
    if source_stat != file_identity(src):
        raise DubError("读取时片源已变化，请待写入完成后再处理。", kind="conflict")
    suffix = f"-a{args.audio_track}" if args.audio_track is not None else ""
    out = destination(
        args.output or ROOT / "jobs" / (original.stem[:50] + "-" + fingerprint[:8] + suffix)
    )
    if out.exists() and not out.is_dir():
        raise DubError("输出路径必须是目录。")
    out.mkdir(parents=True, exist_ok=True)
    if (
        src == out / "dubbed.mp4"
        or args.reference
        and args.reference.resolve() == out / ".cache/reference.wav"
    ):
        raise DubError("输入和输出文件重名，请改用另一个任务目录。", kind="conflict")
    run = out / "runs" / dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    return {
        **vars(args),
        "engine_device": engine_device(),
        "english": supplied.get("english"),
        "chinese": supplied.get("chinese"),
        "input": str(src),
        "output": str(out),
        "run": str(run),
        "sha256": fingerprint,
        "source_stat": source_stat,
        "media": media,
        "glossary": glossary,
        "readings": readings,
        "reference": str(args.reference.resolve()) if args.reference else None,
        "version": __version__,
        "controller_pid": os.getpid(),
    }


def choose_device(stage, job):
    engine = job.cfg.get("engine_device", "cuda")
    if stage in ("tts", "retry") or (stage == "separate" and not job.cfg.get("no_separate")):
        return engine, False
    if (
        stage in ("asr", "translate")
        and job.cfg.get("chinese")
        and (stage == "translate" or job.cfg.get("english"))
    ):
        return None, False
    if stage == "translate":
        requested = job.cfg["mt_device"]
    elif stage in ("asr", "check", "recheck"):
        requested = job.cfg["speech_device"]
    else:
        return None, False
    if engine == "cpu":
        if requested == "cuda":
            raise DubError("当前安装的是 CPU 引擎，不能指定 CUDA。", kind="device")
        return "cpu", False
    if requested == "auto":
        available = stage != "translate" or present()
        return ("cuda" if available else "cpu"), available
    return requested, False


def child(stage, job, gpu, device=None):
    before = gpu.used()
    peak = before
    samples = utilization = utilization_count = 0
    hottest = None
    t0 = time.monotonic()
    wall0 = time.time()
    cpu0 = os.times()
    runtime_home = ROOT / "work" / "runtime-home"
    runtime_home.mkdir(exist_ok=True)
    env = dict(
        os.environ,
        HOME=str(runtime_home),
        XDG_CONFIG_HOME=str(runtime_home / ".config"),
        XDG_DATA_HOME=str(runtime_home / ".local" / "share"),
    )
    env["LECTUREDUB_ZH_MT_DEVICE"] = "cpu"
    if device and stage in ("asr", "check", "recheck", "tts", "retry"):
        speech.set_env(env, device)
    if stage == "translate" and device == "cuda":
        env["LECTUREDUB_ZH_MT_DEVICE"] = "cuda"
        if os.name != "nt":
            env["LD_LIBRARY_PATH"] = str(CUDA_LIBS) + ":" + env["LD_LIBRARY_PATH"]
    # A retry must not consume the error or success from the preceding process.
    receipt = job.run / (stage + ".json")
    receipt.unlink(missing_ok=True)
    stamp = job.run.stat().st_mtime_ns
    last_activity = next_check = time.monotonic()
    with owned_process(
        [
            sys.executable,
            "-s",
            "-B",
            "-u",
            "-X",
            "utf8",
            "-m",
            "lecturedub_zh.worker",
            stage,
            str(job.run / "config.json"),
            digest(job.cfg),
            json.dumps((job.model_checks, job.handoff)),
        ],
        cwd=CODE,
        env=env,
        stdin=subprocess.DEVNULL,
        interrupt_grace=STOP_GRACE,
        pass_fds=job.lock_fds if os.name != "nt" else (),
    ) as (proc, exited, _):
        while not exited(0):
            now = time.monotonic()
            if now >= next_check:
                current = job.run.stat().st_mtime_ns
                if stamp != current:
                    stamp, last_activity = current, now
                    notify("activity")
                elif now - last_activity >= STAGE_IDLE:
                    raise DubError(
                        f"{LABELS[stage]}连续 {STAGE_IDLE:g} 秒无进度，已停止。", kind="timeout"
                    )
                next_check = now + min(5, STAGE_IDLE / 4)
            active = gpu.utilization()
            if active is not None:
                utilization += active
                utilization_count += 1
            if samples % 10 == 0:
                temperature = gpu.temperature()
                if temperature is not None:
                    hottest = max(hottest or 0, temperature)
            value = gpu.used()
            if value is not None:
                peak = value if peak is None else max(peak, value)
                samples += 1
            if exited(100):
                break
    cpu1 = os.times()
    cpu_s = cpu1.children_user + cpu1.children_system - cpu0.children_user - cpu0.children_system
    result = read(receipt, {})
    if proc.returncode == 0 and (not isinstance(result.get("summary"), str) or result.get("error")):
        raise DubError(f"{stage} 子进程未写入完整的本轮结果，已停止发布。", kind="process")
    if not proc.returncode:
        result["receipt"] = digest(result)
        for stamp in result.get("verified_models", []):
            if stamp in job.model_checks:
                job.model_checks[stamp] = True
    if os.name == "nt":
        cpu_s = result.get("worker_cpu_seconds")
    result.update(
        stage=stage,
        pid=proc.pid,
        seconds=round(time.monotonic() - t0, 3),
        wall_seconds=round(time.time() - wall0, 3),
        before_mib=before,
        peak_mib=peak,
        after_mib=gpu.used(),
        samples=samples,
        gpu_util_mean_pct=round(utilization / utilization_count, 1) if utilization_count else None,
        gpu_temperature_max_c=hottest,
        cpu_seconds=round(cpu_s, 3) if cpu_s is not None else None,
        mean_cpu_cores=round(cpu_s / max(0.001, time.monotonic() - t0), 3)
        if cpu_s is not None
        else None,
        returncode=proc.returncode,
    )
    if device:
        result["device"] = device
    if proc.returncode and not result.get("error"):
        result["error_kind"] = "disk_full" if proc.returncode == 3 else "process"
        result["error"] = (
            "任务磁盘空间不足，无法保存运行记录。"
            if proc.returncode == 3
            else f"{stage} 子进程异常退出，状态码 {proc.returncode}"
        )
    return result


def orchestrate(job, t0):
    gpu = Gpu(job.cfg.get("engine_device", "cuda"))
    wall0 = time.time() - (time.monotonic() - t0)
    info = {
        "run": job.run.name,
        "device": gpu.name,
        "version": __version__,
        "input_ms": job.duration,
        "started": dt.datetime.now().astimezone().isoformat(),
        "offline": OFFLINE,
        "nice": os.nice(0) if hasattr(os, "nice") else None,
        "cpu_threads": THREADS,
        "stages": [],
        "status": "running",
    }
    print(f"{gpu.name}  |  {job.duration / 1000:g} 秒  |  {OFFLINE}")
    print(f"任务目录 {job.path}")
    retry = False
    try:
        notify("started", device=gpu.name, duration=job.duration, stages=list(LABELS))
        for stage, label in LABELS.items():
            if stage in ("check", "retry", "recheck") and job.cfg["no_check"]:
                continue
            if stage in ("retry", "recheck") and (not retry or job.cfg["no_retry"]):
                continue
            device, can_retry = choose_device(stage, job)
            suffix = f" [{device.upper()}]" if device else ""
            print(f"▶ {label}" + suffix, flush=True)

            def execute(dev):
                notify("stage", stage=stage, label=label, device=dev)
                result = child(stage, job, gpu, dev)
                info["stages"].append(result)
                rc = result["returncode"]
                if rc == 1 and result.get("error_kind") not in ("device", "gpu_memory"):
                    return 2
                return rc

            if speech.run_device(device, can_retry, execute) == 130:
                raise KeyboardInterrupt
            rec = info["stages"][-1]
            if rec.get("error"):
                raise DubError(
                    f"{label}失败。{rec['error']}", kind=rec.get("error_kind", "process")
                )
            job.handoff = rec.get("handoff")
            if not job.handoff:
                raise DubError(f"{label}缺少输入交接记录。", kind="process")
            if stage == "check":
                retry = bool(rec.get("retry_count"))
            print(
                f"  {rec.get('summary', '完成')}  ·  {rec['seconds']:.2f} 秒"
                + (
                    f"  ·  整卡峰值 {rec['peak_mib']:.0f} MiB"
                    if rec["peak_mib"] is not None
                    else ""
                ),
                flush=True,
            )
            notify(
                "completed",
                stage=stage,
                label=label,
                summary=rec.get("summary", ""),
                seconds=rec["seconds"],
                peak_mib=rec["peak_mib"],
            )
            write(job.run / "metrics.json", info)
            if stage == job.cfg["stop_after"]:
                info["status"] = "paused"
                break
        else:
            info["status"] = "complete"

    except KeyboardInterrupt:
        info["status"] = "interrupted"
        raise
    except BaseException as exc:
        info["status"] = "failed"
        info["error"] = str(exc)
        info["error_kind"] = failure_kind(exc)
        raise
    finally:
        info["seconds"] = round(time.monotonic() - t0, 3)
        info["wall_seconds"] = round(time.time() - wall0, 3)
        info["rtf"] = round(info["seconds"] * 1000 / job.duration, 5)
        info["peak_mib"] = max(
            (s["peak_mib"] for s in info["stages"] if s["peak_mib"] is not None), default=None
        )
        info["finished"] = dt.datetime.now().astimezone().isoformat()
        gpu.close()

        def record_failure():
            try:
                write(job.run / "metrics.json", info)
            except OSError as exc:
                print(f"运行记录写入失败。{exc}", file=sys.stderr)

        if info["status"] in ("complete", "paused"):
            try:
                write(job.run / "metrics.json", info, durable=True)
                project.commit(job, info)
            except BaseException as exc:
                # Do not invalidate a successfully switched edition on late cancellation.
                if read(job.path / "job.json", {}).get("current") != job.run.name:
                    info.update(
                        status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                        error=str(exc),
                        error_kind=failure_kind(exc),
                    )
                    record_failure()
                raise
        else:
            record_failure()
        print(f"总耗时 {info['seconds']:.2f} 秒。记录 {job.run / 'metrics.json'}")


def interrupted(*_):
    raise KeyboardInterrupt


def execute(args):
    signal.signal(signal.SIGTERM, interrupted)
    # Studio owns a cancellable queue. Wait for a shared runtime before
    # reading project inputs or starting a run. Editing stays fail-fast.
    wait = STAGE_IDLE if hasattr(args, "studio_options") else 0
    with exclusive(ROOT / "work" / "dub.lock", engine_wait=wait) as lock:
        t0 = time.monotonic()
        if (ROOT / "work/installing.json").exists():
            raise DubError(
                "运行库切换尚未完成，请在引擎设置中重新导入离线资源。", kind="dependency"
            )
        config = finalize_config(args)
        folder = Path(config["output"])
        with project.locked(folder, create=True) as gate:
            config["spoken_sha256"] = reading_fingerprint(folder)
            try:
                job = project.begin(config)
                job.lock_fds = (lock.fileno(), gate.fileno())
                with pin_models() as job.model_checks:
                    orchestrate(job, t0)
            finally:
                if (folder / "job.json").is_file():
                    project.recover(folder)
        if not config["stop_after"]:
            print(f"视频 {job.mp4}")
            print(f"可编辑中文字幕 {folder / 'zh.srt'}")
            if windows := explorer_path(folder):
                print(f"在 Windows 资源管理器打开 {windows}")
        if config["stop_after"] in (None, "translate", "align"):
            print(f"校对 {folder / 'review.html'}")
        return job.run.name


def main():
    args = parser().parse_args()
    try:
        local_environment()
        deny_ip()
        execute(args)
    except (DubError, OSError) as exc:
        print(f"错误 [{failure_kind(exc)}] {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断。再次运行相同命令可继续。", file=sys.stderr)
        return 130
    return 0
