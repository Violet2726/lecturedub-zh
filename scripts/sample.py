"""Prepare separate CC BY-NC-SA 4.0 noncommercial test clips. Never imported by dub."""

from __future__ import annotations

import argparse
import concurrent.futures
from contextlib import ExitStack
import hashlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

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
CUTS = [
    ("one-minute", 609.500, 60),
    ("ten-minutes", 2.250, 600),
    ("course-600", 32.009, 600),
    ("linear", 145.110, 67.830),
    ("scope", 1150.330, 147.160),
    ("bayes", 912.400, 140.000),
    ("binary", 179.700, 131.000),
    ("convolution", 3546.375, 143.375),
]
# Speech-only cuts need the MP4 boxes and the corresponding media bytes.
# Include the preceding keyframe; don't force a short test to fetch the entire section.
SPEECH = {
    "one-minute": (
        378433942,
        441189345,
        "8914de89b7fad42a582eab9bdda84227b7fbefafade946573431f4947989ba5c",
    ),
    "course-600": (
        9014996,
        395211158,
        "b33fac429f8bfa190cb3b2ff51cbdf3ca91a5eac19d9451b443bc537178abdae",
    ),
}
BOX_SUM = "e0c00a07535bfae9757b43690a9842b32d8bd8fe1031b61d9d4255c2f5de856e"
ETAG = '"295c440f753186e179deb09f978e64a1-240"'
SRT_SUM = "719c9905c3908594dd459224b78d5ac9f5cfbc6e06b4dadd67d9f1ea98ecac2c"
HEAD_SUM = "8b8a89e799d2c2b2988e533cf51298c198b6db720cd1995d6dd9c890543ee107"
TAIL_SUM = "a6c6798882e45cd5319ff41b39e5844741a051550bb182980cd71deb5cef65f2"


class Lecture(NamedTuple):
    video: str
    total: int
    regions: tuple[tuple[int, int, str], ...]
    publisher: str
    page: str
    speaker: str
    transcript: str
    checksum: str
    frames: int

    def captions(self, name):
        return DOWNLOADS / (name + (".srt" if self.transcript.endswith(".srt") else ".vtt"))


OCW = "https://ocw.mit.edu/courses/"
LINEAR = OCW + "18-06-linear-algebra-spring-2010/"
SCOPE = OCW + "6-0001-introduction-to-computer-science-and-programming-in-python-fall-2016/"
BAYES = OCW + "6-041sc-probabilistic-systems-analysis-and-applied-probability-fall-2013/"
BINARY = "https://cdn.cs50.net/2017/fall/shorts/binary_search/"
CNN = "https://cdn.cs50.net/ai/2020/spring/lectures/5/"
LECTURES = {
    "linear": Lecture(
        "https://archive.org/download/MIT18.06S05_MP4/01.mp4",
        92409278,
        (
            (0, 48, "0ea6b1d7d74fed1eee600a074be39d2626b46966a6dd5c0c3872f132a60bd7bb"),
            (
                89623425,
                92409278,
                "95554135fcd42ff5b70be7a7d4e4856dee2758d44c776cdac74bbf3d7639aabc",
            ),
            (5113405, 7927429, "7278bb6ad559f259905d1ed82745aada23abcb97d2a4df14cfdf191531bb3f35"),
        ),
        "MIT OpenCourseWare",
        LINEAR + "resources/lecture-1-the-geometry-of-linear-equations/",
        "Gilbert Strang, 18.06 Lecture 1",
        LINEAR + "d292ec07b3ed5124ae1409dc520e61fe_J7DzL2_Na80.vtt",
        "9fa6200af463b9e099735faf930e08ff55d4f9e13e09e107be19fe870d6e3d93",
        2033,
    ),
    "scope": Lecture(
        "https://archive.org/download/MIT6.0001F16/MIT6_0001F16_Lecture_04_300k.mp4",
        97241238,
        (
            (0, 3796235, "3dabeb5f9d9e4e7c8e59013fb84aa2f247c012e683849fafdf987a1f5a563655"),
            (
                52338858,
                58325501,
                "6fb6e05815277ba277b847669c4558df8d8908747f940e62f522b95753eebfc7",
            ),
        ),
        "MIT OpenCourseWare",
        SCOPE + "resources/lecture-4-decomposition-abstraction-and-functions/",
        "Ana Bell, 6.0001 Lecture 4",
        SCOPE + "89d4f8a478a957b49244641cb53d1cf8_MjbuarJ7SE0.vtt",
        "28abb23043ebb5aaf7a69d0aeff05d24a7604a91cdb60dbf30ccbc679300e85d",
        4411,
    ),
    "bayes": Lecture(
        "https://archive.org/download/MIT6.041F10/MIT6_041F11_lec02_300k.mp4",
        118074745,
        (
            (0, 2782030, "eab5c87b47eb46b8a83de5e31ba0b2193ce2d0ce6e22dcdfd14b64e8711b2151"),
            (
                42793088,
                47107309,
                "c8ec19a7922bdf50c78964adef35efcba8fb26a1a15796e389b1f1ba46c3bf46",
            ),
        ),
        "MIT OpenCourseWare",
        BAYES + "resources/lecture-2-video/",
        "John Tsitsiklis, 6.041SC Lecture 2",
        BAYES + "TluTv5V0RmE_captions.webvtt",
        "866801c0e16b470b7e013f64e3a24a382c366b40d62f799d330d76e521af3f10",
        4196,
    ),
    "binary": Lecture(
        BINARY + "binary_search-1080p.mp4",
        728928632,
        (
            (0, 399295, "36f0d440c07ae3a52ab98e65c656836915f9a14a92aa31f193c8855925eed4da"),
            (
                231473756,
                416261851,
                "98e04a08bca58bc5f5c22815752a0d84b5891b9eee6bddbc32aa56851be5ecf5",
            ),
        ),
        "Harvard University",
        "https://cs50.harvard.edu/x/shorts/binary_search/",
        "Doug Lloyd, CS50 Binary Search",
        BINARY + "lang/en/binary_search.srt",
        "21e36f12e32fe6bd847a99877d8172b07df7fddbebc6b5c8a484d8a7bb97f611",
        3141,
    ),
    "convolution": Lecture(
        CNN + "lecture5-720p.mp4",
        1621932820,
        (
            (0, 4195715, "ee801fefa16747dbeb26b001dc71b1911d6e9cae713731f801832bae06d90421"),
            (
                935187589,
                968450817,
                "fa93c33561197ca9e780029178808f7d3791baf942923a0e2a24370667a4f2c1",
            ),
        ),
        "Harvard University",
        "https://cs50.harvard.edu/ai/weeks/5/",
        "Brian Yu, CS50 AI Neural Networks",
        CNN + "lang/en/lecture5.srt",
        "ebfe80b415ba72290cb945dbb98f0e75feba2d05ef272b74875dc34093d9a9eb",
        3441,
    ),
}


