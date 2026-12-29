"""Project lock, run selection and publication of one coherent edition.

Only the controller commits. Workers can populate the run's private directory and
the reusable content cache, but cannot replace a published track or working copy.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from pathlib import Path
import sys
import os
import re
import shutil

from .common import (
    DubError,
    Job,
    digest,
    move_new,
    file_identity,
    hold_reader,
    read,
    sha,
    rollback_moves,
    sync_directory,
    sync_file,
    valid,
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


def _save_identity(path, record):
    # Accidental edits must not turn an attempt into a committed edition.
    write(path, dict(record, state_digest=digest(record)), durable=True)


def _identity(folder):
    record = read(folder / "job.json", {})
    if "switch" in record and (not record.get("attempt") or "state_digest" not in record):
        raise DubError("项目切换记录不完整，未移动任何文件。", kind="cache")
    if "state_digest" in record and record.pop("state_digest") != digest(record):
        raise DubError("项目版本记录校验失败，未移动任何文件。", kind="cache")
    if (
        not isinstance(record.get("sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
        or (
            "current" not in record and record.keys() & {"proof", "origins", "attempt", "completed"}
        )
        or not isinstance(record.get("media"), dict)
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
        if "working_files" in read(path, {}):
            # This run had a commit pointer. Never promote its uncommitted metrics by date.
            raise DubError("缺少项目版本指针，已保留历史与工作稿。", kind="cache")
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


def _fingerprint(path):
    if not _ordinary(path).exists():
        return None
    if not path.is_file():
        raise DubError(f"恢复路径不是普通文件。{path}", kind="conflict")
    return sha(path)


def _hashes(mapping):
    return (
        isinstance(mapping, dict)
        and not mapping.keys() - set(FILES)
        and all(
            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
            for value in mapping.values()
        )
    )


def _sync_switch(folder, work):
    for path in (work / ".cache", work, folder / ".cache", folder):
        if path.is_dir():
            sync_directory(path)


def _resolve(folder, work, identity):
    """Validate the *whole* journal before the first move or deletion."""
    plan = _ordinary(work / "rollback.json")
    attempt = identity["attempt"]
    committed = identity.get("current") == attempt
    backups = {p.name for p in work.glob("old-*")}
    if not plan.exists():
        if backups or "switch" in identity:
            raise DubError(f"缺少发布记录，请检查保留的原件和候选文件。{work}", kind="cache")
        return
    record = read(plan, {})
    files, originals = record.get("files"), record.get("originals")
    retained = record.get("retained")
    if (
        not all(_hashes(m) for m in (files, originals, retained))
        or originals.keys() - files.keys()
        or retained.keys() & files.keys()
        or backups - {"old-" + Path(name).name for name in originals}
        or record.get("digest") != digest(attempt, files, originals, retained)
        or ("switch" in identity and identity["switch"] != record.get("digest"))
    ):
        raise DubError(f"发布记录损坏或备份不符，已保留工作稿和备份。{work}", kind="cache")
    if identity.get("current"):
        latest(folder)
    for name in set(FILES) - files.keys():
        if _fingerprint(work / name) not in (None, retained.get(name)):
            raise DubError(f"暂存目录存在未登记的内容，保留现场。{name}", kind="conflict")
    moves = []
    for name, expected in reversed(files.items()):
        staged, target = work / name, folder / name
        backup = work / ("old-" + target.name)
        if committed:
            old = _fingerprint(backup)
            if (
                _fingerprint(target) != expected
                or _fingerprint(staged) is not None
                or old not in (None, originals.get(name))
            ):
                raise DubError(f"已提交的文件或备份已改变，保留现场。{target}", kind="conflict")
            if name in TRACKS[:2] and name in originals:
                previous = work.parent / ("previous-" + name)
                saved = _fingerprint(previous)
                if saved is None and old is not None:
                    moves.append((backup, previous))
                elif saved != originals[name]:
                    raise DubError(f"无法核对原稿备份，保留现场。{previous}", kind="conflict")
        else:
            moves.extend(
                rollback_moves(target, staged, backup, expected, originals.get(name), _fingerprint)
            )
    for name, expected in retained.items():
        if _fingerprint(folder / name) != expected:
            raise DubError(f"复用文件已改变，保留现场。{name}", kind="conflict")
    for source, target in moves:
        if target.exists() and source.samefile(target):
            sync_directory(target.parent)
            source.unlink()
        else:
            move_new(source, target)
    _sync_switch(folder, work)
    # A writer outside the project lock can also change a restored file.
    if (
        not committed
        and moves
        and any(_fingerprint(folder / name) != originals.get(name) for name in files)
    ):
        raise DubError("回滚期间文件已变化，保留候选与恢复记录。", kind="conflict")
    # A committed switch can retire a working script only after its archival
    # copy is durable. The journal still governs any interruption here.
    if committed:
        if moves:
            sync_directory(work.parent)
        for name in originals:
            (work / ("old-" + Path(name).name)).unlink(missing_ok=True)
        sync_directory(work)
    if "switch" in identity:
        if _identity(folder) != identity or read(plan) != record:
            raise DubError("恢复期间项目记录发生变化，已保留现场。", kind="conflict")
        del identity["switch"]
        _save_identity(folder / "job.json", identity)
    plan.unlink()
    sync_directory(work)


def _keep_working_copies(folder, work):
    """Never discard the last copy of a script moved by an external editor."""
    staged = [name for name in TRACKS[:2] if (work / name).exists()]
    if not staged:
        return
    before = read(_ordinary(work.parent / "config.json"), {}).get("working_files")
    if not isinstance(before, dict) or not all(name in before for name in staged):
        raise DubError(f"无法确认暂存稿来源，请保留 {work}", kind="cache")
    moves = []
    for name in staged:
        original = before[name]
        live = _fingerprint(folder / name)
        if original is None or live == original:
            continue
        candidate = work / name
        backup = work.parent / ("previous-" + name)
        if _fingerprint(backup) == original:
            continue
        staged_hash = _fingerprint(candidate)
        if staged_hash != original:
            if live is None:
                raise DubError(f"原稿缺失且无法核对暂存稿，保留现场。{candidate}", kind="conflict")
            if staged_hash == live:
                continue
            # A separate edit is already live. A distinct, unverified candidate
            # must not be promoted or described as the previous manuscript.
            backup = work.parent / ("unpublished-" + name)
        if _fingerprint(backup) is not None:
            raise DubError(f"改稿备份位置已占用，保留两份文件。{backup}", kind="conflict")
        moves.append((candidate, backup))
    for source, target in moves:
        sync_file(source)
        move_new(source, target)
        sync_directory(target.parent)
        sync_directory(source.parent)
        print(f"外部工作稿已变化，独立副本保留在 {target}", file=sys.stderr)


def _cleanup(work):
    # No old-* file belongs to cleanup. Only a validated plan can retire backups.
    for name in FILES:
        (work / name).unlink(missing_ok=True)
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
        if "switch" in identity:
            raise DubError(f"切换尚未完成，暂存目录缺失，已停止操作。{work}", kind="cache")
        return
    _ordinary(work / ".cache")
    _resolve(folder, work, identity)
    if identity.get("current") != attempt:
        _keep_working_copies(folder, work)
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
        write(run / "metrics.json", metrics, durable=True)
    if metrics:
        try:
            write(folder / "last-run.json", metrics, durable=True)
        except OSError as exc:
            print(f"最近尝试摘要写入失败。{exc}", file=sys.stderr)
            return  # Keep the pending marker so the next open repairs the summary.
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
        if previous.get("media", {}).get("audio") != config["media"].get("audio"):
            raise DubError(
                "所选讲解音轨与原任务不同。请另建任务，保留原稿和成片。", kind="conflict"
            )
        current = previous["current"] if "current" in previous else _history(folder)[0]
        if current:
            latest(folder)
    else:
        previous = {name: config[name] for name in ("input", "sha256", "no_separate", "media")}
        current = None
        # An interrupted first configuration must still leave a recognizable, resumable job.
        _save_identity(identity, dict(previous, current=None))
    job = Job(config, staging=True)
    job.run.mkdir(parents=True)
    sync_directory(job.run.parent)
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
    # Once the attempt is visible, recovery must always find its pending marker.
    (job.work / ".cache").mkdir(parents=True)
    sync_directory(job.run)
    _save_identity(identity, dict(previous, attempt=job.run.name, current=current))
    origins = previous.get("origins", {})
    copied = {}
    for name in TRACKS:
        source = folder / name
        expected = config["working_files"][name] if name in TRACKS[:2] else _value(source)
        if name in origins and expected != origins[name]:
            # Losing a cache entry cannot silently convert an automatic track to
            # a human import. Only an explicit resubmission may replace its origin.
            option = "english" if name == ".cache/asr.json" else "chinese"
            if not config.get(option):
                raise DubError(
                    f"{name} 的来源记录缺失或损坏。请还原备份，或核对后新建任务并指定字幕（--{option}）。",
                    kind="cache",
                )
            continue
        if config["stop_after"] == "asr" and name in ("zh.srt", ".cache/translation.json"):
            continue
        copied[source.name] = expected
        if expected is not None:
            shutil.copyfile(source, job.work / name)
    job.ensure_current()
    controls = control_files(job)
    for name, expected in copied.items():
        if controls[name] != expected:
            raise DubError(f"暂存副本与输入不符，未交给生成进程。{name}", kind="conflict")
    job.handoff = digest(controls)
    return job


def control_files(job):
    """Small records consumed by later workers. Media have their own content checks."""
    paths = (
        job.en,
        job.zh,
        job.asr,
        job.translation,
        job.cache / "extract.json",
        job.cache / "separate.json",
        job.cache / "reference.json",
        job.run / "plan.json",
        job.run / "retry-lines.json",
        job.run / "selected.json",
        job.run / "review.json",
        job.work / ".cache/alignment.json",
    )
    return {path.name: _fingerprint(path) for path in paths}


def stage_files(job, stage, result):
    """Derive both the publisher's and the consumer's file sets from the same contract.

    Large media already have a producer hash. The controller reads actual bytes
    independently at the switch, including any explicitly reused copies.
    """
    staged, retained = {}, {}

    def media(name, tag, reuse):
        if type(reuse) is not bool:
            raise DubError(f"缺少 {name} 的复用状态。", kind="cache")
        root = job.path if reuse else job.work
        metadata = _ordinary(root / tag)
        info = read(metadata, {}).get("file")
        if not isinstance(info, dict) or not valid(root / name, info, full=False):
            raise DubError(f"{name} 缺失或与阶段记录不符。", kind="cache")
        dest = retained if reuse else staged
        dest[name], dest[tag] = info.get("sha256"), sha(metadata)
        return info

    stop = job.cfg["stop_after"]
    if stage == "asr":
        staged.update({"en.srt": result.get("english_sha256"), ".cache/asr.json": _value(job.asr)})
    elif stage == "translate":
        staged.update(
            {
                "zh.srt": result.get("chinese_sha256"),
                ".cache/translation.json": _value(job.translation),
            }
        )
    elif stage == "align":
        info = media(".cache/mandarin.wav", ".cache/alignment.json", result.get("reused_timeline"))
        review = read(_ordinary(job.run / "review.json"), {})
        preview = result.get("preview")
        if not review.get("lines") or result.get("proof") != digest(review, info, preview):
            raise DubError("对齐凭据与配音记录不符。", kind="cache")
        if stop == "align" and "studio_options" in job.cfg:
            if not valid(job.work / ".cache/preview.mkv", preview, full=False):
                raise DubError("配音预览缺失。", kind="cache")
            staged[".cache/preview.mkv"] = preview.get("sha256")
    elif stage == "mux":
        media("dubbed.mp4", ".cache/mux.json", result.get("cached"))
        staged["review.json"] = _value(job.work / "review.json")
    if stage == "mux" or stage in ("translate", "align") and stop == stage:
        staged["review.html"] = _value(job.work / "review.html")
    if not _hashes(staged) or not _hashes(retained):
        raise DubError(f"{stage} 缺少发布记录或文件。", kind="cache")
    return staged, retained


def _approved(job, metrics):
    """Match the worker receipts to the controller's in-memory successful results."""
    stop = job.cfg["stop_after"]
    if (
        metrics.get("run") != job.run.name
        or metrics.get("status") != ("paused" if stop else "complete")
        or not isinstance(metrics.get("stages"), list)
    ):
        raise DubError("缺少本轮完整的运行记录。", kind="cache")
    completed, staged, retained = set(), {}, {}
    for stage in metrics["stages"]:
        if not isinstance(stage, dict):
            raise DubError("阶段记录格式无效。", kind="cache")
        if stage.get("returncode") != 0:
            continue  # A failed device attempt can precede the successful CPU run.
        name = stage.get("stage")
        if not isinstance(name, str) or not re.fullmatch("[a-z]+", name) or name in completed:
            raise DubError("阶段记录名称无效或重复。", kind="cache")
        result = read(_ordinary(job.run / (name + ".json")), {})
        if stage.get("receipt") != digest(result):
            raise DubError(f"{name} 阶段凭据缺失或已改变。", kind="cache")
        new, reused = stage_files(job, name, result)
        if result.get("artifacts") != new | reused:
            raise DubError(f"{name} 阶段成果与记录不符。", kind="cache")
        completed.add(name)
        staged.update(new)
        retained.update(reused)

    required = {"asr"}
    if stop != "asr":
        required.add("translate")
    if stop in (None, "align"):
        required.add("align")
    if not stop:
        required.add("mux")
    if not required <= completed:
        raise DubError("缺少发布所需的阶段凭据。", kind="cache")
    if not stop:
        from .review import manifest

        approved = manifest(job)["files"]
        expected = staged | retained
        if any(
            expected[n] != approved.get(n)
            for n in ("en.srt", "zh.srt", ".cache/mandarin.wav", "dubbed.mp4")
        ):
            raise DubError("复核凭据与本轮稿件或媒体不符。", kind="cache")
    return staged, retained


