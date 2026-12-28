"""Import a local clear video/audio pair without touching download metadata.

A directory is a convenience input for unencrypted standalone ISO BMFF files.
The only recognized padding is nine literal ASCII zeroes before an ftyp box.
FFmpeg reads a bounded local subfile URL and copies both streams into the
project's content-addressed input cache. We never follow media URLs.
"""

from __future__ import annotations

from pathlib import Path

from .common import (
    ROOT,
    TOOLS,
    DubError,
    atomic,
    command,
    file_identity,
    media_number,
    probe_json,
    digest,
    ff,
    read,
    record,
    source_info,
    valid,
    write,
)


def track_files(folder: Path) -> list[Path]:
    def children(path):
        return sorted(
            p
            for p in path.iterdir()
            if not p.name.startswith(".") and not p.is_symlink() and not p.is_junction()
        )

    direct = children(folder)
    pairs = [p for p in direct if p.is_file() and p.suffix.lower() == ".m4s"]
    if not pairs:
        for path in direct:
            if path.is_dir():
                pairs.extend(
                    p for p in children(path) if p.is_file() and p.suffix.lower() == ".m4s"
                )
                if len(pairs) > 2:
                    break
    if len(pairs) != 2 or pairs[0].parent != pairs[1].parent:
        raise DubError("请选择只含一组本地视频和音频 .m4s 文件的目录，或直接传入视频文件。")
    return pairs


def track_input(path: Path) -> str:
    with path.open("rb") as f:
        head = f.read(21)
    if head[4:8] == b"ftyp":
        return str(path.resolve())
    if head.startswith(b"000000000") and head[13:17] == b"ftyp":
        return f"subfile,,start,9,,:{path.resolve()}"
    raise DubError(f"{path.name} 缺少可识别的 MP4 文件头。仅支持完整、未加密的本地音视频文件。")


def describe(path):
    url = track_input(path)
    info = probe_json(
        command(
            [
                TOOLS / "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,subfile",
                "-show_entries",
                "stream=codec_type,codec_name,codec_tag_string,duration:format=duration",
                "-of",
                "json",
                url,
            ]
        )
    )
    tracks = info.get("streams", [])
    if len(tracks) != 1 or tracks[0].get("codec_type") not in ("audio", "video"):
        raise DubError(f"预期 {path.name} 只包含一条音频或视频轨。")
    stream = tracks[0]
    if stream.get("codec_tag_string") in ("enca", "encv") or not stream.get("codec_name"):
        raise DubError("仅支持普通未加密轨道。")
    duration = media_number(stream.get("duration"), "stream.duration")
    if duration is None:  # Single-track inputs have no other stream to extend the container.
        duration = media_number(info.get("format", {}).get("duration"), "format.duration")
    if duration is None or duration <= 0:
        raise DubError(f"无效的轨道时长 {path.name}。", kind="media")
    return stream["codec_type"], (url, duration, path)


def import_pair(folder: Path, cache: Path | None = None) -> Path:
    files = track_files(folder)
    initial = [file_identity(p) for p in files]

    def ensure_current():
        if [file_identity(p) for p in files] != initial:
            raise DubError("合并期间音视频轨已变化，请待写入完成后重试。", kind="conflict")

    tracks = dict(describe(p) for p in files)
    if set(tracks) != {"video", "audio"}:
        raise DubError("需要一条视频轨和一条音频轨，未找到唯一配对。")
    video, audio = tracks["video"], tracks["audio"]
    if abs(video[1] - audio[1]) > 1.0:
        raise DubError("两条轨道时长差超过一秒，请检查是否选中了同一个视频的完整文件。")
    key = digest("pair-1", record(video[2]), record(audio[2]))
    cache = cache or ROOT / "work/inputs"
    cache.mkdir(exist_ok=True, parents=True)
    dest = cache / (key + ".mp4")
    tag = dest.with_suffix(".json")
    old = read(tag, {})
    if old.get("key") == key and valid(dest, old.get("merged")):
        ensure_current()
        print("已复用本地音视频合并结果。")
        return dest
    print("在项目内合并本地音视频轨，保留源文件。", flush=True)
    with atomic(dest) as tmp:
        ff(
            "-protocol_whitelist",
            "file,subfile",
            "-i",
            video[0],
            "-protocol_whitelist",
            "file,subfile",
            "-i",
            audio[0],
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            "-map_metadata",
            "-1",
            tmp,
        )
        ensure_current()
        if abs(source_info(tmp)["duration"] - video[1] * 1000) > 120:
            raise DubError("合并后时长异常，已保留原文件。")
    write(tag, dict(key=key, merged=record(dest)))
    return dest