def segment(offset, hi, part, lecture=None):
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
            *([] if lecture else ["-H", f"If-Match: {ETAG}"]),
            "-r",
            f"{start}-{last}",
            "-w",
            "%{http_code}:%header{content-range}",
            "-o",
            "-",
            lecture.video if lecture else VIDEO,
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE)
        suffix = f"206:bytes {start}-{last}/{lecture.total if lecture else TOTAL}".encode()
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


def fetch_block(block):
    off, hi = block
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


def _media_hash(start, end, path=None):
    checksum = hashlib.sha256()
    with (path or RAW).open("rb") as raw:
        raw.seek(start)
        while raw.tell() < end:
            data = raw.read(min(4 * M, end - raw.tell()))
            if not data:
                return None
            checksum.update(data)
    return checksum.hexdigest()


def _download_lecture(name, lecture):
    path = DOWNLOADS / f"{name}-raw.mp4"
    for a, b, checksum in lecture.regions:
        if path.is_file() and _media_hash(a, b, path) == checksum:
            continue
        with tempfile.TemporaryDirectory(dir=DOWNLOADS) as directory:
            part = Path(directory) / "bytes"
            segment(a, b, part, lecture)
            if sha(part) != checksum:
                raise RuntimeError("课程视频区间校验失败。")
            with path.open("r+b" if path.exists() else "w+b") as out:
                out.truncate(lecture.total)
                out.seek(a)
                out.write(part.read_bytes())
    captions = lecture.captions(name)
    if not captions.exists() or sha(captions) != lecture.checksum:
        with atomic(captions) as tmp:
            subprocess.run(
                [
                    "curl",
                    "-q",
                    "-fsSL",
                    "--retry",
                    "3",
                    "--proto",
                    "=https",
                    "--max-filesize",
                    "1000000",
                    "--max-time",
                    "90",
                    lecture.transcript,
                    "-o",
                    str(tmp),
                ],
                check=True,
            )
            if sha(tmp) != lecture.checksum:
                raise RuntimeError("课程官方字幕校验失败。")