def commit(job, metrics):
    """Only a verified controller result can authorize a switch."""
    stamp = proof(job.run)
    saved = read(job.run / "metrics.json", {})
    if digest(saved) != digest(metrics) or digest(control_files(job)) != job.handoff:
        raise DubError("本轮运行记录已改变。", kind="conflict")
    staged, retained = _approved(job, saved)
    _switch(job, staged, retained, stamp)


def _switch(job, staged, retained, stamp):
    """Switch an approved file set. The job.json replacement is the commit point."""
    folder, work = job.path, job.work
    identity = _identity(folder)
    if (
        identity.get("attempt") != job.run.name
        or identity["sha256"] != job.cfg["sha256"]
        or digest(read(job.run / "config.json")) != digest(job.cfg)
    ):
        raise DubError("项目身份已变化，请重新载入。", kind="conflict")
    review = _fingerprint(job.run / "review.json")
    files, originals = {}, {}
    if any(work.glob("old-*")) or (work / "rollback.json").exists():
        raise DubError("暂存目录已有发布记录或备份。", kind="conflict")
    for name in FILES:
        path = _ordinary(work / name)
        checksum = _fingerprint(path)
        if name not in staged:
            if checksum is not None:
                raise DubError(f"未登记的暂存文件。{name}", kind="conflict")
            continue
        if checksum != staged[name]:
            raise DubError(f"暂存文件缺失或已改变。{name}", kind="cache")
        original = _fingerprint(folder / name)
        if original == checksum:
            retained[name] = checksum
            continue
        if original is not None:
            originals[name] = original
        sync_file(path)
        files[name] = checksum
    for name, expected in retained.items():
        if _fingerprint(folder / name) != expected:
            raise DubError(f"复用文件缺失或已改变。{name}", kind="cache")
    job.ensure_current()
    if _state(folder) != job.cfg["outputs"]:
        raise DubError("运行期间成片或复核文件已变化，已保留现有文件。", kind="conflict")
    sync_directory(work / ".cache")
    journal = work / "rollback.json"
    plan = dict(
        files=files,
        originals=originals,
        retained=retained,
        digest=digest(job.run.name, files, originals, retained),
    )
    write(journal, plan, durable=True)
    if read(journal) != plan or _identity(folder) != identity:
        raise DubError("无法核对项目与回滚记录，未切换文件。", kind="cache")
    # The first edition has no backup names to reveal a lost journal. Bind
    # the intent to the project until all moves and their recovery are done.
    identity["switch"] = plan["digest"]
    _save_identity(folder / "job.json", identity)
    for name in files:
        target = folder / name
        if name in originals:
            move_new(target, work / ("old-" + target.name))
        move_new(work / name, target)
    _sync_switch(folder, work)
    # The source re-read can take minutes. Keep the already verified set
    # stable through that read and the pointer replacement, without a second
    # media pass. POSIX also detects same-size rewrites through st_ctime_ns.
    checks = {folder / name: value for name, value in (files | retained).items()}
    checks.update({work / ("old-" + Path(n).name): h for n, h in originals.items()})
    for name in TRACKS[:2]:
        previous = job.run / ("previous-" + name)
        if name in originals and _ordinary(previous).exists():
            checks[previous] = originals[name]
    with ExitStack() as locks:
        stamps = {}
        for path, expected in checks.items():
            if not _ordinary(path).is_file():
                raise DubError(f"切换时文件缺失。{path}", kind="conflict")
            if os.name == "nt":
                hold_reader(locks, path)
            stamps[path] = file_identity(path)
            if sha(path) != expected:
                raise DubError(f"切换时文件已改变，保留现场。{path}", kind="conflict")
        job.ensure_inputs(publish=True)
        if (
            proof(job.run) != stamp
            or _fingerprint(job.run / "review.json") != review
            or _identity(folder) != identity
            or read(journal) != plan
            or any(not p.is_file() or file_identity(p) != before for p, before in stamps.items())
        ):
            raise DubError("切换时运行证据或回滚记录发生变化。", kind="conflict")
        identity.update(current=job.run.name, proof=stamp, input=str(job.source), media=job.info)
        origins = identity.setdefault("origins", {})
        origins.update({name: staged[name] for name in TRACKS[2:] if name in staged})
        if not job.cfg.get("stop_after"):
            identity["completed"] = job.run.name
        _save_identity(folder / "job.json", identity)
