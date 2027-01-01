"""Time-linked bilingual evidence, published only for the matching media."""

import base64
import json
from pathlib import Path

from .common import CommandError, DubError, Job, digest, ff, read, sha, write, write_text
from .language import read_overrides, reading_notes, spoken
from .common import reading_fingerprint
from .translate import read_origin, translation_notes


def annotate(item, english, glossary, info=None, *, checks=None):
    """The same checks run on text before synthesis and on the chosen recording."""
    notes, evidence = translation_notes(english, item["text"], glossary, checks)
    qc = item.get("qc") or {}
    notes.extend(reading_notes(item["text"], item["spoken"], qc.get("transcript", "")))
    row = dict(
        index=item["index"],
        start=item["start"],
        end=item["end"],
        english=english,
        translation_checks=evidence,
        chinese=item["text"],
        spoken=item["spoken"],
        qc=qc,
        notes=notes,
    )
    if info is None:
        return row
    if "delivery" in item:
        row["delivery"] = item["delivery"]
    if qc.get("limit"):
        notes.append("达到生成上限")
    if qc.get("critical"):
        notes.extend(qc["critical"])
    elif qc.get("suspect"):
        notes.append("回听文字差异较大")
    if qc.get("pitch_deviation_st", 0) > 5.5:
        notes.append("音高与原声差距较大")
    if info["speed"] > 1.45:
        notes.append("语速偏快")
    if item["end"] - item["start"] - info["fitted_ms"] > 1250:
        notes.append("句尾留白较长")
    return dict(
        **row,
        take=item["take"],
        raw_key=item["key"],
        audio_sha256=info["audio"]["sha256"],
        **{
            k: info[k]
            for k in ("raw_ms", "fitted_ms", "speed", "pause_removed_ms", "pause_added_ms")
        },
        speech_end=item["start"] + info["fitted_ms"],
    )


def _draft(job, *, origin=None):
    from .captions import paired
    from .subtitles import read_srt

    en, zh = read_srt(job.en, job.duration), read_srt(job.zh, job.duration)
    overrides = read_overrides(job)
    checks = (read_origin(job) if origin is None else origin).get("checks")
    rows = []
    for cue, page in zip(zh, paired(zh, en), strict=True):
        item = dict(
            index=page.index,
            **cue.json(),
            spoken=overrides.get(cue) or spoken(cue.text, job.cfg.get("readings")),
        )
        rows.append(annotate(item, page.en, job.cfg.get("glossary", {}), checks=checks))
    return dict(video_ms=job.duration, count=len(rows), lines=rows)


def _source_timing(job, report):
    source = read(job.run / "asr.json", {})
    checks = source.get("timing")
    gaps = source.get("speech_gaps", [])
    runs = source.get("word_checks", [])
    if report["lines"] and (gaps or runs):
        # A gap can fall entirely between two captions. Send the reviewer
        # to the preceding cue so the original words are audible in context.
        lines = report["lines"]
        first = 0

        def focus(item):
            return item.get("at_ms", item["interval_ms"][0])

        for issue in sorted(gaps + runs, key=focus):
            start, stop = issue["interval_ms"]
            while first + 1 < len(lines) and lines[first + 1]["start"] <= focus(issue):
                first += 1
            if "collapsed" in issue:
                removed = issue["removed"]
                status = "多词时间重叠" if removed is None else "已重新定位重叠词"
                if removed:
                    status = f"复听后移除 {removed} 个疑似多余词"
            else:
                status = f"自动补回 {issue['added']} 词" if issue["added"] else "疑似漏词"
            message = f"英文识别{status}，请核对 {start / 1000:.2f}–{stop / 1000:.2f} 秒原声"
            if message not in lines[first]["notes"]:
                lines[first]["notes"].append(message)
        if gaps:
            report["speech_gaps"] = gaps
        if runs:
            report["word_checks"] = runs
        report["review"] = [r["index"] for r in lines if r["notes"]]
    if not checks:
        return
    from .subtitles import Cue, overlaps

    intervals = [Cue(*(r["after_ms"] or r["before_ms"]), "") for r in checks]
    lines = report["lines"]
    targets = [Cue(r["start"], r["end"], r["chinese"]) for r in lines]
    for row, ids in zip(lines, overlaps(targets, intervals), strict=True):
        if ids:
            row["source_timing"] = [checks[i] for i in ids]
            if any(not checks[i]["after_ms"] for i in ids):
                row["notes"].append("英文字幕时段内未检测到人声，请核对时间")
    report["review"] = [r["index"] for r in lines if r["notes"]]
    report["source_timing"] = checks


