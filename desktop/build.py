"""Build the per-user x64 installer. No runtime assets or user media enter this package."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from xml.etree import ElementTree
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lecturedub_zh import __version__
from lecturedub_zh.common import atomic, sha, write, write_text
from scripts.assets import ASSETS, ROOT, fetch

DESKTOP = ROOT / "desktop"
PROJECT = DESKTOP / "LectureDub" / "LectureDub.csproj"


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


ENGINE_FILES = (
    "lecturedub_zh/*.py",
    "lecturedub_zh/pyguard/sitecustomize.py",
    "lecturedub_zh/*.json",
    "lecturedub_zh/*.js",
    "lecturedub_zh/*.html",
    "assets.lock.json",
    "requirements.lock",
    "scripts/assets.py",
    "scripts/windows.py",
    "scripts/verify.py",
    "scripts/verify_mix.py",
    "scripts/verify_translation.py",
)


def inventory(stage):
    """Only archive-supplied code, excluding pip's path-dependent script launchers."""
    return {
        file.relative_to(stage).as_posix(): [file.stat().st_size, sha(file)]
        for folder in (stage / ".tools", stage / "packages")
        for file in sorted(folder.rglob("*"))
        if file.suffix.lower() in {".dll", ".pyd"} or file.name in {"ffmpeg.exe", "ffprobe.exe"}
    }


def native_lock(files):
    from lecturedub_zh.offline import native_digest

    lines = ",\n".join(f"    {json.dumps(k)}: {json.dumps(files[k])}" for k in sorted(files))
    return '{\n  "digest": "' + native_digest(files) + '",\n  "files": {\n' + lines + "\n  }\n}\n"


def lock_runtime(package):
    """Maintainer operation for an updated Windows dependency set, never run on startup."""
    from scripts.windows import entries, install_packages, install_tools

    if sys.platform != "win32" or sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        raise SystemExit("Requires Windows x64 and Python 3.12.")
    package = Path(package).resolve()
    for entry in entries():
        if entry["group"] == "windows":
            fetch(entry, verify=True, root=package)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        install_packages(package, stage)
        install_tools(package, stage)
        write_text(ROOT / "lecturedub_zh/windows-native.json", native_lock(inventory(stage)))


def inputs():
    """Use paths relative to the source tree. Do not disclose host paths or media."""
    patterns = (
        *ENGINE_FILES,
        "LICENSE",
        "NOTICE",
        "MODELS.md",
        "global.json",
        "desktop/README.md",
        "desktop/build.py",
        "desktop/python.manifest",
        "desktop/installer.nsi",
        "desktop/LGPL-2.1.txt",
        "desktop/LectureDub/*.cs",
        "desktop/LectureDub/*.xaml",
        "desktop/LectureDub/*.csproj",
        "desktop/LectureDub/app.manifest",
        "desktop/LectureDub/LectureDub.ico",
        "desktop/LectureDub/Fonts/Inter-*",
        "desktop/LectureDub/packages.lock.json",
        "desktop/Tests/*.cs",
        "desktop/Tests/*.csproj",
        "desktop/Tests/packages.lock.json",
    )
    files = {}
    for pattern in patterns:
        found = list(ROOT.glob(pattern))
        if not found:
            raise RuntimeError(f"Missing build input {pattern}")
        for item in found:
            if not item.is_file() or item.is_symlink() or not item.resolve().is_relative_to(ROOT):
                raise RuntimeError(f"Invalid build input {item}")
            files[item.relative_to(ROOT).as_posix()] = sha(item)
    return dict(sorted(files.items()))


