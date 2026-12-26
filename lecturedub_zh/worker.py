"""A worker is dedicated to exactly one stage. Never load other models here."""

import ctypes
import importlib
import os
import resource
import signal
import sys
import traceback
from pathlib import Path

from .common import DubError, Job, failure_kind, file_identity, read, sha, write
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


def _check_inputs(job, stage):
    """Stop a run whose editable inputs changed while another model was active."""
    stamp = job.cfg.get("source_stat")
    if stamp and (not job.source.is_file() or file_identity(job.source) != stamp):
        raise DubError("运行期间片源发生变化，已停止。请检查原片并重新运行。", kind="conflict")
    if stage in ("extract", "separate", "asr"):
        return
    source = read(job.run / "asr.json", {}).get("english_sha256")
    target = read(job.run / "translate.json", {}).get("chinese_sha256")
    for path, expected in ((job.en, source), (job.zh, target)):
        if expected and (not path.is_file() or sha(path) != expected):
            raise DubError(
                f"运行期间 {path.name} 已修改，保留现有稿件，请重新运行。", kind="conflict"
            )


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
        _check_inputs(job, stage)
        module = importlib.import_module("." + MODULES[stage], "lecturedub_zh")
        data = getattr(module, stage)(job)
        _check_inputs(job, stage)
        if stage == "asr":
            data["english_sha256"] = sha(job.en)
        if stage == "translate":
            data["chinese_sha256"] = sha(job.zh)
        if stage == "mux":
            from .review import make_page

            make_page(job)
        data["worker_peak_rss_mib"] = round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1
        )
        write(result, data)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if not isinstance(exc, DubError):
            traceback.print_exc()
        kind = failure_kind(exc)
        error = str(exc) or type(exc).__name__
        if kind == "disk_full":
            error = "磁盘空间或配额不足。请释放任务目录所在磁盘的空间后续跑。" + error
        elif kind == "gpu_memory":
            error = "CUDA 显存不足。已完成的片段会保留，降低其他显存占用后可续跑。" + error
        try:
            write(result, {"error": error, "error_kind": kind})
        except OSError as log_error:
            print(f"无法保存故障记录。{log_error}。原错误 {error}", file=sys.stderr)
            return 3 if failure_kind(log_error) == "disk_full" else 2
        return 1 if kind in ("gpu_memory", "device") else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
