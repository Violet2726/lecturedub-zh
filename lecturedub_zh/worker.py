"""A worker is dedicated to exactly one stage. Never load other models here."""

import ctypes
import importlib
import os
import signal
import sys
import traceback
from pathlib import Path

from .common import DubError, Job, read, write
from .offline import verify_offline

MODULES = {
    "extract": "separate",
    "separate": "separate",
    "asr": "recognize",
    "translate": "translate",
    "reference": "reference",
    "tts": "synthesize",
    "check": "quality",
    "retry": "synthesize",
    "recheck": "quality",
    "align": "render",
    "mux": "render",
}


def main():
    stage, config = sys.argv[1:]
    job = Job(read(Path(config)))
    result = job.run / f"{stage}.json"
    try:
        # Close the worker even when the parent is killed without a chance
        # to clean up. Holding the inherited lock covers the exit interval.
        parent = job.cfg.get("controller_pid")
        if parent:
            ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)  # PR_SET_PDEATHSIG
            if os.getppid() != parent:
                return 130
        verify_offline()
        module = importlib.import_module("." + MODULES[stage], "lecturedub_zh")
        data = getattr(module, stage)(job)
        if stage == "mux":
            from .review import make_page

            make_page(job)
        write(result, data)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if not isinstance(exc, DubError):
            traceback.print_exc()
        write(
            result,
            {"error": str(exc) or type(exc).__name__, "input_error": isinstance(exc, DubError)},
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
