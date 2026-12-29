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
from lecturedub_zh.common import (
    CODE,
    DubError,
    atomic,
    digest,
    read,
    rollback_moves,
    sha,
    sync_directory,
    write,
    write_text,
)
from lecturedub_zh.offline import exclusive, native_files, native_issues, tree_hash, installed_trees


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


TREES = ("packages", ".tools")


def _checkpoint(home, token, before, changes, originals, keep, after):
    state = dict(
        installation=token,
        before=before,
        changes=changes,
        originals=originals,
        keep=keep,
        after=after,
    )
    write(home / "work/installing.json", dict(state, digest=digest(state)), durable=True)


def _check_backups(root, originals):
    # A managed package tree has its own digest. Model backups instead
    # share parent directories, which may not contain unregistered files.
    def check(folder, prefix):
        for item in folder.iterdir():
            name = prefix + item.name
            if name in originals:
                continue
            if (
                not any(key.startswith(name + "/") for key in originals)
                or not _inside(root, name).is_dir()
            ):
                raise DubError(f"安装目录中存在未登记的备份。{item}", kind="conflict")
            check(item, name + "/")

    if root.exists():
        check(root, "")


def recover(home):
    """Validate the entire tree switch before touching any candidate or backup."""
    journal = _inside(home, "work/installing.json")
    if not journal.exists():
        return
    state = read(journal, {})
    checksum = state.pop("digest", None)
    token, changes, originals = (state.get(k) for k in ("installation", "changes", "originals"))
    keep = state.get("keep")
    allowed = set(TREES) | {a["path"] for a in entries() if a["group"] == "models"}
    if (
        checksum != digest(state)
        or not isinstance(token, str)
        or not re.fullmatch(r"prepare-[a-f0-9]{32}", token)
        or not isinstance(changes, dict)
        or not isinstance(originals, dict)
        or changes.keys() - allowed
        or originals.keys() - changes.keys()
        or not isinstance(keep, list)
        or any(name not in originals for name in keep)
        or not all(
            isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h)
            for h in (*changes.values(), *originals.values())
        )
    ):
        raise DubError(
            "安装恢复记录无效。原有目录已保留，请检查 work/installing.json。", kind="cache"
        )
    stage = _inside(home, "work/" + token)
    marker = _inside(stage, ".lecturedub")
    if not marker.is_file() or marker.read_text(encoding="ascii") != token:
        raise DubError("安装暂存目录身份不明，已停止恢复。", kind="conflict")
    previous = _inside(stage, "previous")
    _check_backups(previous, originals)
    receipt = _inside(home, "installed.json")
    current = read(receipt, {})
    committed = current.get("installation") == token and state.get("after") == digest(current)
    if not committed and tree_hash(receipt) != state["before"]:
        raise DubError("安装回执与新旧版本均不符，已保留现场。", kind="cache")

    moves = []
    if changes:
        print("正在核对安装目录、备份和提交记录…", flush=True)
    for name, expected in reversed(changes.items()):
        new, target, old = (_inside(root, name) for root in (stage, home, previous))
        original = originals.get(name)
        if not committed:
            moves.extend(rollback_moves(target, new, old, expected, original, tree_hash))
            continue
        if new.exists() or tree_hash(target) != expected:
            raise DubError(f"安装后文件已改变，保留新旧版本。{target}", kind="conflict")
        if name in keep:
            # Model originals and non-reproducible trees live outside the
            # disposable stage. A crash can happen on either side of each move.
            group, _, tail = name.partition("/")
            kind = "models" if group == "models" else "runtime"
            saved = _inside(home, f"work/previous-{kind}-{token}/" + (tail or name))
            if saved.exists() and not old.exists() and tree_hash(saved) == original:
                continue
            if saved.exists():
                raise DubError(f"备份目录已被占用，已停止清理。{saved}", kind="conflict")
            moves.append((old, saved))
        if tree_hash(old) != original:
            raise DubError(f"原版本备份不完整，已停止清理。{old}", kind="cache")

    for source, target in moves:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise DubError(f"恢复目标已被占用。{target}", kind="conflict")
        source.rename(target)
    if not committed and moves:
        if any(tree_hash(home / name) != originals.get(name) for name in changes):
            raise DubError("恢复期间运行库已变化，保留现场。", kind="conflict")
    if committed and keep:
        print(f"已保留替换前的文件 {home / 'work'}  {token}", flush=True)
    journal.unlink()
    sync_directory(journal.parent)
    shutil.rmtree(stage)


