"""Restrict this process and its descendants, never change system settings."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import ctypes as ct
import errno
import os
import socket
import sys
import time
from pathlib import Path

from .common import (
    CODE,
    ROOT,
    AUDIO_THREADS,
    DubError,
    digest,
    file_identity,
    hold_reader,
    notify,
    read,
    sha,
    valid,
)


def installed_trees(record):
    body = dict(record)
    checksum = body.pop("digest", None)
    trees = body.get("trees")
    if (
        not isinstance(trees, dict)
        or trees.keys() != {"packages", ".tools"}
        or checksum != digest(body)
    ):
        return {}
    return trees


def tree_hash(path, verified=None):
    """Include Python modules and any private additions, not only native binaries."""
    from concurrent.futures import Future, ThreadPoolExecutor

    def item(entry):
        if entry.is_symlink() or entry.is_junction():
            raise DubError(f"运行库中不能跟随链接。{entry}", kind="conflict")
        if entry.is_file():
            file = Path(entry)
            if verified is not None and file in verified:
                return verified.pop(file)
            return sha(file) if entry is path else pool.submit(sha, file)
        if not entry.is_dir():
            raise DubError(f"运行库中存在无法核对的文件。{entry}", kind="conflict")
        # DirEntry holds the attributes NTFS already returned with the name.
        with os.scandir(entry) as listing:
            children = sorted(listing, key=lambda p: p.name)
        # Only files run in workers. Resolve each directory in canonical order,
        # independent of scheduling, without recursive waits in the pool.
        parts = [(p.name, item(p)) for p in children]
        return digest(
            [
                (name, value.result() if isinstance(value, Future) else value)
                for name, value in parts
            ]
        )

    if not path.exists() and not path.is_symlink() and not path.is_junction():
        return None
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
        return item(path)


def native_digest(files):
    return digest(sha(CODE / "assets.lock.json"), sha(CODE / "requirements.lock"), files)


def native_files():
    """The installed receipt is not the authority for which binaries to verify."""
    lock = read(CODE / "lecturedub_zh/windows-native.json", {})
    files = lock.get("files")
    if not isinstance(files, dict) or not files or lock.get("digest") != native_digest(files):
        raise DubError("运行库清单缺失或与发行版本不符，请重新安装工作站。", kind="dependency")
    return files


def native_issues(root, files, *, verify):
    missing = []
    for i, (name, (size, checksum)) in enumerate(files.items(), 1):
        path = root / name
        if verify:
            notify("progress", label=f"原生运行库    {path.name}", current=i, total=len(files))
        if not path.resolve().is_relative_to(root) or not valid(
            path, {"bytes": size, "sha256": checksum}, full=verify
        ):
            missing.append(name)
    return missing


OFFLINE = (
    "local models / Python sockets blocked" if os.name == "nt" else "libseccomp IPv4/IPv6 denied"
)


MODEL_GROUPS = frozenset({"models", "evaluation"})

# One controller per run, one fresh interpreter per stage. No trust survives a run.
model_checks: dict[str, bool] = {}


@contextmanager
def pin_models():
    """Hold Windows read-sharing handles from before the first hash until the last worker exits."""
    held = {}
    with ExitStack() as stack:
        if os.name == "nt":
            for item in read(CODE / "assets.lock.json", []):
                if item["group"] not in MODEL_GROUPS:
                    continue
                path = ROOT / item["path"]
                try:
                    before = file_identity(path)
                    hold_reader(stack, path)
                    if file_identity(path) == before:
                        held[digest(item["path"], item["sha256"], before)] = False
                except OSError:
                    # A cache hit needs no weights. An unpinned load still verifies all bytes.
                    continue
        try:
            yield held
        finally:
            held.clear()


def checked_model(path):
    """Only hash model inputs when inference really needs to load them."""
    assets = read(CODE / "assets.lock.json", [])
    if sys.platform == "linux":
        assets = assets + read(CODE / "scripts/linux-cpu.lock.json", [])
    files = [
        (ROOT / item["path"], item)
        for item in assets
        if item["group"] in MODEL_GROUPS and (ROOT / item["path"]).is_relative_to(path)
    ]
    if not files:
        raise DubError("模型不在锁定的资源清单内。", kind="dependency")
    for file, item in files:
        try:
            before = file_identity(file)
            stamp = digest(item["path"], item["sha256"], before)
            if file.resolve().is_relative_to(ROOT) and not file.is_symlink():
                if model_checks.get(stamp):
                    continue
                if (
                    valid(file, {"bytes": item["size"], "sha256": item["sha256"]})
                    and file_identity(file) == before
                ):
                    if stamp in model_checks:
                        model_checks[stamp] = True
                    continue
        except FileNotFoundError:
            pass
        raise DubError(f"模型文件与锁定版本不符，请重新准备资源。{file.name}", kind="dependency")
    return path


@contextmanager
def exclusive(path, *, engine_wait=0):
    with path.open("a") as lock:
        # After forced termination NTFS byte locks can outlive the process.
        # Bound the grace period, never remove or replace a contended lock file.
        deadline = time.monotonic() + (engine_wait or (1.0 if os.name == "nt" else 0))
        announced = False
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason = (
                        "本地引擎仍被占用，请稍后继续生成。"
                        if engine_wait
                        else "另一项本地操作尚未结束，请稍后重试。"
                    )
                    raise DubError(reason, kind="busy") from exc
                if engine_wait and not announced:
                    notify("stage", stage="wait", label="等待其他任务释放本地引擎")
                    announced = True
                time.sleep(min(remaining, 0.25 if engine_wait else 0.05))
        try:
            yield lock
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def local_environment():
    # Only lower this process and its descendants. Leave the user's other jobs alone.
    if hasattr(os, "nice"):
        os.nice(max(0, 5 - os.nice(0)))
    cache = ROOT / "work" / "cache"
    tmp = ROOT / "work" / "tmp"
    tmp.mkdir(exist_ok=True, parents=True)
    cache.mkdir(exist_ok=True, parents=True)
    for key in list(os.environ):
        if key.lower().endswith("_proxy"):
            del os.environ[key]
    os.environ.update(
        {
            "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", ""),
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
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
            "PATH": os.pathsep.join(
                [str(ROOT / ".tools/bin"), str(ROOT / ".venv/bin"), os.environ.get("PATH", "")]
            ),
        }
    )


class _Cmp(ct.Structure):
    _fields_ = [("arg", ct.c_uint), ("op", ct.c_int), ("a", ct.c_uint64), ("b", ct.c_uint64)]


def _audit(event, args):
    if (
        event == "socket.__new__"
        and args[1] in (socket.AF_INET, socket.AF_INET6)
        or event
        in (
            "socket.getaddrinfo",
            "socket.gethostbyname",
            "socket.gethostbyaddr",
            "socket.getnameinfo",
        )
    ):
        raise PermissionError("本地推理禁止网络访问。")


_guarded = False


def deny_ip():
    """Linux inherits seccomp. Ordinary Windows Python children inherit our private startup hook."""
    global _guarded
    if os.name == "nt":
        if not _guarded:
            site = CODE / "lecturedub_zh/pyguard"
            if not (site / "sitecustomize.py").is_file():
                raise DubError("缺少离线启动文件，请重新安装工作站。", kind="dependency")
            sys.addaudithook(_audit)
            # This interpreter's child environment only. Keep other applications
            # and the separate resource installer outside the inference policy.
            paths = [str(site), str(CODE), *os.environ.get("PYTHONPATH", "").split(os.pathsep)]
            os.environ["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(filter(None, paths)))
            os.environ["LECTUREDUB_ZH_OFFLINE"] = "1"
            _guarded = True
        verify_offline()
        return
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
