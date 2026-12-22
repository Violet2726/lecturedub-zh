"""Prepare separate CC BY-NC-SA 4.0 noncommercial test clips. Never imported by dub."""

from __future__ import annotations

import argparse
import concurrent.futures
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lecturedub_zh.common import ROOT, DubError, THREADS, atomic, ff, probe, sha
from lecturedub_zh.offline import deny_ip, local_environment

BASE = "https://cdn.cs50.net/python/2022/x/lectures/0/"
VIDEO = BASE + "lecture0-720p.mp4"
SOURCE = "https://cs50.harvard.edu/python/weeks/0/"
CREDIT = (
    "CS50P Lecture 0, David J. Malan / Harvard University. "
    "Noncommercial clip, CC BY-NC-SA 4.0 https://creativecommons.org/licenses/by-nc-sa/4.0/ "
    + SOURCE
)
DOWNLOADS = ROOT / "work" / "downloads"
RAW = DOWNLOADS / "cs50-raw.mp4"
TOTAL, TAIL, END = 4122235275, 4120246735, 459299050
M = 1024**2
CUTS = [("one-minute", 609.500, 60), ("ten-minutes", 2.250, 600)]
ETAG = '"295c440f753186e179deb09f978e64a1-240"'
SRT_SUM = "719c9905c3908594dd459224b78d5ac9f5cfbc6e06b4dadd67d9f1ea98ecac2c"
HEAD_SUM = "8b8a89e799d2c2b2988e533cf51298c198b6db720cd1995d6dd9c890543ee107"
TAIL_SUM = "a6c6798882e45cd5319ff41b39e5844741a051550bb182980cd71deb5cef65f2"


def segment(offset, hi, part):
    """Ranges are ordinary byte reads from the published, downloadable lecture."""
    failures = 0
    while failures < 20:
        start = offset + (part.stat().st_size if part.exists() else 0)
        if start == hi:
            return
        if start > hi:
            raise RuntimeError(f"片段长度异常 {part}")
        last = min(hi, start + 4 * M) - 1
        cmd = [
            "curl",
            "-q",
            "-fsSL",
            "--http1.1",
            "--connect-timeout",
            "18",
            "--speed-time",
            "60",
            "--speed-limit",
            "15000",
            "--max-time",
            "240",
            "--proto",
            "=https",
            "--max-filesize",
            str(last - start + 1),
            "-H",
            f"If-Match: {ETAG}",
            "-r",
            f"{start}-{last}",
            "-w",
            "%{http_code}:%header{content-range}",
            "-o",
            "-",
            VIDEO,
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE)
        suffix = f"206:bytes {start}-{last}/{TOTAL}".encode()
        if result.stdout.endswith(suffix):
            buf = result.stdout[: -len(suffix)]
            if 0 < len(buf) <= last - start + 1:
                with part.open("ab") as f:
                    f.write(buf)
                if len(buf) == last - start + 1:
                    failures = 0
                    continue
        failures += 1
        time.sleep(min(failures + 1, 10))
    raise RuntimeError("视频片段未下载完整，请稍后重试。")


def fetch_block(off):
    hi = min(off + 16 * M, END)
    done = DOWNLOADS / f"cs50-{off}.ok"
    if done.exists() and done.read_text().strip() == str(hi):
        return
    part = done.with_suffix(".part")
    segment(off, hi, part)
    with RAW.open("r+b") as f:
        f.seek(off)
        f.write(part.read_bytes())
    done.write_text(str(hi))
    part.unlink()
    print(f"已获取视频字节 {off}–{hi - 1}", flush=True)


def download():
    DOWNLOADS.mkdir(exist_ok=True, parents=True)
    for name, lo, hi, expected in (
        ("cs50-header.mp4", 0, 4 * M, HEAD_SUM),
        ("cs50-tail.bin", TAIL, TOTAL, TAIL_SUM),
    ):
        part = DOWNLOADS / name
        segment(lo, hi, part)
        if sha(part) != expected:
            raise RuntimeError("源站视频已变更，不能沿用这些字节范围。")
    if not RAW.is_file():
        with RAW.open("wb") as out:
            out.write((DOWNLOADS / "cs50-header.mp4").read_bytes())
            out.seek(TAIL)
            out.write((DOWNLOADS / "cs50-tail.bin").read_bytes())
        for off in range(4 * M, END, 16 * M):
            (DOWNLOADS / f"cs50-{off}.ok").unlink(missing_ok=True)
    # Fill the last minute first so that it can be tested independently.
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        list(pool.map(fetch_block, reversed(range(4 * M, END, 16 * M))))
    reference = DOWNLOADS / "cs50.srt"
    if not reference.is_file() or sha(reference) != SRT_SUM:
        with atomic(reference) as tmp:
            subprocess.run(
                [
                    "curl",
                    "-q",
                    "-fsSL",
                    "--retry",
                    "3",
                    "--proto",
                    "=https",
                    BASE + "lang/en/lecture0.srt",
                    "-o",
                    str(tmp),
                ],
                check=True,
            )
            if sha(tmp) != SRT_SUM:
                raise RuntimeError("官方字幕版本发生变化。")


def clips(only=None, output=ROOT / "examples", encoder="auto"):
    local_environment()
    deny_ip()
    for name, start, duration in CUTS:
        if only and name != only:
            continue
        dest = output / (name + ".mp4")
        if dest.exists():
            print("已有输入，保留", dest, "请用 --output 指定新目录以重新裁切。")
            continue
        with atomic(dest) as tmp:

            def encode(gpu):
                options = (
                    ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", 20, "-b:v", 0]
                    if gpu
                    else [
                        "-c:v",
                        "libx264",
                        "-threads:v",
                        THREADS,
                        "-preset",
                        "veryfast",
                        "-crf",
                        20,
                    ]
                )
                ff(
                    *(["-hwaccel", "cuda"] if gpu else []),
                    "-ss",
                    f"{start:.6f}",
                    "-i",
                    RAW,
                    "-t",
                    duration,
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0",
                    "-map_metadata",
                    "-1",
                    "-map_chapters",
                    "-1",
                    "-vf",
                    "fps=24,setpts=PTS-STARTPTS",
                    "-af",
                    "asetpts=PTS-STARTPTS",
                    *options,
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "160k",
                    "-movflags",
                    "+faststart",
                    "-metadata",
                    "copyright=" + CREDIT,
                    "-metadata",
                    f"title=CS50P excerpt, {start:.3f}s",
                    tmp,
                )

            try:
                encode(encoder != "cpu")
            except DubError:
                if encoder != "auto":
                    raise
                print("硬件裁切不可用，改用软件 H.264。")
                encode(False)
            video, audio = probe(tmp)["streams"]
            if int(video["nb_frames"]) != 24 * duration or any(
                abs(float(t["duration"]) - duration) > 0.001 for t in (video, audio)
            ):
                raise RuntimeError(f"{name} 长度校验失败。")
        print(dest, duration, "s", sha(dest), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true", help="联网下载公开课程的测试区间")
    parser.add_argument("--only", choices=[row[0] for row in CUTS])
    parser.add_argument(
        "--encoder",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="优先 NVDEC/NVENC，可显式选择软件编码",
    )
    parser.add_argument(
        "--output", type=Path, default=ROOT / "examples", help="裁片输出目录，不覆盖已有文件"
    )
    args = parser.parse_args()
    if args.download:
        download()
    clips(args.only, args.output, args.encoder)