def _packet_clip(name, lecture, start, duration, destination):
    """Select exactly the verified packet span, starting at a video keyframe.

    Do not decode the sparse holes or let the full lecture's other video,
    text and cover tracks influence the seek origin.
    """
    import av

    path = DOWNLOADS / f"{name}-raw.mp4"
    if (
        not path.is_file()
        or path.stat().st_size != lecture.total
        or any(_media_hash(a, b, path) != checksum for a, b, checksum in lecture.regions)
    ):
        raise RuntimeError(f"课程素材缺失或损坏，请使用 --download --only {name}。")
    lo, hi, _ = lecture.regions[-1]
    with (
        av.open(str(path), options={"analyzeduration": "0", "probesize": "32"}) as src,
        av.open(str(destination), "w") as out,
    ):
        video, audio = src.streams.video[0], src.streams.audio[0]
        streams = {s.index: out.add_stream_from_template(s) for s in (video, audio)}
        src.seek(round(start / video.time_base), stream=video, backward=True)
        seen = set()
        for packet in src.demux([video, audio]):
            if packet.pts is None or packet.pts * packet.time_base > start + duration + 1:
                break
            index = packet.stream.index
            if (
                packet.pos is None
                or not lo <= packet.pos < packet.pos + packet.size <= hi
                or index not in seen
                and index == video.index
                and not packet.is_keyframe
            ):
                raise RuntimeError("课程视频包不在已验证的关键帧区间。")
            seen.add(index)
            packet.stream = streams[index]
            out.mux(packet)
        if seen != streams.keys():
            raise RuntimeError("缺少 课程音视频轨。")
    return start - float(probe(destination)["format"]["start_time"])


def download(only=None):
    DOWNLOADS.mkdir(exist_ok=True, parents=True)
    if only in LECTURES:
        return _download_lecture(only, LECTURES[only])
    start, end, expected_media = SPEECH.get(only, (4 * M, END, None))
    head = (
        ("cs50-box.bin", 0, 48, BOX_SUM)
        if expected_media
        else ("cs50-header.mp4", 0, 4 * M, HEAD_SUM)
    )
    for name, lo, hi, expected in (
        head,
        ("cs50-tail.bin", TAIL, TOTAL, TAIL_SUM),
    ):
        part = DOWNLOADS / name
        segment(lo, hi, part)
        if sha(part) != expected:
            raise RuntimeError("源站视频已变更，不能沿用这些字节范围。")
    if not RAW.is_file():
        for marker in DOWNLOADS.glob("cs50-*.ok"):
            if marker.stem.removeprefix("cs50-").isdigit():
                marker.unlink()
    with RAW.open("r+b" if RAW.is_file() else "wb") as out:
        out.write((DOWNLOADS / head[0]).read_bytes())
        out.seek(TAIL)
        out.write((DOWNLOADS / "cs50-tail.bin").read_bytes())
    if not expected_media or _media_hash(start, end) != expected_media:
        offsets = range(start, end, 16 * M)
        blocks = [(off, min(off + 16 * M, end)) for off in reversed(offsets)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(fetch_block, blocks))
        if expected_media and _media_hash(start, end) != expected_media:
            for off in offsets:
                (DOWNLOADS / f"cs50-{off}.ok").unlink(missing_ok=True)
            raise RuntimeError("课程媒体区间校验失败，重新执行可修复该区间。")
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
        if (only and name != only) or (not only and name not in ("one-minute", "ten-minutes")):
            continue
        dest = output / (name + ".mp4")
        if dest.exists():
            print("已有输入，保留", dest, "请用 --output 指定新目录以重新裁切。")
            continue
        if name in SPEECH:
            lo, hi, checksum = SPEECH[name]
            if not RAW.is_file() or _media_hash(lo, hi) != checksum:
                raise RuntimeError(f"视频区间尚未下载或已损坏。请使用 --download --only {name}。")
        with ExitStack() as stack:
            tmp = stack.enter_context(atomic(dest))
            source, seek, credit, title = RAW, start, CREDIT, "CS50P"
            lecture = LECTURES.get(name)
            if lecture:
                directory = stack.enter_context(tempfile.TemporaryDirectory(dir=dest.parent))
                source = Path(directory) / "clip.mp4"
                seek = _packet_clip(name, lecture, start, duration, source)
                title = lecture.speaker
                credit = (
                    f"{title}, {lecture.publisher}. Excerpt {start:.3f}-{start + duration:.3f} s, "
                    "re-encoded for noncommercial evaluation. CC BY-NC-SA 4.0 "
                    "https://creativecommons.org/licenses/by-nc-sa/4.0/ " + lecture.page
                )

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
                        17 if lecture else 20,
                    ]
                )
                ff(
                    *(["-hwaccel", "cuda"] if gpu else []),
                    "-ss",
                    f"{seek:.6f}",
                    "-i",
                    source,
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
                    "setpts=PTS-STARTPTS" if lecture else "fps=24,setpts=PTS-STARTPTS",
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
                    "copyright=" + credit,
                    "-metadata",
                    f"title={title} excerpt, {start:.3f}s",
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
            frames = lecture.frames if lecture else 24 * duration
            if (
                int(video["nb_frames"]) != frames
                or abs(float(video["duration"]) - duration) > (0.034 if lecture else 0.001)
                or abs(float(audio["duration"]) - duration) > 0.001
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
        download(args.only)
    clips(args.only, args.output, args.encoder)
