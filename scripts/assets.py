"""Installer only. Network access is forbidden by the separate inference entrypoint."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = json.loads((ROOT / "assets.lock.json").read_text())


def ok(path, entry):
    if not path.is_file() or path.stat().st_size != entry["size"]:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == entry["sha256"]


def fetch(entry, cn=False, verify=False, *, root=ROOT):
    path = root / entry["path"]
    partial = path.with_name(path.name + ".part")
    if (
        not path.resolve().is_relative_to(root)
        or not partial.resolve().is_relative_to(root)
        or path.is_symlink()
        or partial.is_symlink()
    ):
        raise RuntimeError(f"下载路径越界 {path}")
    if ok(path, entry):
        print("已校验", entry["path"], flush=True)
        return path
    if verify:
        raise RuntimeError(f"缺失或校验错误 {path}")
    path.parent.mkdir(exist_ok=True, parents=True)
    urls = [entry["url"]]
    if "mirror" in entry:
        urls.append(entry["mirror"])
    if cn:
        urls.reverse()
    for i in range(16):
        if partial.exists() and partial.stat().st_size >= entry["size"]:
            if ok(partial, entry):
                os.replace(partial, path)
                print("下载已校验", entry["path"], flush=True)
                return path
            partial.unlink()
            print("校验不符，重新下载", entry["path"], flush=True)
        percent = (partial.stat().st_size if partial.exists() else 0) * 100 / entry["size"]
        print(f"下载 {entry['path']} ({percent:.1f}%)", flush=True)
        url = urls[(i // 2) % len(urls)]
        status = subprocess.run(
            [
                "curl",
                "-q",
                "--http1.1",
                "-fsSL",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--connect-timeout",
                "20",
                "--speed-limit",
                "12000",
                "--speed-time",
                "60",
                "-C",
                "-",
                "-o",
                str(partial),
                url,
            ]
        ).returncode
        if ok(partial, entry):
            os.replace(partial, path)
            print("下载已校验", entry["path"], flush=True)
            return path
        if status == 33:  # server does not implement Range
            partial.unlink(missing_ok=True)
        if status:
            time.sleep(min(12, 1 + i))
    if ok(partial, entry):
        os.replace(partial, path)
        return path
    raise RuntimeError(f"多次下载失败，运行安装命令可继续。{path}")


def _unpack(path, files):
    """Copy only named regular files from a verified release, ignoring links."""
    with tarfile.open(path, "r:*") as archive:
        for member in archive:
            name = Path(member.name).name
            if name not in files or not member.isfile():
                continue
            out, mode = files.pop(name)
            if not out.resolve().is_relative_to(ROOT) or out.is_symlink():
                raise RuntimeError(f"工具解压位置越界 {out}")
            out.parent.mkdir(parents=True, exist_ok=True)
            with (
                archive.extractfile(member) as f,
                tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp,
            ):
                shutil.copyfileobj(f, tmp)
            os.chmod(tmp.name, mode)
            os.replace(tmp.name, out)
    if files:
        raise RuntimeError(f"{path.name} 缺少文件 {sorted(files)}")


def unpack_ffmpeg():
    dest = ROOT / ".tools"
    _unpack(
        ROOT / "vendor/ffmpeg.tar.xz",
        {
            "ffmpeg": (dest / "bin/ffmpeg", 0o755),
            "ffprobe": (dest / "bin/ffprobe", 0o755),
            "LICENSE.txt": (dest / "LICENSE.txt", 0o644),
        },
    )


def unpack_audio(archive):
    cpu = archive["group"] == "cpu"
    dest = ROOT / ".tools" / ("audio-cpu" if cpu else "audio")
    files = {
        "libaudiocpp.so.0.1.0": (dest / "libaudiocpp.so", 0o755),
        "LICENSE": (dest / "LICENSE", 0o644),
    }
    if cpu:
        # The portable build selects a compatible CPU kernel from its own directory.
        # Install real files at their SONAMEs, never follow archive symlinks.
        for stem in ("libggml", "libggml-base"):
            files[stem + ".so.0.12.0"] = (dest / (stem + ".so.0"), 0o755)
        for arch in (
            "x64",
            "sse42",
            "sandybridge",
            "ivybridge",
            "piledriver",
            "haswell",
            "skylakex",
            "cannonlake",
            "icelake",
            "cascadelake",
            "cooperlake",
            "alderlake",
            "zen4",
            "sapphirerapids",
        ):
            lib = f"libggml-cpu-{arch}.so"
            files[lib] = (dest / lib, 0o755)
    else:
        files["GCC-RUNTIME-LICENSE"] = (dest / "GCC-RUNTIME-LICENSE", 0o644)
    _unpack(ROOT / archive["path"], files)


def install(cn, entries):
    uv = ROOT / ".venv" / "bin" / "uv"
    wheels = [
        str(ROOT / e["path"])
        for e in entries
        if e["group"] != "mt-gpu" and e["path"].endswith(".whl")
    ]
    cmd = [
        str(uv),
        "pip",
        "install",
        "--python",
        sys.executable,
        "--no-deps",
        "--require-hashes",
        "-r",
        str(ROOT / "requirements.lock"),
    ]
    if cn:
        cmd.extend(["--default-index", "https://pypi.tuna.tsinghua.edu.cn/simple"])
    subprocess.run(cmd, check=True)
    # Large local wheels are already size- and hash-checked against the
    # platform-specific lock. Never perform a secondary dependency resolution.
    subprocess.run(
        [str(uv), "pip", "install", "--python", sys.executable, "--offline", "--no-deps", *wheels],
        check=True,
    )
    subprocess.run([str(uv), "pip", "check", "--python", sys.executable], check=True)
    if any(e["group"] == "mt-gpu" for e in entries):
        for group, prefix in [("llama-gpu", "llama_cpp"), ("mt-libs", "nvidia_")]:
            packages = [
                str(ROOT / e["path"])
                for e in entries
                if e["group"] == "mt-gpu" and Path(e["path"]).name.startswith(prefix)
            ]
            subprocess.run(
                [
                    str(uv),
                    "pip",
                    "install",
                    "--offline",
                    "--no-deps",
                    "--target",
                    str(ROOT / ".tools" / group),
                    *packages,
                ],
                check=True,
            )


def selected_assets(groups):
    entries = []
    for entry in ASSETS:
        # CAM++ serves both reference selection and the optional speaker
        # report. Install it in the model store on every backend.
        if "models" in groups and entry["group"] == "evaluation":
            entry = dict(entry, group="models")
        if entry["group"] in groups:
            entries.append(entry)
    if "cpu" in groups:
        # Keep Linux-only additions out of the Windows installation receipt.
        entries = [e for e in entries if not e["path"].startswith("vendor/audio-v")]
        cpu = json.loads((ROOT / "scripts/linux-cpu.lock.json").read_text())
        entries.extend(e for e in cpu if e["group"] in groups)
    return entries


def main():
    parser = argparse.ArgumentParser(description="下载并 SHA-256 校验固定版本的依赖及模型")
    parser.add_argument("--cn", action="store_true", help="优先使用国内镜像")
    parser.add_argument("--verify", action="store_true", help="只检查已下载的文件，不联网")
    parser.add_argument("--install", action="store_true", help="解压 FFmpeg 并安装 Python 依赖")
    parser.add_argument(
        "--groups",
        nargs="+",
        default=["tools", "cuda", "models", "mt-gpu"],
        choices=["tools", "cpu", "cuda", "models", "evaluation", "mt-gpu", "fonts"],
    )
    args = parser.parse_args()
    groups = set(args.groups)
    if "cpu" in groups and groups & {"cuda", "mt-gpu"}:
        parser.error("CPU 安装不需要 CUDA 资源")
    if args.install and (args.verify or "tools" not in groups or not groups & {"cpu", "cuda"}):
        parser.error("安装需要 tools 和 cpu 或 cuda，不能与 --verify 同时使用")
    entries = selected_assets(groups)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda e: fetch(e, args.cn, args.verify), entries))
    if args.install:
        unpack_ffmpeg()
        unpack_audio(next(e for e in entries if e["path"].startswith("vendor/audio-v")))
        install(args.cn, entries)


if __name__ == "__main__":
    main()