def engine(dest):
    source = dest / "engine"
    for pattern in ENGINE_FILES:
        for item in ROOT.glob(pattern):
            target = source / item.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)
    for file in ("LICENSE", "NOTICE", "MODELS.md"):
        shutil.copyfile(ROOT / file, dest / file)
    shutil.copyfile(DESKTOP / "README.md", dest / "Windows.md")
    shutil.copyfile(DESKTOP / "LGPL-2.1.txt", dest / "LGPL-2.1.txt")
    project = json.loads(
        (PROJECT.parent / "obj/project.assets.json").read_text(encoding="utf-8-sig")
    )
    framework = next(iter(project["project"]["frameworks"].values()))
    for pack in framework["downloadDependencies"]:
        name = pack["name"]
        if not name.lower().startswith(
            ("microsoft.netcore.app.runtime.", "microsoft.windowsdesktop.app.runtime.")
        ):
            continue
        version = pack["version"].split(",")[0].strip("[ ")
        folder = next(
            p
            for root in project["packageFolders"]
            if (p := Path(root) / name.lower() / version).exists()
        )
        for file in folder.iterdir():
            if file.name.upper().startswith(("LICENSE", "THIRD-PARTY-NOTICES")):
                shutil.copyfile(file, dest / (name + "-" + file.name))


def enable_utf8(python):
    """Keep native libraries and Python on the same path encoding without system settings."""
    kits = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/bin"
    mt = shutil.which("mt.exe") or max(kits.glob("*/x64/mt.exe"), default=None)
    if not mt:
        raise SystemExit("Install the Windows SDK manifest tool (mt.exe) to build the installer.")
    run(mt, "-nologo", "-manifest", DESKTOP / "python.manifest", f"-updateresource:{python};#1")
    run(python, "-I", "-B", "-c", "import ctypes; assert ctypes.windll.kernel32.GetACP() == 65001")
    return sha(Path(mt))


def index_python(payload):
    """Precompile only modules loaded by the offline controller, using its own interpreter."""
    run(
        payload / "python/python.exe",
        "-I",
        "-B",
        "-c",
        """
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root / "engine"))
from lecturedub_zh import studio, gpu, voxcpm

loaded = {getattr(module, "__file__", None) for module in sys.modules.values()}
import py_compile

for filename in sorted(name for name in loaded if name and name.endswith(".py")):
    source = Path(filename).resolve()
    if source.is_relative_to(root):
        py_compile.compile(str(source), dfile=str(source.relative_to(root)), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
""",
        payload,
    )


def removals(payload, path):
    """Delete only package entries, never traverse a junction or an unknown folder."""
    with path.open("w", encoding="utf-8-sig") as output:

        def emit(folder, name):
            print(f'!insertmacro IfPlainDirectory "{name}"', file=output)
            for item in sorted(folder.iterdir()):
                target = name + "\\" + item.name.replace("$", "$$")
                if item.is_dir():
                    emit(item, target)
                else:
                    print(f'Delete "{target}"', file=output)
            # An unknown entry should keep its folder without reporting a failed
            # uninstall. Locked package files must leave the retry entry intact.
            print("IfErrors 0 +2", "StrCpy $RemoveFailed 1", sep="\n", file=output)
            if folder == payload:
                print('StrCmp $RemoveFailed "1" +2', file=output)
                print(f'Delete "{name}\\Uninstall.exe"', file=output)
                print("IfErrors 0 +2", "StrCpy $RemoveFailed 1", sep="\n", file=output)
            print(f'RMDir "{name}"', "ClearErrors", sep="\n", file=output)
            print("${EndIf}", file=output)

        emit(payload, "$Tree")


def check_distribution(payload):
    # A portable PDB and the PE debug directory can both reveal the build account.
    if any(payload.rglob("*.pdb")):
        raise RuntimeError("Unexpected debug symbols in release payload.")
    paths = {str(ROOT), str(Path.home()), str(payload.parent)}
    for name in ("LectureDub.dll", "LectureDub.exe"):
        data = (payload / name).read_bytes().lower()
        for path in paths:
            for value in (path, path.replace("\\", "/")):
                if any(value.encode(codec).lower() in data for codec in ("utf-8", "utf-16le")):
                    raise RuntimeError(f"Local build path in {name}")


