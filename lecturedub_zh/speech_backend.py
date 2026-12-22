"""CUDA libraries and one local Whisper model per speech worker."""

from __future__ import annotations

import os
import signal
from pathlib import Path
import sysconfig

from .common import MODELS, THREADS


def set_env(env, device):
    env["LECTUREDUB_ZH_SPEECH_DEVICE"] = device
    if device == "cuda":
        site = Path(sysconfig.get_path("purelib"))
        cuda = [str(p) for p in sorted((site / "nvidia").glob("*/lib"))]
        env["LD_LIBRARY_PATH"] = ":".join([*cuda, env["LD_LIBRARY_PATH"]])


def device():
    return os.environ.get("LECTUREDUB_ZH_SPEECH_DEVICE", "cpu")


def model():
    from faster_whisper import WhisperModel

    return WhisperModel(
        str(MODELS / "whisper"),
        device=device(),
        compute_type="int8_float16" if device() == "cuda" else "int8",
        cpu_threads=THREADS,
        num_workers=1,
        local_files_only=True,
    )


def run_device(device, auto, run):
    """The caller waits for each worker. Code 2 is a bad input, not a device failure."""
    rc = run(device)
    if device == "cuda" and rc == -signal.SIGABRT:
        print("CUDA 进程异常中止，将在新进程中重试一次。", flush=True)
        rc = run("cuda")
    if rc in (130, -signal.SIGINT, -signal.SIGTERM):
        return 130
    if device == "cuda" and auto and rc not in (0, 2):
        print("CUDA 工作进程已退出，将在独立的 CPU 进程中继续。", flush=True)
        rc = run("cpu")
    return 130 if rc in (-signal.SIGINT, -signal.SIGTERM) else rc
