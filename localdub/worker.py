"""A worker is dedicated to exactly one stage. Never load other models here."""
import importlib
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
        verify_offline()
        module = importlib.import_module("." + MODULES[stage], "localdub")
        data = getattr(module, stage)(job)
        write(result, data)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if not isinstance(exc, DubError):
            traceback.print_exc()
        write(result, {"error": str(exc) or type(exc).__name__})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