def build(output, cache):
    if sys.platform != "win32":
        raise SystemExit("Run on x64 Windows with .NET 10 SDK and Python 3.12 or later.")
    os.chdir(ROOT)
    if ElementTree.parse(PROJECT).findtext("./PropertyGroup/Version") != __version__:
        raise RuntimeError("The engine and desktop release versions must match.")
    sources = inputs()
    sdk = subprocess.check_output(["dotnet", "--version"], text=True).strip()
    assets = [a for a in ASSETS if a["group"] == "windows-build"]
    tools = [fetch(a, root=cache) for a in assets]
    run("dotnet", "restore", DESKTOP / "Tests", "--locked-mode")
    run("dotnet", "build", DESKTOP / "Tests", "-c", "Release", "--no-restore")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-", dir=cache) as folder:
        stage = Path(folder)
        payload = stage / "payload"
        run(
            "dotnet",
            "publish",
            PROJECT,
            "--no-restore",
            "-c",
            "Release",
            # A normal Release build has a CodeView path. MSBuild can skip
            # CoreCompile when only debug flags changed. Isolate compilation,
            # reusing just the locked restore, not that DLL or its apphost.
            f"-p:IntermediateOutputPath={stage / 'obj'}/",
            f"-p:OutputPath={stage / 'bin'}/",
            "-p:DebugType=none",
            "-p:DebugSymbols=false",
            "-o",
            payload,
        )
        engine(payload)
        for file in tools:
            if file.name.startswith("cpython-"):
                with tarfile.open(file, "r:gz") as archive:
                    archive.extractall(payload, filter="data")
            elif file.name.startswith("nsis-"):
                with ZipFile(file) as archive:
                    archive.extractall(stage)
        if (
            not (payload / "python/python.exe").is_file()
            or not (payload / "libvlc/win-x64/libvlc.dll").is_file()
        ):
            raise SystemExit("Missing interpreter or media player in the published payload")
        manifest_tool = enable_utf8(payload / "python/python.exe")
        index_python(payload)
        # Index the exact DLLs that ship, using the same LibVLC API as playback.
        run(
            "dotnet",
            "run",
            "--no-build",
            "--project",
            DESKTOP / "Tests",
            "-c",
            "Release",
            "--",
            "--check-player",
            payload / "libvlc/win-x64",
        )
        check_distribution(payload)
        remove = stage / "remove.nsh"
        removals(payload, remove)
        name = f"LectureDub-ZH-{__version__}-win-x64-Setup.exe"
        compiler = next(stage.glob("nsis-*/Bin/makensis.exe"))
        run(
            compiler,
            "/INPUTCHARSET",
            "UTF8",
            "/V2",
            f"/DSOURCE={payload}",
            f"/DREMOVE_LIST={remove}",
            f"/DOUTPUT={stage / name}",
            f"/DVERSION={__version__}",
            DESKTOP / "installer.nsi",
        )
        target = output / name
        if sources != inputs():
            raise RuntimeError("Build inputs changed before publication.")
        checksum = sha(stage / name)
        with atomic(target) as tmp:
            shutil.copyfile(stage / name, tmp)
            if sha(tmp) != checksum:
                raise RuntimeError("Installer copy checksum mismatch.")
        write_text(output / (name + ".sha256"), f"{checksum}  {name}\n")
        write(
            output / (name + ".build.json"),
            dict(
                name=name,
                version=__version__,
                sha256=checksum,
                bytes=target.stat().st_size,
                platform="win-x64",
                dotnet_sdk=sdk,
                build_python=sys.version.split()[0],
                tools={"mt.exe": manifest_tool, **{a["path"]: a["sha256"] for a in assets}},
                application_sha256=sha(payload / "LectureDub.dll"),
                executable_sha256=sha(payload / "LectureDub.exe"),
                source_sha256=sources,
            ),
        )
        print(target, checksum)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, default=ROOT / "dist")
    p.add_argument("--cache", type=Path, default=ROOT / "build")
    args = p.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    build(args.output.resolve(), args.cache.resolve())
