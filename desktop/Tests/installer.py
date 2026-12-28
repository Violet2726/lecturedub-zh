"""Exercise the shipping NSIS switches on Windows, isolated from the installed product."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from desktop.build import DESKTOP, ROOT, removals
from scripts.assets import ASSETS, fetch


def exercise(root, compiler, key):
    import _winapi
    import winreg

    def registered():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as entry:
                return winreg.QueryValueEx(entry, "DisplayVersion")[0]
        except FileNotFoundError:
            return None

    apps, links = root / "apps", root / "links"
    apps.mkdir()
    links.mkdir()
    target = apps / "LectureDub-ZH"
    shortcut = links / "LectureDub ZH.lnk"
    (root / "LectureDub").mkdir()
    shutil.copyfile(DESKTOP / "LectureDub/LectureDub.ico", root / "LectureDub/LectureDub.ico")
    template = (DESKTOP / "installer.nsi").read_text(encoding="utf-8-sig")
    template = (
        template.replace(r"$LOCALAPPDATA\Programs", str(apps))
        .replace("$SMPROGRAMS", str(links))
        .replace("LectureDubZH.Studio", key.split("\\")[-1])
        .replace(r"Software\Microsoft\Windows\CurrentVersion\Uninstall\LectureDub-ZH", key)
    )
    if (
        key not in template
        or "$" in str(root)
        or any(
            s in template
            for s in ("$LOCALAPPDATA", "$SMPROGRAMS", "Software\\Microsoft", "LectureDubZH.Studio")
        )
    ):
        raise ValueError("The test installation must use only private locations.")

    def build(version, *, fail_switch=False):
        script = template
        if fail_switch:
            rename = r'Rename "$Stage" "$INSTDIR"'
            assert script.count(rename) == 2
            script = script.replace(rename, "SetErrors", 1)
        nsi = root / "trial.nsi"
        nsi.write_text(script, encoding="utf-8")
        folder = root / version
        payload = folder / "payload"
        for name in ("LectureDub.dll", "LectureDub.exe", "engine/file", "data/sample"):
            path = payload / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(version)
        listing = folder / "remove.nsh"
        removals(payload, listing)
        exe = folder / "setup.exe"
        subprocess.run(
            [
                compiler,
                "/INPUTCHARSET",
                "UTF8",
                "/V2",
                f"/DSOURCE={payload}",
                f"/DREMOVE_LIST={listing}",
                f"/DOUTPUT={exe}",
                f"/DVERSION={version}",
                nsi,
            ],
            check=True,
            timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return exe

    def run(exe, *, uninstall=False, success=True):
        args = [exe, "/S"]
        if uninstall:
            args.append("_?=" + str(target))
        rc = subprocess.run(args, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW).returncode
        assert (rc == 0) == success, (exe, rc)
        print(exe.relative_to(root), rc, registered())

    old, new, fault = build("1.0.0"), build("2.0.0"), build("1.9.0", fail_switch=True)
    target.mkdir()
    dll = target / "LectureDub.dll"
    uninstaller = target / "Uninstall.exe"
    for path in (uninstaller, dll):
        path.write_bytes(b"foreign")
        run(old, success=False)
        assert path.read_bytes() == b"foreign" and registered() is None
    target.rename(root / "foreign")
    run(old)
    (target / "notes").write_bytes(b"keep")
    run(fault, success=False)
    assert registered() == "1.0.0" and shortcut.is_file()
    assert dll.read_text() == (target / "engine/file").read_text() == "1.0.0"
    run(new)
    assert registered() == dll.read_text() == "2.0.0"
    assert [p.read_bytes() for p in apps.glob("LectureDub-ZH.previous.*/notes")] == [b"keep"]

    # Run a copy and wait for completion. Never let a self-spawned temporary
    # uninstaller outlive the test or erase a directory reached via a junction.
    un = root / "remove.exe"
    shutil.copyfile(uninstaller, un)
    private = root / "private"
    (target / "data").rename(private)
    link = target / "data"
    _winapi.CreateJunction(str(private), str(link))
    try:
        with dll.open("rb"):
            run(un, uninstall=True, success=False)
            assert uninstaller.is_file() and shortcut.is_file() and registered() == "2.0.0"
        run(un, uninstall=True)
        assert registered() is None and not dll.exists() and not shortcut.exists()
        assert not uninstaller.exists() and (private / "sample").read_text() == "2.0.0"
    finally:
        if link.is_junction():
            link.rmdir()


if __name__ == "__main__":
    if os.name != "nt" or not __debug__:
        raise SystemExit("Requires Windows and enabled assertions.")
    import winreg

    tool = next(a for a in ASSETS if a["group"] == "windows-build" and "/nsis-" in a["path"])
    archive = fetch(tool, root=ROOT / "build")
    with tempfile.TemporaryDirectory(prefix="lecturedub-") as folder, ZipFile(archive) as z:
        root = Path(folder).resolve()
        z.extractall(root)
        key = "Software\\LectureDubTest-" + uuid.uuid4().hex
        try:
            exercise(root, next(root.glob("nsis-*/Bin/makensis.exe")), key)
        finally:
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except FileNotFoundError:
                pass