def publish_review(job, stage):
    # Keep the last finished report intact until mux succeeds. A draft can play
    # only the source audio or the current timeline, never a previous MP4.
    report = _draft(job) if stage == "translate" else read(job.run / "review.json")
    job.ensure_current()
    _source_timing(job, report)
    if stage == "mux":
        from .captions import paired
        from .subtitles import read_srt

        en, zh = read_srt(job.en, job.duration), read_srt(job.zh, job.duration)
        expected = [(p.start, p.end, p.en, p.zh) for p in paired(zh, en)]
        recorded = [(r["start"], r["end"], r["english"], r["chinese"]) for r in report["lines"]]
        if recorded != expected:
            raise DubError("当前字幕与复核记录不同，请重新运行。", kind="conflict")
        report["files"] = {
            "en.srt": sha(job.en),
            "zh.srt": sha(job.zh),
            "dubbed.mp4": read(job.result(".cache/mux.json"))["file"]["sha256"],
            ".cache/mandarin.wav": read(job.result(".cache/alignment.json"))["file"]["sha256"],
        }
        report["edition"] = job.run.name
        report["source_sha256"] = job.cfg.get("sha256")
        if job.cfg.get("subtitles") == "bilingual":
            rules = job.path / "subtitle-layout.json"
            report["layout_sha256"] = sha(rules) if rules.is_file() else None
        if checksum := reading_fingerprint(job.path):
            report["files"]["spoken.json"] = checksum
        report.pop("digest", None)
        report["digest"] = digest(report)
        write(job.work / "review.json", report)
    make_page(job, report, stage)


def manifest(job: Job):
    """Bind a coherent file set to the generating run, even after a folder restore."""
    report = read(job.result("review.json"), {})
    checksum = report.pop("digest", None)
    if not report.get("lines") or checksum != digest(report):
        raise DubError("成片复核记录不完整，请先重新执行配音。", kind="cache")
    files = report.get("files")
    if not isinstance(files, dict):
        raise DubError("成片复核记录缺少文件清单。", kind="cache")
    receipt = read(job.run / "mux.json", {})
    if (job.work != job.path or "working_files" in job.cfg) and not (
        receipt.get("review_digest")
        and receipt.get("files")
        and report.get("edition")
        and report.get("source_sha256")
        and (job.cfg.get("subtitles") != "bilingual" or "layout_sha256" in report)
    ):
        raise DubError("未取得合成阶段的完整复核凭据。", kind="cache")
    if (
        ("edition" in report and report["edition"] != job.run.name)
        or ("source_sha256" in report and report["source_sha256"] != job.cfg.get("sha256"))
        or ("files" in receipt and receipt["files"] != files)
        or ("review_digest" in receipt and receipt["review_digest"] != checksum)
    ):
        raise DubError("成片或复核记录与生成版本不同。", kind="conflict")
    return report


def published_report(job: Job):
    """Recheck the edition, layout and manuscript metadata independently of media I/O."""
    folder = job.path
    identity = read(folder / "job.json", {})
    if "working_files" in job.cfg and not {"current", "completed"} <= identity.keys():
        raise DubError("缺少已提交成片的版本记录，请重新生成。", kind="cache")
    if identity and (
        ("current" in identity and identity["current"] != job.run.name)
        or ("completed" in identity and identity["completed"] != job.run.name)
        or identity.get("sha256") != job.cfg["sha256"]
        or read(job.run / "metrics.json", {}).get("status") != "complete"
    ):
        raise DubError("当前版本未生成可交付成片。", kind="conflict")
    report = manifest(job)
    if job.cfg.get("keep_original") and not job.info.get("audio_language"):
        raise DubError(
            "当前版本未记录原声音轨的语言，原成片已保留。请重新生成后再导出。", kind="media"
        )
    files = report["files"]
    if "layout_sha256" in report:
        rules = folder / "subtitle-layout.json"
        if (sha(rules) if rules.is_file() else None) != report["layout_sha256"]:
            raise DubError("字幕布局已改变，请重新生成。", kind="conflict")
    if files.get("spoken.json") != reading_fingerprint(folder):
        raise DubError("指定读稿已改变，需重新生成。", kind="conflict")
    return report


