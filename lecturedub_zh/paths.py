"""Accept local drive-letter paths copied from Windows, as well as WSL paths."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil

from .common import CODE, ROOT, DubError, command


def local_path(value):
    if value is None:
        return None
    raw = str(value)
    if raw.startswith(("\\\\", "//")) or re.match(r"^[A-Za-z][A-Za-z0-9+.-]+://", raw):
        raise DubError("仅支持本机磁盘上的文件。")
    if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", raw) and shutil.which("wslpath"):
        return Path(command(["wslpath", "-u", raw]).decode("utf-8").rstrip("\r\n"))
    path = Path(raw).expanduser()
    if os.name == "nt":
        import ctypes

        if path.drive and not path.is_absolute() or ":" in str(path)[len(path.drive) :]:
            raise DubError("请选择普通的本地文件路径。")
        drive = path.absolute().anchor
        if (
            not re.fullmatch(r"[A-Za-z]:\\", drive)
            or ctypes.windll.kernel32.GetDriveTypeW(drive) == 4
        ):
            raise DubError("不支持网络磁盘。")
    return path


def destination(value):
    """Writable user projects must never be swept up in a runtime replacement."""
    path = local_path(value).resolve()
    if os.name == "nt":
        local_path(path)
    if ROOT != CODE and (
        path.is_relative_to(ROOT) or CODE.name == "engine" and path.is_relative_to(CODE.parent)
    ):
        raise DubError("请在程序和推理资源目录之外选择任务或交付位置。", kind="conflict")
    return path


def explorer_path(folder):
    if not os.getenv("WSL_DISTRO_NAME") or not shutil.which("wslpath"):
        return None
    try:
        return command(["wslpath", "-w", folder]).decode("utf-8").rstrip("\r\n")
    except (OSError, RuntimeError, UnicodeDecodeError):
        return None