def install(package: Path, home: Path):
    """Check all resources before switching the runtime and its receipt together."""
    recover(home)
    if not package.is_dir():
        raise DubError("未找到离线资源目录。")
    for name in TREES:
        path = _inside(home, name)
        marker = _inside(path, ".lecturedub")
        if path.exists() and (
            not marker.is_file()
            or not re.fullmatch(r"managed|prepare-[a-f0-9]{32}", marker.read_text(encoding="ascii"))
        ):
            raise DubError(f"发现非工作站管理的目录，不会覆盖 {path}")
    receipt = _inside(home, "installed.json")
    before = tree_hash(receipt)
    trees = installed_trees(read(receipt, {}))
    _inside(home, "models")
    assets = entries()
    for i, entry in enumerate(assets, 1):
        print(f"核验资源 {i}/{len(assets)}    {Path(entry['path']).name}", flush=True)
        fetch(entry, verify=True, root=package)
    token = "prepare-" + uuid.uuid4().hex
    stage = home / "work" / token
    stage.mkdir()
    write_text(stage / ".lecturedub", token, durable=True)
    _checkpoint(home, token, before, {}, {}, [], None)
    try:
        print("正在离线安装 Python 依赖和 GPU 加速库…", flush=True)
        install_packages(package, stage)
        print("正在展开音视频工具和翻译内核…", flush=True)
        install_tools(package, stage)
        changes = list(TREES)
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
        for name in TREES:
            write_text(stage / name / ".lecturedub", token, durable=True)
        # Use exactly the bytes verified against the native release manifest.
        # The installed target is independently read back before the receipt switch.
        verified = {
            stage / name: checksum
            for name, checksum in hashes.items()
            if name.startswith(("packages/", ".tools/"))
        }
        fresh = {name: tree_hash(stage / name, verified) for name in changes}
        if verified:
            raise DubError("暂存运行库缺少已核对文件。", kind="conflict")
        for entry in assets:
            name = entry["path"]
            if name in fresh and fresh[name] != entry["sha256"]:
                raise DubError(f"暂存模型与发布清单不同。{name}", kind="conflict")
        originals = {
            name: h for name in changes if (h := tree_hash(_inside(home, name))) is not None
        }
        keep = [name for name, h in originals.items() if name not in TREES or trees.get(name) != h]
        record = dict(
            installation=token,
            files=hashes,
            requirements=sha(CODE / "requirements.lock"),
            resources=sha(CODE / "assets.lock.json"),
            trees={key: fresh[key] for key in TREES},
        )
        record["digest"] = digest(record)
        if tree_hash(receipt) != before:
            raise DubError("准备期间运行库回执已改变。", kind="conflict")
        _checkpoint(home, token, before, fresh, originals, keep, digest(record))
        print("正在切换并回读安装文件…", flush=True)
        for name in changes:
            target, old = _inside(home, name), stage / "previous" / name
            target.parent.mkdir(exist_ok=True, parents=True)
            if name in originals:
                old.parent.mkdir(exist_ok=True, parents=True)
                target.rename(old)
            if target.exists():
                raise DubError(f"安装期间目标已被占用。{target}", kind="conflict")
            (stage / name).rename(target)
        if (
            tree_hash(receipt) != before
            or any(tree_hash(home / name) != fresh[name] for name in changes)
            or any(
                not ok(home / item["path"], item)
                for item in assets
                if item["group"] == "models" and item["path"] not in changes
            )
        ):
            raise DubError("安装切换期间文件已改变。", kind="conflict")
        write(receipt, record, durable=True)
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
