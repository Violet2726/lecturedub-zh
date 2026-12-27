"""Build an isolated, user-owned engine from a pinned local resource kit or an explicit download."""

from __future__ import annotations

import argparse
import concurrent.futures
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.assets import ASSETS, fetch, ok
from lecturedub_zh.common import CODE, DubError, atomic, sha, write
from lecturedub_zh.offline import exclusive


def entries():
    return [a for a in ASSETS if a["group"] in {"windows", "models", "fonts"}]


def pip(*args):
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            *map(str, args),
        ],
        check=True,
    )


def download(directory: Path):
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda a: fetch(a, root=directory), entries()))
    pip(
        "download",
        "--dest",
        directory / "wheelhouse",
        "--no-deps",
        "--only-binary=:all:",
        "--require-hashes",
        "-r",
        CODE / "requirements.lock",
    )


def unpack(source, dest, files):
    """Extract only selected regular files from a previously verified distribution."""
    with ZipFile(source) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            relative = files(Path(member.filename))
            if relative is None:
                continue
            path = dest / relative
            if not path.resolve().is_relative_to(dest.resolve()):
                raise DubError("安装包文件路径越界。")
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as reader, path.open("xb") as writer:
                shutil.copyfileobj(reader, writer, 1 << 20)


def install_tools(package, stage):
    tools = stage / ".tools"
    bindings = stage / "packages/llama_cpp"

    def llama(name):
        dlls = {"llama.dll", "mtmd.dll", "ggml.dll", "ggml-base.dll", "ggml-cuda.dll", "libomp.dll"}
        if name.name in dlls or name.match("ggml-cpu-*.dll") or name.name.startswith("LICENSE"):
            return Path(name.name)

    def wrapper(name):
        if name.parts[0] == "llama_cpp" and name.suffix == ".py":
            return Path(*name.parts[1:])
        if name.name.startswith("LICENSE"):
            return Path(name.name)

    for entry in entries():
        if entry["group"] != "windows":
            continue
        archive = package / entry["path"]
        if archive.name.startswith("ffmpeg-"):
            unpack(
                archive,
                tools,
                lambda p: Path(*p.parts[1:])
                if p.name == "LICENSE.txt"
                or p.parent.name == "bin"
                and (p.suffix == ".dll" or p.name in ("ffmpeg.exe", "ffprobe.exe"))
                else None,
            )
        elif archive.name.startswith("audio-"):
            unpack(
                archive,
                tools / "audio",
                lambda p: Path(p.name) if p.suffix == ".dll" or p.name == "LICENSE" else None,
            )
        elif archive.name.startswith("llama_cpp_python"):
            # Windows wheels can contain AVX-512-only DLLs. Use only the Python bindings.
            unpack(archive, bindings, wrapper)
        elif archive.name.startswith("llama-"):
            unpack(archive, bindings / "lib", llama)


def install_packages(package, stage):
    dest = stage / "packages"
    flags = [
        "install",
        "--no-cache-dir",
        "--no-index",
        "--ignore-installed",
        "--no-deps",
        "--no-compile",
        "--only-binary=:all:",
        "--target",
        dest,
    ]
    pip(
        *flags,
        "--require-hashes",
        "--find-links",
        package / "wheelhouse",
        "-r",
        CODE / "requirements.lock",
    )
    # Compute libraries are too large to distribute with the application.
    # Resolve their filenames from the checked resource lock, never from a directory glob.
    wheels = [package / a["path"] for a in entries() if Path(a["path"]).name.startswith("torch")]
    pip(*flags, *wheels)


