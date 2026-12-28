"""Build an isolated, user-owned engine from a pinned local resource kit or an explicit download."""

from __future__ import annotations

import argparse
import concurrent.futures
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.assets import ASSETS, fetch, ok
from lecturedub_zh.common import CODE, DubError, atomic, digest, read, sha, write
from lecturedub_zh.offline import exclusive, native_files, native_issues


def entries():
    return [a for a in ASSETS if a["group"] in {"windows", "models", "fonts"}]


def pip(*args):
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-X",
            "utf8",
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


def install_ffmpeg(archive, tools):
    unpack(
        archive,
        tools,
        lambda p: Path(*p.parts[1:])
        if p.name == "LICENSE.txt"
        or p.parent.name == "bin"
        and (p.suffix == ".dll" or p.name in ("ffmpeg.exe", "ffprobe.exe"))
        else None,
    )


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
            install_ffmpeg(archive, tools)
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
    # Install pinned local GPU wheels in the same target transaction as the
    # wheelhouse. Two pip invocations can silently skip part of a shared bin/.
    wheels = stage / "gpu.lock"
    wheels.write_text(
        "".join(
            f"{(package / a['path']).as_uri()} --hash=sha256:{a['sha256']}\n"
            for a in entries()
            if Path(a["path"]).name.startswith("torch")
        ),
        encoding="utf-8",
    )
    pip(
        *flags,
        "--require-hashes",
        "--find-links",
        package / "wheelhouse",
        "-r",
        CODE / "requirements.lock",
        "-r",
        wheels,
    )


def check_tree(stage):
    files = native_files()
    if problems := native_issues(stage, files, verify=True):
        raise DubError(
            f"安装文件缺失或校验失败，共 {len(problems)} 项。{problems[0]}", kind="dependency"
        )
    return {name: checksum for name, (_, checksum) in files.items()}


def _inside(home, name):
    path = home / name
    if path.is_symlink() or path.is_junction() or path.resolve() != path:
        raise DubError(f"引擎目录内不能使用链接。{path}", kind="conflict")
    return path


def recover(home):
    """Recover after a process exit or a blocked rollback without losing the old tree."""
    journal = _inside(home, "work/installing.json")
    if not journal.exists():
        return
    plan = read(journal, {})
    token, changes = plan.get("installation"), plan.get("changes")
    originals = plan.get("originals")
    models = {a["path"]: a for a in entries() if a["group"] == "models"}
    if (
        not isinstance(token, str)
        or not re.fullmatch(r"prepare-[a-f0-9]{32}", token)
        or not isinstance(changes, list)
        or any(
            not isinstance(name, str) or name not in (*models, "packages", ".tools")
            for name in changes
        )
        or len(set(changes)) != len(changes)
        or not isinstance(originals, list)
        or any(name not in changes for name in originals)
        or plan.get("digest") != digest(token, changes, originals)
    ):
        raise DubError(
            "安装恢复记录无效。原有目录已保留，请检查 work/installing.json。", kind="cache"
        )
    stage = _inside(home, "work/" + token)
    marker = _inside(stage, ".lecturedub")
    if not marker.is_file() or marker.read_text(encoding="ascii") != token:
        raise DubError("安装暂存目录身份不明，已停止恢复。", kind="conflict")
    previous = _inside(stage, "previous")
    if not changes and previous.exists():
        raise DubError(f"安装记录缺失，已保留备份。{previous}", kind="cache")
    if read(_inside(home, "installed.json"), {}).get("installation") != token:
        for name in reversed(changes):
            new, target, old = (_inside(root, name) for root in (stage, home, previous))
            if old.exists() and name not in originals:
                raise DubError(f"检测到未登记的备份，已保留。{old}", kind="conflict")
            if name in originals and not (old.exists() or new.exists() and target.exists()):
                raise DubError(f"安装备份缺失，已保留现有版本。{old}", kind="cache")
            if not new.exists():
                intact = (
                    ok(target, models[name])
                    if name in models
                    else (
                        _inside(target, ".lecturedub").is_file()
                        and (target / ".lecturedub").read_text(encoding="ascii") == token
                    )
                )
                if not intact:
                    raise DubError(
                        f"运行库已发生其他变化，原有文件保留在 {previous}", kind="conflict"
                    )
                target.rename(new)
            if old.exists():
                if target.exists():
                    raise DubError(f"目标目录已被占用，保留备份 {old}", kind="conflict")
                old.rename(target)
    elif (previous / "models").exists():
        # A replaced model may have been privately modified. Keep its original bytes.
        saved = home / "work" / ("previous-models-" + token)
        _inside(previous, "models").rename(saved)
        print(f"保留被替换的模型文件 {saved}", flush=True)
    journal.unlink()
    shutil.rmtree(stage)


