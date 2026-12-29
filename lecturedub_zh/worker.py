"""A worker is dedicated to exactly one stage. Never load other models here."""

import ctypes
import importlib
import json
import os
import signal
import sys
import traceback
from pathlib import Path

from . import common
from .common import DubError, Job, digest, failure_kind, read, sha, write
from .offline import deny_ip, model_checks, verify_offline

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


# Only these producers may change an existing handoff. The controller
# passes the last accepted digest directly, independently of on-disk receipts.
WRITES = {
    "extract": {"extract.json"},
    "separate": {"separate.json"},
    "asr": {"en.srt", "asr.json"},
    "reference": {"reference.json"},
    "translate": {"zh.srt", "translation.json"},
    "tts": {"plan.json", "selected.json"},
    "check": {"retry-lines.json", "selected.json"},
    "recheck": {"selected.json"},
    "align": {"review.json", "alignment.json"},
}


def usage():
    if os.name == "nt":
        import time

        class Counters(ctypes.Structure):
            _fields_ = [
                ("size", ctypes.c_ulong),
                ("faults", ctypes.c_ulong),
                ("peak", ctypes.c_size_t),
                ("rest", ctypes.c_size_t * 7),
            ]

        memory = Counters()
        memory.size = ctypes.sizeof(memory)
        metrics = dict(worker_cpu_seconds=round(time.process_time(), 3))
        if ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.c_void_p(-1), ctypes.byref(memory), memory.size
        ):
            metrics["worker_peak_rss_mib"] = round(memory.peak / 2**20, 1)
        return metrics

    import resource

    worker = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(
        worker_peak_rss_mib=round(worker.ru_maxrss / 1024, 1),
        child_peak_rss_mib=round(children.ru_maxrss / 1024, 1),
        major_faults=worker.ru_majflt + children.ru_majflt,
        # Linux accounts block I/O in 512-byte units. Cached reads do not
        # count here, nor does this measure the Windows host's disk traffic.
        block_read_mib=round((worker.ru_inblock + children.ru_inblock) / 2048, 2),
        block_write_mib=round((worker.ru_oublock + children.ru_oublock) / 2048, 2),
    )


def main():
    if os.environ.get("LECTUREDUB_ZH_EVENTS") == "1":
        sys.stdout = sys.stderr
    stage, config, expected, pins = sys.argv[1:]
    data = read(Path(config), {})
    if digest(data) != expected or stage not in MODULES:
        print("工作进程配置已变化，拒绝使用。", file=sys.stderr)
        return 2
    job = Job(data, staging=True)
    common.worker_run = job.run
    result = job.run / f"{stage}.json"
    try:
        # Close the worker even when the parent is killed without a chance
        # to clean up. Holding the inherited lock covers the exit interval.
        parent = job.cfg.get("controller_pid")
        if parent and os.name != "nt":
            ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)  # PR_SET_PDEATHSIG
            if os.getppid() != parent:
                return 130
        if os.name == "nt":
            deny_ip()
        else:
            verify_offline()
        from .project import control_files, stage_files

        models, expected_files = json.loads(pins)
        before = control_files(job)
        if digest(before) != expected_files:
            raise DubError("阶段间工作稿、处理计划或缓存记录已变化，请重新运行。", kind="conflict")
        model_checks.update(models)
        previous = {key for key, verified in model_checks.items() if verified}
        job.ensure_current()
        module = importlib.import_module("." + MODULES[stage], "lecturedub_zh")
        data = getattr(module, stage)(job)
        job.ensure_current()
        if stage == "asr":
            data["english_sha256"] = sha(job.en)
        if stage == "translate":
            data["chinese_sha256"] = sha(job.zh)
        if stage == "mux" or (
            stage in ("translate", "align") and job.cfg.get("stop_after") == stage
        ):
            from .review import publish_review

            publish_review(job, stage)
            if stage == "mux":
                # Retain the identities of historical editions without retaining every MP4.
                report = read(job.work / "review.json")
                data.update(files=report["files"], review_digest=report["digest"])
        after = control_files(job)
        for name in before.keys() - WRITES.get(stage, set()):
            if after[name] != before[name]:
                raise DubError(f"阶段执行期间 {name} 已变化。", kind="conflict")
        data["handoff"] = digest(after)
        staged, reused = stage_files(job, stage, data)
        data["artifacts"] = staged | reused
        verified = {key for key, checked in model_checks.items() if checked} - previous
        if verified:
            data["verified_models"] = sorted(verified)
        data.update(usage())
        write(result, data, durable=True)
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
