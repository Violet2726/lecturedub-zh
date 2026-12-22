"""Load only the ggml CUDA backend from the optional wheel.

Its bundled CPU library expects AVX-512. Keep the AVX2-capable main runtime
and register the compatible CUDA plugin through the public ggml API. Never
put the CUDA wheel's Python package or CPU binary on the import path.
"""

from __future__ import annotations

import ctypes as ct
from pathlib import Path

from .common import ROOT, DubError

CUDA_PLUGIN = ROOT / ".tools/llama-gpu/llama_cpp/lib/libggml-cuda.so"
CUDA_LIBS = ROOT / ".tools/mt-libs/nvidia/cu13/lib"
_handles = None


def present():
    return CUDA_PLUGIN.is_file() and all(
        (CUDA_LIBS / name).is_file()
        for name in ("libcublas.so.13", "libcublasLt.so.13", "libcudart.so.13")
    )


def register_cuda():
    global _handles
    if _handles is not None:
        return
    import llama_cpp

    if not present():
        raise DubError("翻译用 GPU 库未安装，可使用 --mt-device cpu。")
    ggml = ct.CDLL(str(Path(llama_cpp.__file__).parent / "lib/libggml.so"))
    cuda = ct.CDLL(str(CUDA_PLUGIN))
    cuda.ggml_backend_cuda_reg.argtypes = []
    cuda.ggml_backend_cuda_reg.restype = ct.c_void_p
    backend = cuda.ggml_backend_cuda_reg()
    if not backend:
        raise RuntimeError("未检测到可用的 ggml CUDA 设备。")
    ggml.ggml_backend_register.argtypes = [ct.c_void_p]
    ggml.ggml_backend_register.restype = None
    ggml.ggml_backend_register(backend)
    _handles = (ggml, cuda)
    if not llama_cpp.llama_supports_gpu_offload():
        raise RuntimeError("当前 llama.cpp 无法使用 CUDA。")
