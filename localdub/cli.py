"""Lightweight orchestration, only stdlib in this process."""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, speech_backend as speech
from .common import THREADS, ROOT, TOOLS, DubError, Job, read, sha, source_info, write
from .gpu import Gpu
from .mt_backend import CUDA_LIBS, present
from .paths import local_path, explorer_path
from .offline import deny_ip, local_environment

LABELS = {
    "extract": "提取音频",
    "separate": "人声分离",
    "asr": "英语识别",
    "translate": "翻译",
    "reference": "选择音色参考",
    "tts": "中文克隆配音",
    "check": "配音回听识别",
    "retry": "疑难句重读",
    "recheck": "复核重读",
    "align": "逐句对齐",
    "mux": "混音封装",
}


def parser():
    p = argparse.ArgumentParser(
        prog="./dub", description="本地英译中，生成中文配音 MP4 和可编辑 SRT。"
    )
    p.add_argument("input", type=Path, help="本地英文视频")
    p.add_argument("-o", "--output", type=Path, help="任务目录，默认 jobs/文件名-内容哈希")
    p.add_argument("--no-separate", action="store_true", help="干声录音直接识别，不保留背景声")
    p.add_argument(
        "--voice",
        choices=("auto", "xvector", "icl"),
        default="auto",
        help="auto 优先使用带逐字稿的参考，可疑句尝试纯音色。xvector 或 icl 可固定模式",
    )
    p.add_argument("--reference", type=Path, help="另选一段经授权的干净参考音频，建议 4–8 秒")
    p.add_argument("--reference-text", help="自备参考的逐字稿，icl 模式需要")
    p.add_argument(
        "--speech-device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="英文识别和中文回听。默认 GPU 识别与批量回听，小批回听使用 CPU",
    )
    p.add_argument(
        "--mt-device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="翻译默认优先 CUDA，失败时用独立进程尝试 CPU",
    )
    p.add_argument("--glossary", type=Path, help="英中术语 JSON 文件")
    p.add_argument("--no-check", action="store_true", help="跳过中文回听和重读")
    p.add_argument("--no-retry", action="store_true", help="回听但不重读")
    p.add_argument("--keep-original", action="store_true", help="附加可切换的英文音轨")
    p.add_argument("--bg-db", type=float, default=-4.0, help="背景音量 dB，默认 -4")
    p.add_argument(
        "--stop-after",
        choices=("asr", "translate", "tts", "align"),
        help="此阶段完成后退出。再次执行相同命令并去掉该选项即可继续",
    )
    p.add_argument("--version", action="version", version=__version__)
    return p


def finalize_config(args):
    for name in ("input", "output", "reference", "glossary"):
        setattr(args, name, local_path(getattr(args, name)))
    src = args.input.resolve()
    if not src.is_file():
        raise DubError(f"找不到视频 {src}")
    if not -90 <= args.bg_db <= 6:
        raise DubError("--bg-db 范围为 -90 至 6。")
    if args.reference and not args.reference.is_file():
        raise DubError("指定的参考音频不存在。")
    if args.reference and args.voice == "icl" and not args.reference_text:
        raise DubError("自备参考配合 icl 模式时请传入 --reference-text。")
    if args.reference_text and not args.reference:
        raise DubError("--reference-text 需要配合 --reference 使用。")
    glossary = read(args.glossary) if args.glossary else {}
    if not isinstance(glossary, dict) or not all(
        isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
        for k, v in glossary.items()
    ):
        raise DubError("--glossary 须是 UTF-8 JSON 文件，内容为英文到中文的字符串映射。")
    if not all((TOOLS / exe).is_file() for exe in ("ffmpeg", "ffprobe")):
        raise DubError("找不到项目内 FFmpeg，请先执行 ./install.sh。")
    media = source_info(src)
    fingerprint = sha(src)
    out = (
        (args.output or ROOT / "jobs" / (src.stem[:50] + "-" + fingerprint[:8]))
        .expanduser()
        .resolve()
    )
    if out.exists() and not out.is_dir():
        raise DubError("输出路径必须是目录。")
    out.mkdir(parents=True, exist_ok=True)
    identity = out / "job.json"
    previous = read(identity)
    if not previous and any(out.iterdir()):
        raise DubError(f"该目录已有其他文件，未覆盖。请指定空目录或原任务目录 {out}")
    if previous and (
        previous["sha256"] != fingerprint or previous["no_separate"] != args.no_separate
    ):
        raise DubError("输入内容或分离模式已变。请用 -o 选择新目录，保留原任务和手工字幕。")
    if not previous:
        write(
            identity,
            dict(input=str(src), sha256=fingerprint, no_separate=args.no_separate, media=media),
        )
    run = out / "runs" / dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run.mkdir(parents=True)
    config = {
        **vars(args),
        "input": str(src),
        "output": str(out),
        "run": str(run),
        "sha256": fingerprint,
        "media": media,
        "glossary": glossary,
        "auto_glossary": args.glossary is None,
        "reference": str(args.reference.resolve()) if args.reference else None,
        "version": __version__,
        "controller_pid": os.getpid(),
    }
    write(run / "config.json", config)
    return Job(config)


def choose_device(stage, job):
    if stage == "translate":
        requested = job.cfg["mt_device"]
        available = present()
    elif stage in ("asr", "check", "recheck"):
        requested = job.cfg["speech_device"]
        available = speech.present()
        # Launching ORT and the CUDA convolution kernels costs more
        # than CPU recognition on a handful of short utterances.
        if stage != "asr" and requested == "auto":
            plan = "plan.json" if stage == "check" else "retry-lines.json"
            available = available and len(read(job.run / plan)) >= 60
    else:
        return None, False
    if requested == "auto":
        return ("cuda" if available else "cpu"), available
    return requested, False


