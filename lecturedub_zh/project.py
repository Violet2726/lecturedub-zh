"""Project lock, run selection and publication of one coherent edition.

Only the controller commits. Workers can populate the run's private directory and
the reusable content cache, but cannot replace a published track or working copy.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sys
import re
import shutil

from .common import (
    DubError,
    Job,
    digest,
    file_identity,
    read,
    sha,
    sync_directory,
    sync_file,
    write,
)
from .offline import exclusive


TRACKS = ("en.srt", "zh.srt", ".cache/asr.json", ".cache/translation.json")
OUTPUTS = (
    ".cache/mandarin.wav",
    ".cache/alignment.json",
    ".cache/preview.mkv",
    "dubbed.mp4",
    ".cache/mux.json",
    "review.json",
    "review.html",
)
FILES = TRACKS + OUTPUTS


def _ordinary(path):
    if path.is_symlink() or path.is_junction():
        raise DubError(f"工作文件不能是链接。{path}", kind="conflict")
    return path


def _run(folder, name):
    if not isinstance(name, str) or not re.fullmatch(r"[0-9][0-9-]{0,63}", name):
        raise DubError("任务记录中的运行编号无效。", kind="cache")
    return _ordinary(folder / "runs" / name)


def _identity(folder):
    record = read(folder / "job.json", {})
    if (
        not record.get("sha256")
        or not isinstance(record.get("input"), str)
        or not isinstance(record.get("origins", {}), dict)
        or record.get("origins", {}).keys() - set(TRACKS[2:])
    ):
        raise DubError("片源记录不完整，请检查 job.json，原文件已保留。", kind="cache")
    return record


def _history(folder):
    """Existing projects have immutable per-run metrics but may lack a commit pointer."""
    fallback = None
    for path in sorted((folder / "runs").glob("*/config.json"), reverse=True):
        run = _run(folder, path.parent.name)
        if not _ordinary(path).is_file():
            continue
        fallback = fallback or run.name
        status = read(_ordinary(run / "metrics.json"), {}).get("status")
        if status in ("complete", "paused"):
            return run.name, fallback
    return None, fallback


def latest(folder):
    """Resolve the active edition. A first interrupted attempt has no published media."""
    identity = _identity(folder)
    if "current" in identity:
        current, attempt = identity["current"], identity.get("attempt")
    else:
        current, attempt = _history(folder)
    if not (current or attempt):
        raise DubError("未找到完整的任务记录，请重新运行生成。", kind="cache")
    run = _run(folder, current or attempt)
    config = read(_ordinary(run / "config.json"), {})
    if (
        config.get("sha256") != identity["sha256"]
        or not isinstance(config.get("media"), dict)
        or type(config["media"].get("duration")) is not int
        or config["media"]["duration"] <= 0
        or not isinstance(config.get("input"), str)
    ):
        raise DubError("任务与运行记录不匹配，已保留原文件。", kind="cache")
    if current and "current" in identity and identity.get("proof") != proof(run):
        raise DubError("已提交的生成记录不完整或发生变化。", kind="cache")
    # A folder may have moved. Never take output or run paths from its configuration.
    return Job({**config, "output": str(folder), "run": str(run)})


def attempt_warning(job):
    """The last attempt is independent of the metrics for the edition on screen."""
    attempt = read(job.path / "job.json", {}).get("attempt")
    if not attempt or attempt == job.run.name:
        return ""
    status = read(_run(job.path, attempt) / "metrics.json", {}).get("status")
    reason = "失败" if status == "failed" else "中断"
    return f"最近一次生成{reason}。当前载入的是上一次提交的版本和本地工作稿。"


def proof(run):
    names = ("config.json", "metrics.json", "asr.json", "translate.json", "align.json", "mux.json")
    return digest([_value(_ordinary(run / name)) for name in names])


def _value(path):
    return sha(path) if path.is_file() else None


def _state(folder):
    return {
        n: file_identity(p) if (p := folder / n).exists() else None for n in (*OUTPUTS, *TRACKS[2:])
    }


def _cleanup(work):
    # Never recursively delete an unknown directory, even in an interrupted run.
    (work / "rollback.json").unlink(missing_ok=True)
    for name in FILES:
        for path in (work / name, work / ("old-" + Path(name).name)):
            path.unlink(missing_ok=True)
    for path in (work / ".cache", work):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()


def recover(folder):
    """Interrupted switch: put moved files back in reverse order. Safe to restart."""
    identity = _identity(folder)
    if not (attempt := identity.get("attempt")):
        return
    run = _run(folder, attempt)
    work = _ordinary(run / "pending")
    if not work.exists():
        return
    _ordinary(work / ".cache")
    plan = _ordinary(work / "rollback.json")
    if not plan.exists() and identity.get("current") != attempt and any(work.glob("old-*")):
        raise DubError(f"缺少发布记录，请检查保留的备份。{work}", kind="cache")
    if plan.exists() and identity.get("current") != attempt:
        record = read(plan, {})
        files, originals = record.get("files"), record.get("originals")
        if (
            not isinstance(files, dict)
            or not isinstance(originals, dict)
            or files.keys() - set(FILES)
            or originals.keys() - files.keys()
            or record.get("digest") != digest(attempt, files, originals)
        ):
            raise DubError(f"发布记录损坏，已保留工作稿和备份。{work}", kind="cache")
        for name, expected in reversed(files.items()):
            staged, target = _ordinary(work / name), _ordinary(folder / name)
            backup = _ordinary(work / ("old-" + target.name))
            if backup.exists():
                if name not in originals or (name in TRACKS and _value(backup) != originals[name]):
                    raise DubError(f"备份内容不符，已保留工作目录。{backup}", kind="cache")
            elif name in originals and not (staged.exists() and target.exists()):
                raise DubError(f"缺少原有文件的回滚备份，已保留现有版本。{backup}", kind="cache")
            if not staged.exists():
                if _value(target) != expected:
                    raise DubError(
                        f"恢复期间 {name} 已变化，保留现有文件与备份。{work}", kind="conflict"
                    )
                os.replace(target, staged)
            if backup.exists():
                if target.exists():
                    raise DubError(
                        f"恢复目标已存在，请检查 {target} 与 {backup}。", kind="conflict"
                    )
                os.replace(backup, target)
        sync_directory(folder / ".cache")
        sync_directory(folder)
    # Terminal metrics are prepared before the switch. If the process died in
    # that gap, the last attempt did not commit, regardless of its exit intent.
    metrics = read(run / "metrics.json", {})
    if identity.get("current") != attempt and metrics.get("status") not in (
        "failed",
        "interrupted",
    ):
        metrics.update(
            run=attempt,
            status="interrupted",
            error_kind="interrupted",
            error="上次生成未完成发布，已恢复工作目录。",
        )
        write(run / "metrics.json", metrics)
    if metrics:
        try:
            write(folder / "last-run.json", metrics)
        except OSError as exc:
            print(f"最近尝试摘要写入失败。{exc}", file=sys.stderr)
    _cleanup(work)


@contextmanager
def locked(folder, *, create=False):
    """All authoritative reads, edits, recovery and generation share this gate."""
    if not create and not (folder / "job.json").is_file():
        raise DubError("未找到任务记录，请重新运行生成。", kind="cache")
    for name in (
        "job.json",
        "last-run.json",
        "runs",
        "edits",
        ".cache",
        "spoken.json",
        "subtitle-layout.json",
        ".cache/edit.lock",
        *FILES,
    ):
        item = _ordinary(folder / name)
        if item.exists() and not (
            item.is_dir() if name in {"runs", "edits", ".cache"} else item.is_file()
        ):
            raise DubError(f"工作路径类型异常，保留现有内容。{item}", kind="conflict")
    cache = folder / ".cache"
    if (
        create
        and not (folder / "job.json").exists()
        and any(
            p != cache or not p.is_dir() or any(q.name != "edit.lock" for q in p.iterdir())
            for p in folder.iterdir()
        )
    ):
        raise DubError(f"该目录已有其他文件，未覆盖。请指定空目录或原任务目录 {folder}")
    cache.mkdir(exist_ok=True)
    with exclusive(cache / "edit.lock") as lock:
        if (folder / "job.json").exists():
            recover(folder)
        yield lock


def begin(config):
    folder = Path(config["output"])
    identity = folder / "job.json"
    if identity.exists():
        previous = _identity(folder)
        if (
            previous["sha256"] != config["sha256"]
            or previous.get("no_separate") != config["no_separate"]
        ):
            raise DubError(
                "输入内容或分离模式已变，请另建任务，保留原任务和手工字幕。", kind="conflict"
            )
        current = previous["current"] if "current" in previous else _history(folder)[0]
    else:
        previous = {name: config[name] for name in ("input", "sha256", "no_separate", "media")}
        current = None
        # An interrupted first configuration must still leave a recognizable, resumable job.
        write(identity, dict(previous, current=None), durable=True)
    job = Job(config, staging=True)
    job.run.mkdir(parents=True)
    names = ("en.srt", "zh.srt")
    if config["subtitles"] == "bilingual":
        names += ("subtitle-layout.json",)
    config["working_files"] = {n: _value(folder / n) for n in names}
    config["outputs"] = _state(folder)
    write(job.run / "config.json", config, durable=True)
    if current and "current" not in previous:
        previous["proof"] = proof(_run(folder, current))
        if read(_run(folder, current) / "metrics.json", {}).get("status") == "complete":
            previous["completed"] = current
    write(identity, dict(previous, attempt=job.run.name, current=current), durable=True)
    (job.work / ".cache").mkdir(parents=True)
    origins = previous.get("origins", {})
    for name in TRACKS:
        source = folder / name
        if name in origins and _value(source) != origins[name]:
            # Losing a cache entry cannot silently convert an automatic track to
            # a human import. Only an explicit resubmission may replace its origin.
            option = "english" if name == ".cache/asr.json" else "chinese"
            if not config.get(option):
                raise DubError(
                    f"{name} 的来源记录缺失或损坏。请还原备份，或核对后新建任务并指定字幕（--{option}）。",
                    kind="cache",
                )
            continue
        if source.is_file():
            shutil.copyfile(source, job.work / name)
    job.ensure_current()
    return job


def commit(job):
    """The final atomic job.json replacement is the only commit point."""
    folder, work = job.path, job.work
    identity = _identity(folder)
    if (
        identity.get("attempt") != job.run.name
        or identity["sha256"] != job.cfg["sha256"]
        or digest(read(job.run / "config.json")) != digest(job.cfg)
    ):
        raise DubError("项目身份已变化，请重新载入。", kind="conflict")
    files = {}
    for name in FILES:
        path = _ordinary(work / name)
        if not path.is_file():
            continue
        checksum = sha(path)
        if name in TRACKS and checksum == _value(folder / name):
            continue
        sync_file(path)
        files[name] = checksum
    approved = {}
    if not job.cfg["stop_after"]:
        from .review import manifest

        approved = manifest(job)["files"]
        if "review.json" not in files or any(
            approved.get(name) != _value(work / name) for name in TRACKS[:2]
        ):
            raise DubError("缺少当前工作稿的有效复核记录。", kind="cache")
    for name, tag in (
        ("dubbed.mp4", ".cache/mux.json"),
        (".cache/mandarin.wav", ".cache/alignment.json"),
    ):
        if not approved and (name not in files or job.cfg["stop_after"] != "align"):
            continue
        recorded = read(job.result(tag), {}).get("file")
        checksum = recorded.get("sha256") if isinstance(recorded, dict) else None
        if (
            not checksum
            or files.get(name, checksum) != checksum
            or (approved and approved.get(name) != checksum)
        ):
            raise DubError(f"{name} 与阶段校验记录不符，保留原版本。", kind="cache")
    sync_directory(work / ".cache")
    # A missing backup must be distinguishable from a newly introduced file.
    # Hash the small authoritative manuscripts, not another copy of every movie.
    originals = {
        name: sha(folder / name) if name in TRACKS else True
        for name in files
        if (folder / name).is_file()
    }
    write(
        work / "rollback.json",
        dict(files=files, originals=originals, digest=digest(job.run.name, files, originals)),
        durable=True,
    )
    job.ensure_current(publish=True)
    if _state(folder) != job.cfg["outputs"]:
        raise DubError("运行期间成片或复核文件已变化，已保留现有文件。", kind="conflict")
    for name in files:
        target = folder / name
        if target.exists():
            os.replace(target, work / ("old-" + target.name))
        os.replace(work / name, target)
    sync_directory(work / ".cache")
    sync_directory(work)
    sync_directory(folder / ".cache")
    sync_directory(folder)
    identity.update(
        current=job.run.name, proof=proof(job.run), input=str(job.source), media=job.info
    )
    identity["origins"] = {name: sha(p) for name in TRACKS[2:] if (p := folder / name).is_file()}
    if not job.cfg.get("stop_after"):
        identity["completed"] = job.run.name
    write(folder / "job.json", identity, durable=True)
