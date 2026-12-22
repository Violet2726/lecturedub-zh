"""Process-local CUDA support for sherpa. Keep CPU and GPU runtimes isolated."""

from __future__ import annotations

import ctypes as ct
import os
import sysconfig
from pathlib import Path

from .common import ROOT, MODELS, valid

LIB = ROOT / ".tools/asr-gpu/lib"
GRAPHS = MODELS / "speech-cuda"

# Files derived from the pinned upstream artifacts in assets.lock.json.
LIBRARIES = {
    "libonnxruntime.so": (
        27691993,
        "d93d9b6a7610b0084f6962eb05da1b56667c81d28031ec68ac45375460a398ff",
    ),
    "libonnxruntime_providers_cuda.so": (
        621463336,
        "435b0190ede487b400432fa161227e287bd8e973b54c21ef788e7a30ce5966f2",
    ),
    "libonnxruntime_providers_shared.so": (
        14632,
        "c6a12593396095f5670160e284c35d1700b7708cf3037b7042e2a5200ccae772",
    ),
}
OUTPUTS = {
    "enc.onnx": (43365465, "64f251796621afe900343dc1019849c19462e537c9a4c87ea971eaa6543a5a79"),
    "enc.data": (1217126400, "7a322c0be27a13d8a6b7c0be9ffaac6d7272c33adfddc11be6eb70d3b5c13955"),
    "qc.onnx": (5786801, "a75b8324d1e2cdda4252c85be4eb9b792c0928d9ed104aba283642d9b8fce1ac"),
    "qc.data": (462011392, "8e8a2c7d9b96f098847b29c58079a2366f3b682d5003d4b7ca5fa2d1569b81b2"),
}


def matches(root, spec, full=False):
    return all(
        valid(root / name, dict(bytes=size, sha256=sha), full=full)
        for name, (size, sha) in spec.items()
    )


def present(full=False):
    return matches(LIB, LIBRARIES, full) and matches(GRAPHS, OUTPUTS, full)


def set_env(env, device):
    env["LOCALDUB_SPEECH_DEVICE"] = device
    if device == "cuda":
        site = Path(sysconfig.get_path("purelib"))
        cuda = [str(p) for p in sorted((site / "nvidia").glob("*/lib"))]
        env["LD_LIBRARY_PATH"] = ":".join([str(LIB), *cuda, env["LD_LIBRARY_PATH"]])


def device():
    return os.environ.get("LOCALDUB_SPEECH_DEVICE", "cpu")


def load_sherpa():
    if device() == "cuda":
        # Same ORT ABI as the CPU wheel. Preload the GPU build before
        # the Python extension's RPATH selects its bundled CPU runtime.
        ct.CDLL(str(LIB / "libonnxruntime.so"), mode=ct.RTLD_GLOBAL)
    import sherpa_onnx

    return sherpa_onnx


def check_provider():
    if (
        device() == "cuda"
        and "libonnxruntime_providers_cuda.so" not in Path("/proc/self/maps").read_text()
    ):
        raise RuntimeError("未能加载 ONNX Runtime CUDA 后端。")