def child(stage, job, gpu, device=None):
    before = gpu.used()
    peak = before
    samples = 0
    t0 = time.monotonic()
    cpu0 = os.times()
    runtime_home = ROOT / "work" / "runtime-home"
    runtime_home.mkdir(exist_ok=True)
    env = dict(
        os.environ,
        HOME=str(runtime_home),
        XDG_CONFIG_HOME=str(runtime_home / ".config"),
        XDG_DATA_HOME=str(runtime_home / ".local" / "share"),
    )
    env["LOCALDUB_MT_DEVICE"] = "cpu"
    if stage in ("asr", "check", "recheck"):
        speech.set_env(env, device)
    if stage == "translate" and device == "cuda":
        env["LOCALDUB_MT_DEVICE"] = "cuda"
        env["LD_LIBRARY_PATH"] = str(CUDA_LIBS) + ":" + env["LD_LIBRARY_PATH"]
    proc = subprocess.Popen(
        [sys.executable, "-m", "localdub.worker", stage, str(job.run / "config.json")],
        cwd=ROOT,
        env=env,
        start_new_session=True,
        pass_fds=(job.lock_fd,) if getattr(job, "lock_fd", None) else (),
    )
    try:
        while proc.poll() is None:
            value = gpu.used()
            if value is not None:
                peak = value if peak is None else max(peak, value)
                samples += 1
            try:
                proc.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
    except BaseException:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGINT)
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        raise
    cpu1 = os.times()
    cpu_s = cpu1.children_user + cpu1.children_system - cpu0.children_user - cpu0.children_system
    result = read(job.run / (stage + ".json"), {})
    result.update(
        stage=stage,
        pid=proc.pid,
        seconds=round(time.monotonic() - t0, 3),
        before_mib=before,
        peak_mib=peak,
        after_mib=gpu.used(),
        samples=samples,
        cpu_seconds=round(cpu_s, 3),
        mean_cpu_cores=round(cpu_s / max(0.001, time.monotonic() - t0), 3),
        returncode=proc.returncode,
    )
    if device:
        result["device"] = device
    if proc.returncode and not result.get("error"):
        result["error"] = f"{stage} 子进程异常退出，状态码 {proc.returncode}"
    return result


def orchestrate(job, t0):
    gpu = Gpu()
    info = {
        "device": gpu.name,
        "version": __version__,
        "input_ms": job.duration,
        "started": dt.datetime.now().astimezone().isoformat(),
        "offline": "libseccomp IPv4/IPv6 denied",
        "nice": os.nice(0),
        "cpu_threads": THREADS,
        "stages": [],
        "status": "running",
    }
    print(f"{gpu.name}  |  {job.duration / 1000:g} 秒  |  已禁止 IPv4/IPv6 联网")
    print(f"任务目录 {job.path}")
    retry = False
    try:
        for stage, label in LABELS.items():
            if stage in ("check", "retry", "recheck") and job.cfg["no_check"]:
                continue
            if stage in ("retry", "recheck") and (not retry or job.cfg["no_retry"]):
                continue
            device, can_retry = choose_device(stage, job)
            suffix = f" [{device.upper()}]" if device else ""
            print(f"▶ {label}" + suffix, flush=True)
            rec = child(stage, job, gpu, device)
            info["stages"].append(rec)
            if can_retry and rec.get("error") and not rec.get("input_error"):
                print(f"  CUDA {label}进程已退出，改用 CPU 继续。", flush=True)
                rec = child(stage, job, gpu, "cpu")
                info["stages"].append(rec)
            if rec.get("error"):
                raise DubError(f"{label}失败。{rec['error']}")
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
            write(job.run / "metrics.json", info)
            if stage == job.cfg["stop_after"]:
                info["status"] = "paused"
                break
        else:
            info["status"] = "complete"
            print(f"视频 {job.mp4}\n字幕 {job.zh}\n校对 {job.path / 'review.html'}")
            if folder := explorer_path(job.path):
                print(f"在 Windows 资源管理器打开 {folder}")
    except KeyboardInterrupt:
        info["status"] = "interrupted"
        raise
    except BaseException as exc:
        info["status"] = "failed"
        info["error"] = str(exc)
        raise
    finally:
        info["seconds"] = round(time.monotonic() - t0, 3)
        info["peak_mib"] = max(
            (s["peak_mib"] for s in info["stages"] if s["peak_mib"] is not None), default=None
        )
        info["finished"] = dt.datetime.now().astimezone().isoformat()
        gpu.close()
        write(job.run / "metrics.json", info)
        write(job.path / "last-run.json", info)
        print(f"总耗时 {info['seconds']:.2f} 秒。记录 {job.run / 'metrics.json'}")


def interrupted(*_):
    raise KeyboardInterrupt


def main():
    args = parser().parse_args()
    t0 = time.monotonic()
    signal.signal(signal.SIGTERM, interrupted)
    try:
        local_environment()
        deny_ip()
        with (ROOT / "work" / "dub.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DubError(
                    "本项目已在处理视频。为保护 4 GB 显存，请待其结束后再运行。"
                ) from exc
            job = finalize_config(args)
            job.lock_fd = lock.fileno()
            orchestrate(job, t0)
    except (DubError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已中断。再次运行相同命令可继续。", file=sys.stderr)
        return 130
    return 0