def check_tree(stage):
    required = [
        "packages/torch/lib/" + name + ".dll"
        for name in ("cublas64_12", "cublasLt64_12", "cudart64_12", "cufft64_11")
    ] + [
        ".tools/bin/ffmpeg.exe",
        ".tools/bin/ffprobe.exe",
        ".tools/audio/audiocpp.dll",
        ".tools/audio/ggml-cuda.dll",
        "packages/llama_cpp/lib/ggml-cuda.dll",
        "packages/llama_cpp/lib/llama.dll",
        "packages/llama_cpp/lib/ggml-cpu-x64.dll",
    ]
    for name in required:
        if not (stage / name).is_file():
            raise DubError(f"安装缺少 {name}")
    return {name: sha(stage / name) for name in required}


def install(package: Path, home: Path):
    """Unpack into staging first. A failed repair leaves installed dependencies usable."""
    if not package.is_dir():
        raise DubError("未找到离线资源目录。")
    assets = entries()
    for i, entry in enumerate(assets, 1):
        print(f"核验资源 {i}/{len(assets)}    {Path(entry['path']).name}", flush=True)
        fetch(entry, verify=True, root=package)
    for name in ("packages", ".tools", "models", "work"):
        path = home / name
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(home):
            raise DubError("引擎目录不能指向外部位置。")
    with tempfile.TemporaryDirectory(prefix="prepare-", dir=home / "work") as temp:
        stage = Path(temp)
        print("正在离线安装 Python 依赖和 GPU 加速库…", flush=True)
        install_packages(package, stage)
        print("正在展开音视频工具和翻译内核…", flush=True)
        install_tools(package, stage)
        for entry in assets:
            name = entry["path"]
            if entry["group"] == "windows":
                continue
            target = (stage if entry["group"] == "fonts" else home) / name
            if not target.resolve().is_relative_to(home):
                raise DubError("模型路径越界。")
            if ok(target, entry):
                continue
            print(f"写入并核对 {Path(name).name}", flush=True)
            with atomic(target) as tmp:
                shutil.copyfile(package / name, tmp)
                if not ok(tmp, entry):
                    raise DubError(f"复制后校验失败 {name}")
        print("验证运行库完整性…", flush=True)
        hashes = check_tree(stage)
        for name in ("packages", ".tools"):
            (stage / name / ".lecturedub").write_text("managed", encoding="ascii")
            if (home / name).exists() and not (home / name / ".lecturedub").is_file():
                raise DubError(f"发现非工作站管理的目录，不会覆盖 {home / name}")
        installed = []
        try:
            for name in ("packages", ".tools"):
                target = home / name
                if target.exists():
                    target.rename(stage / ("previous-" + name))
                installed.append(name)
                (stage / name).rename(target)
            write(
                home / "installed.json",
                dict(
                    files=hashes,
                    requirements=sha(CODE / "requirements.lock"),
                    resources=sha(CODE / "assets.lock.json"),
                ),
            )
        except BaseException:
            for name in reversed(installed):
                target = home / name
                if target.exists():
                    target.rename(stage / name)
                before = stage / ("previous-" + name)
                if before.exists():
                    before.rename(target)
            raise
    print("引擎已安装。", flush=True)


def main():
    p = argparse.ArgumentParser(description="准备 Windows x64 离线配音引擎")
    p.add_argument("home", type=Path)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--offline", type=Path)
    source.add_argument("--download", type=Path)
    p.add_argument("--pack-only", action="store_true")
    args = p.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        p.error("请使用 Windows x64 Python 3.12。")
    home = args.home.resolve()
    package = (args.offline or args.download).resolve()
    if home == package or home.is_relative_to(package) or package.is_relative_to(home):
        raise DubError("安装位置与离线资源目录必须分开。")
    if str(package).startswith("\\\\") or str(home).startswith("\\\\"):
        raise DubError("请使用本地磁盘上的资源和引擎目录。")
    (home / "work").mkdir(parents=True, exist_ok=True)
    with exclusive(home / "work/dub.lock"):
        if args.download:
            download(package)
        if not args.pack_only:
            install(package, home)


if __name__ == "__main__":
    try:
        main()
    except (OSError, DubError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit("资源准备失败。" + str(exc))
