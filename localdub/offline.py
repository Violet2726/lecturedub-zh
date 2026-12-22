"""Restrict this process and its descendants, never change system settings."""

from __future__ import annotations

import ctypes as ct
import errno
import os
import socket

from .common import ROOT, AUDIO_THREADS, DubError


def local_environment():
    # Only lower this process and its descendants. Leave the user's other jobs alone.
    os.nice(max(0, 5 - os.nice(0)))
    cache = ROOT / "work" / "cache"
    tmp = ROOT / "work" / "tmp"
    tmp.mkdir(exist_ok=True, parents=True)
    cache.mkdir(exist_ok=True, parents=True)
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            del os.environ[key]
    sox = ROOT / ".tools" / "sox" / "usr"
    libpath = ":".join(
        filter(None, [str(sox / "lib/x86_64-linux-gnu"), os.environ.get("LD_LIBRARY_PATH", "")])
    )
    os.environ.update(
        {
            "LD_LIBRARY_PATH": libpath,
            "TMPDIR": str(tmp),
            "XDG_CACHE_HOME": str(cache),
            "HF_HOME": str(cache / "huggingface"),
            "TORCH_HOME": str(cache / "torch"),
            "TRITON_CACHE_DIR": str(cache / "triton"),
            "CUDA_CACHE_PATH": str(cache / "nv"),
            "NUMBA_CACHE_DIR": str(cache / "numba"),
            "MPLCONFIGDIR": str(cache / "matplotlib"),
            "TORCHINDUCTOR_CACHE_DIR": str(cache / "inductor"),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HUB_DISABLE_PROGRESS_BARS": "1",
            "GRADIO_ANALYTICS_ENABLED": "False",
            "DO_NOT_TRACK": "1",
            "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": str(AUDIO_THREADS),
            "OMP_WAIT_POLICY": "PASSIVE",
            "KMP_BLOCKTIME": "0",
            "NUMEXPR_NUM_THREADS": str(AUDIO_THREADS),
            "NUMBA_NUM_THREADS": str(AUDIO_THREADS),
            "MKL_NUM_THREADS": str(AUDIO_THREADS),
            "OPENBLAS_NUM_THREADS": str(AUDIO_THREADS),
            "PYTHONUNBUFFERED": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
            "PATH": f"{ROOT}/.tools/bin:{sox}/bin:{ROOT}/.venv/bin:" + os.environ.get("PATH", ""),
        }
    )


class _Cmp(ct.Structure):
    _fields_ = [("arg", ct.c_uint), ("op", ct.c_int), ("a", ct.c_uint64), ("b", ct.c_uint64)]


def deny_ip():
    """Block IPv4/6 sockets, including DNS, for all stages (libseccomp2 on WSL2)."""
    try:
        lib = ct.CDLL("libseccomp.so.2")
    except OSError as exc:
        raise DubError("找不到 libseccomp.so.2，无法启用离线保护。") from exc
    lib.seccomp_init.argtypes = [ct.c_uint32]
    lib.seccomp_init.restype = ct.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ct.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [
        ct.c_void_p,
        ct.c_uint32,
        ct.c_int,
        ct.c_uint,
        ct.POINTER(_Cmp),
    ]
    lib.seccomp_load.argtypes = [ct.c_void_p]
    lib.seccomp_release.argtypes = [ct.c_void_p]
    lib.seccomp_release.restype = None
    ctx = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise DubError("无法创建离线策略。")
    try:
        call = lib.seccomp_syscall_resolve_name(b"socket")
        for family in (socket.AF_INET, socket.AF_INET6):
            cond = _Cmp(0, 4, family, 0)  # SCMP_CMP_EQ
            if lib.seccomp_rule_add_array(ctx, 0x50000 | errno.EPERM, call, 1, ct.byref(cond)):
                raise DubError("离线规则创建失败。")
        if lib.seccomp_load(ctx):
            raise DubError("离线规则加载失败。")
    finally:
        lib.seccomp_release(ctx)
    verify_offline()


def verify_offline():
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except PermissionError:
            continue
        except OSError as exc:
            if exc.errno == errno.EAFNOSUPPORT:
                continue
            raise
        sock.close()
        raise DubError("离线保护未生效，已停止。")