def install(package: Path, home: Path):
    """Check all resources before switching the runtime and its receipt together."""
    recover(home)
    if not package.is_dir():
        raise DubError("未找到离线资源目录。")
    for name in ("packages", ".tools"):
        path = _inside(home, name)
        marker = _inside(path, ".lecturedub")
        if path.exists() and (
            not marker.is_file()
            or not re.fullmatch(r"managed|prepare-[a-f0-9]{32}", marker.read_text(encoding="ascii"))
        ):
            raise DubError(f"发现非工作站管理的目录，不会覆盖 {path}")
    _inside(home, "installed.json")
    _inside(home, "models")
    assets = entries()
    for i, entry in enumerate(assets, 1):
        print(f"核验资源 {i}/{len(assets)}    {Path(entry['path']).name}", flush=True)
        fetch(entry, verify=True, root=package)
    token = "prepare-" + uuid.uuid4().hex
    stage = home / "work" / token
    stage.mkdir()
    (stage / ".lecturedub").write_text(token, encoding="ascii")
    journal = home / "work/installing.json"

    def checkpoint(changes):
        originals = [name for name in changes if _inside(home, name).exists()]
        write(
            journal,
            dict(
                installation=token,
                changes=changes,
                originals=originals,
                digest=digest(token, changes, originals),
            ),
            durable=True,
        )

    checkpoint([])
    try:
        print("正在离线安装 Python 依赖和 GPU 加速库…", flush=True)
        install_packages(package, stage)
        print("正在展开音视频工具和翻译内核…", flush=True)
        install_tools(package, stage)
        changes = ["packages", ".tools"]
        for entry in assets:
            name = entry["path"]
            if entry["group"] == "windows":
                continue
            if entry["group"] == "models":
                if ok(_inside(home, name), entry):
                    continue
                changes.append(name)
            print(f"写入并核对 {Path(name).name}", flush=True)
            with atomic(stage / name, durable=True) as tmp:
                shutil.copyfile(package / name, tmp)
                if not ok(tmp, entry):
                    raise DubError(f"复制后校验失败 {name}")
        print("验证运行库完整性…", flush=True)
        hashes = check_tree(stage)
        for name in ("packages", ".tools"):
            (stage / name / ".lecturedub").write_text(token, encoding="ascii")
        # The previous installation is never owned by TemporaryDirectory.
        # If rollback itself fails, the journal and its backups survive for retry.
        checkpoint(changes)
        for name in changes:
            target, old = _inside(home, name), stage / "previous" / name
            target.parent.mkdir(exist_ok=True, parents=True)
            if target.exists():
                old.parent.mkdir(exist_ok=True, parents=True)
                target.rename(old)
            (stage / name).rename(target)
        write(
            home / "installed.json",
            dict(
                installation=token,
                files=hashes,
                requirements=sha(CODE / "requirements.lock"),
                resources=sha(CODE / "assets.lock.json"),
            ),
            durable=True,
        )
    finally:
        recover(home)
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
    _inside(home, "work").mkdir(parents=True, exist_ok=True)
    with exclusive(_inside(home, "work/dub.lock")):
        if args.download:
            download(package)
        if not args.pack_only:
            install(package, home)


if __name__ == "__main__":
    try:
        main()
    except (OSError, DubError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit("资源准备失败。" + str(exc))