def checked_report(job: Job, *, timeline=False):
    report = published_report(job)
    folder, files = job.path, report["files"]
    paths = ["en.srt", "zh.srt", "dubbed.mp4"]
    if timeline:
        paths.append(".cache/mandarin.wav")
    for name in paths:
        path = folder / name
        if not path.is_file() or path.is_symlink() or sha(path) != files.get(name):
            raise DubError(f"{name} 与成片复核记录不符，请先重新执行配音。", kind="conflict")
    return report


def _illustrate_scope(job, rows):
    """A slide can disambiguate spoken parentheses even before the video is ready."""
    # Bound both seek cost and inline page size, regardless of lecture duration.
    remaining = 16
    for row in rows:
        if not any(e["code"] == "scope" for e in row["evidence"]):
            continue
        if not remaining:
            print("校对页已达到原片预览上限，其余公式保留文字和时间。", flush=True)
            return
        remaining -= 1
        when = (row["a"] + row["b"]) // 2
        seek = max(0, when / 1000 - job.info.get("video_shift_us", 0) / 1e6)
        try:
            frame = ff(
                "-ss",
                f"{seek:.6f}",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                job.source,
                "-map",
                f"0:{job.info['video']}",
                "-frames:v",
                1,
                "-vf",
                "scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1",
                "-threads:v",
                1,
                "-q:v",
                3,
                "-c:v",
                "mjpeg",
                "-f",
                "image2pipe",
                "pipe:1",
            )
        except CommandError as exc:
            print(f"原片预览不可用，保留文字和时间。{exc}", flush=True)
            return
        if frame:
            row["frame"] = base64.b64encode(frame).decode("ascii")
        else:
            print(f"原片 {when / 1000:.3f} 秒附近无画面，保留文字和时间。", flush=True)


def make_page(job: Job, report, stage):
    data = {
        "name": job.source.name,
        "length": job.duration,
        "stage": stage,
        "rows": [
            {
                "a": row["start"],
                "b": row["end"],
                "end": row.get("speech_end", row["end"]),
                "en": row["english"],
                "zh": row["chinese"],
                "flags": row["notes"],
                "evidence": row.get("translation_checks", []),
                "timing": row.get("source_timing", []),
                "spoken": row["spoken"],
                "heard": row["qc"].get("transcript", ""),
                "suspect": row["qc"].get("suspect", False),
                "speed": row.get("speed"),
            }
            for row in report["lines"]
        ],
    }
    if stage != "mux":
        _illustrate_scope(job, data["rows"])
    encoded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    formatter = Path(__file__).with_name("srt_export.js").read_text(encoding="utf-8")
    if stage == "mux":
        player = (
            '<video id="video" src="dubbed.mp4" controls preload="metadata" playsinline '
            'aria-label="中文配音视频"></video>'
        )
    else:
        label, path = (
            ("原声 · 尚未合成", "source.flac")
            if stage == "translate"
            else ("中文配音 · 待混音", "mandarin.wav")
        )
        player = (
            f'<div class="audioOnly"><b>{label}</b><audio id="video" controls preload="metadata" '
            f'src=".cache/{path}" aria-label="{label}"></audio></div>'
        )
    content = (
        template.replace("<!--LECTUREDUB_ZH_PLAYER-->", player)
        .replace("/*LECTUREDUB_ZH_FORMAT*/", formatter)
        .replace("/*LECTUREDUB_ZH_DATA*/", encoded)
    )
    dest = job.work / "review.html"
    if not dest.exists() or dest.read_bytes() != content.encode():
        write_text(dest, content)
