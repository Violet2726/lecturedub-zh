"""Local speech recognizers. Each worker loads only the models it needs."""

from __future__ import annotations

import os
import signal
from pathlib import Path
import sys
import sysconfig

from .common import AUDIO_THREADS, MODELS, THREADS


def set_env(env, device):
    env["LECTUREDUB_ZH_SPEECH_DEVICE"] = device
    if device == "cuda" and os.name != "nt":
        site = Path(sysconfig.get_path("purelib"))
        cuda = [str(p) for p in sorted((site / "nvidia").glob("*/lib"))]
        env["LD_LIBRARY_PATH"] = ":".join([*cuda, env["LD_LIBRARY_PATH"]])


def device():
    return os.environ.get("LECTUREDUB_ZH_SPEECH_DEVICE", "cpu")


def use_sensevoice(target):
    return target == "cpu" and sys.platform == "linux" and (MODELS / "sensevoice").is_dir()


def speaker_encoder():
    """Shared 16 kHz CAM++ encoder. Keep vectors in memory only for this comparison."""
    import numpy as np
    import sherpa_onnx

    from .common import DubError
    from .offline import checked_model

    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(checked_model(MODELS / "eval" / "campplus.onnx")),
        num_threads=AUDIO_THREADS,
        debug=False,
        provider="cpu",
    )
    model = sherpa_onnx.SpeakerEmbeddingExtractor(config)

    def embed(x):
        stream = model.create_stream()
        stream.accept_waveform(16000, x)
        stream.input_finished()
        e = np.asarray(model.compute(stream), dtype=np.float64)
        norm = np.linalg.norm(e)
        if not 0 < norm < np.inf:
            raise DubError("声纹提取失败，请检查参考音和待检音轨。")
        return e / norm

    return embed


def sensevoice():
    from .offline import checked_model
    import sherpa_onnx

    folder = checked_model(MODELS / "sensevoice")
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(folder / "model.int8.onnx"),
        tokens=str(folder / "tokens.txt"),
        language="zh",
        use_itn=False,
        num_threads=AUDIO_THREADS,
        provider="cpu",
    )


def model():
    if device() == "cuda":
        from .gpu import load_cuda

        load_cuda()
    from faster_whisper import WhisperModel
    from .offline import checked_model

    return WhisperModel(
        str(checked_model(MODELS / "whisper")),
        device=device(),
        compute_type="int8_float16" if device() == "cuda" else "int8",
        cpu_threads=THREADS,
        num_workers=1,
        local_files_only=True,
    )


def run_device(device, auto, run):
    """Workers reserve 1 for device faults. Never retry input, file or code errors."""
    rc = run(device)
    if device == "cuda" and rc == -signal.SIGABRT:
        print("CUDA 进程异常中止，将在新进程中重试一次。", flush=True)
        rc = run("cuda")
    if rc in (130, -signal.SIGINT, -signal.SIGTERM):
        return 130
    if device == "cuda" and auto and rc in (1, -signal.SIGABRT):
        print("CUDA 工作进程已退出，将在独立的 CPU 进程中继续。", flush=True)
        rc = run("cpu")
    return 130 if rc in (-signal.SIGINT, -signal.SIGTERM) else rc
