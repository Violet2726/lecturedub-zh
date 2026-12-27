"""Accept local drive-letter paths copied from Windows, as well as WSL paths."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil

from .common import command


def local_path(value):
    if value is None:
        return None
    raw = str(value)
    if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", raw) and shutil.which("wslpath"):
        return Path(command(["wslpath", "-u", raw]).decode("utf-8").rstrip("\r\n"))
    return Path(raw).expanduser()


def explorer_path(folder):
    if not os.getenv("WSL_DISTRO_NAME") or not shutil.which("wslpath"):
        return None
    try:
        return command(["wslpath", "-w", folder]).decode("utf-8").rstrip("\r\n")
    except (OSError, RuntimeError, UnicodeDecodeError):
        return None
