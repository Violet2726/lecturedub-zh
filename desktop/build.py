"""Build the per-user x64 installer. No runtime assets or user media enter this package."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lecturedub_zh import __version__
from scripts.assets import ASSETS, ROOT, fetch

DESKTOP = ROOT / "desktop"
PROJECT = DESKTOP / "LectureDub" / "LectureDub.csproj"


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def engine(dest):
    source = dest / "engine"
    for pattern in (
        "lecturedub_zh/*.py",
        "lecturedub_zh/*.json",
        "lecturedub_zh/*.js",
        "lecturedub_zh/*.html",
        "assets.lock.json",
        "requirements.lock",
        "scripts/assets.py",
        "scripts/windows.py",
        "scripts/verify.py",
        "scripts/verify_mix.py",
    ):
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
            if folder == payload:
                print(f'Delete "{name}\\Uninstall.exe"', file=output)
            print(f'RMDir "{name}"', file=output)
            print("${EndIf}", file=output)

        emit(payload, "$Tree")


def build(output, cache):
    if sys.platform != "win32":
        raise SystemExit("Run on x64 Windows with .NET 10 SDK and Python 3.12 or later.")
    assets = [a for a in ASSETS if a["group"] == "windows-build"]
    tools = [fetch(a, root=cache) for a in assets]
    run("dotnet", "restore", PROJECT, "--locked-mode")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-", dir=cache) as folder:
        stage = Path(folder)
        payload = stage / "payload"
        run("dotnet", "publish", PROJECT, "--no-restore", "-c", "Release", "-o", payload)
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
        enable_utf8(payload / "python/python.exe")
        index_python(payload)
        # Index the exact DLLs that ship, using the same LibVLC API as playback.
        run(
            "dotnet",
            "run",
            "--project",
            DESKTOP / "Tests",
            "-c",
            "Release",
            "--",
            "--check-player",
            payload / "libvlc/win-x64",
        )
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
        with (stage / name).open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        shutil.copyfile(stage / name, target)
        (output / (name + ".sha256")).write_text(f"{checksum}  {name}\n", encoding="ascii")
        print(target, checksum)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, default=ROOT / "dist")
    p.add_argument("--cache", type=Path, default=ROOT / "build")
    args = p.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    build(args.output.resolve(), args.cache.resolve())
