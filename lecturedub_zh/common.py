"""Small, dependency-free IO helpers shared by the controller and workers."""

from __future__ import annotations

from fractions import Fraction
import errno
import hashlib
import json
import os
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
TOOLS = ROOT / ".tools" / "bin"
SR = 48000
MIN_TEMPO = 0.86
# Conservative when many logical CPUs are shared with other WSL/Windows work.
THREADS = min(6, max(1, len(os.sched_getaffinity(0)) // 2))
AUDIO_THREADS = min(THREADS, 4)


class DubError(Exception):
    """Actionable failure, suitable for display by the CLI."""

    def __init__(self, message, *, kind="input"):
        super().__init__(message)
        self.kind = kind


class CommandError(DubError):
    """An external program exited unsuccessfully, as distinct from a failed media check."""


def failure_kind(exc):
    """Only a diagnosed device failure may trigger a CPU retry."""
    if isinstance(exc, DubError) and exc.kind != "input":
        return exc.kind
    if exc.__cause__ is not None:
        cause = failure_kind(exc.__cause__)
        if cause not in ("internal", "input"):
            return cause
    text = str(exc).casefold()
    if isinstance(exc, OSError):
        if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
            return "disk_full"
        if exc.errno == errno.ENOMEM:
            return "memory"
        if isinstance(exc, PermissionError):
            return "permission"
    if "no space left on device" in text or "disk quota exceeded" in text:
        return "disk_full"
    if isinstance(exc, CommandError):
        return "media"
    if isinstance(exc, MemoryError):
        return "memory"
    if isinstance(exc, (RuntimeError, OSError, DubError)) and any(
        name in text for name in ("cuda", "cublas", "cudnn", "cufft", "hipblas")
    ):
        if any(
            token in text
            for token in ("out of memory", "alloc_failed", "failed to allocate", "显存不足")
        ):
            return "gpu_memory"
        if not isinstance(exc, DubError):
            return "device"
    if isinstance(exc, OSError):
        return "io"
    if isinstance(exc, ImportError):
        return "dependency"
    return exc.kind if isinstance(exc, DubError) else "internal"


def digest(*items) -> str:
    raw = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path: Path, default=None):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(default, dict) and not isinstance(data, dict):
            return default
        return data
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return default


@contextmanager
def atomic(path: Path):
    """Leave the old version intact on failure, even for large media."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".ld-", suffix=path.suffix, dir=path.parent)
    os.close(fd)
    part = Path(name)
    try:
        yield part
        if not part.stat().st_size:
            raise DubError(f"生成的文件为空 {path}")
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def write_text(path: Path, data: str):
    with atomic(path) as tmp:
        tmp.write_text(data, encoding="utf-8")


def write(path: Path, obj):
    write_text(path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def file_identity(path):
    """Cheap mid-run guard. A fresh invocation still hashes the complete input."""
    s = path.stat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def record(path: Path) -> dict:
    return {"bytes": path.stat().st_size, "sha256": sha(path)}


def valid(path: Path, info, *, full=True) -> bool:
    if not isinstance(info, dict) or type(info.get("bytes")) is not int or info["bytes"] <= 0:
        return False
    try:
        return (
            not path.is_symlink()
            and path.is_file()
            and path.stat().st_size == info["bytes"]
            and (not full or sha(path) == info.get("sha256"))
        )
    except FileNotFoundError:
        return False


def command(args, data=None, *, cwd=None) -> bytes:
    argv = [str(arg) for arg in args]
    proc = subprocess.run(
        argv,
        cwd=cwd,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        stdin=None if data is not None else subprocess.DEVNULL,
    )
    if proc.returncode:
        msg = proc.stderr.decode("utf-8", errors="replace")[-2000:]
        raise CommandError(f"{Path(argv[0]).name} 退出码 {proc.returncode}\n{msg}")
    return proc.stdout


def _ffmpeg_args(args):
    return [
        TOOLS / "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-xerror",
        "-filter_threads",
        AUDIO_THREADS,
        "-filter_complex_threads",
        AUDIO_THREADS,
        "-threads",
        AUDIO_THREADS,
        "-y",
        *args,
    ]


def ff(*args, data=None, cwd=None) -> bytes:
    return command(_ffmpeg_args(args), data, cwd=cwd)


@contextmanager
def ff_stream(*args, cwd=None):
    """Stream a raw FFmpeg output without buffering the whole track or blocking on stderr."""
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            [str(arg) for arg in _ffmpeg_args(args)],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=errors,
        ) as proc,
    ):
        try:
            yield proc.stdout
            # Read through EOF so -xerror still checks data beyond the last requested cue.
            while proc.stdout.read(1 << 20):
                pass
            if proc.wait():
                errors.seek(max(0, errors.tell() - 2000))
                detail = errors.read().decode("utf-8", "replace")
                raise CommandError(f"ffmpeg 退出码 {proc.returncode}\n{detail}")
        finally:
            if proc.poll() is None:
                proc.kill()


def probe(path: Path) -> dict:
    return json.loads(
        command(
            [
                TOOLS / "ffprobe",
                "-v",
                "error",
                "-threads",
                AUDIO_THREADS,
                "-protocol_whitelist",
                "file,pipe",
                "-show_format",
                "-show_streams",
                "-of",
                "json",
                path,
            ]
        )
    )


def _video_clock(path, track, container, start):
    """Measure presentation duration and recover a missing initial decode clock."""
    if track.get("duration"):
        return float(track["duration"]), None

    def packets(interval):
        raw = command(
            [
                TOOLS / "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-select_streams",
                track["index"],
                "-read_intervals",
                interval,
                "-show_entries",
                "packet=pts_time,dts_time,duration_time",
                "-of",
                "json",
                path,
            ]
        )
        return json.loads(raw).get("packets", [])

    # Matroska can report an absolute container end even when the video starts
    # later or is shorter. Read the tail packets without decoding pictures.
    hint = float(container.get("duration") or 0)
    tail = packets(f"{max(0, hint - 8):.6f}%")
    if not tail and hint > 8:
        tail = packets("%")
    if not tail or not any("pts_time" in p for p in tail):
        raise DubError("无法确定视频轨道的首尾时间，请重新封装后重试。", kind="media")
    last = max(tail, key=lambda p: float(p.get("pts_time", "-inf")))
    span = float(last.get("duration_time", 0))
    if not span:
        rate = track.get("avg_frame_rate", "0/0")
        if rate not in {"0/0", "N/A", "0/1"}:
            span = 1 / float(Fraction(rate))
    end = float(last["pts_time"]) + span
    lead = None
    delay = track.get("has_b_frames", 0)
    if delay and tail[-1].get("dts_time") and "matroska" in container.get("format_name", ""):
        # MP4 derives duration from the decode clock. With VFR, filling unknown
        # DTS from nominal FPS can lose the final frames. Only fill the absent
        # prefix when both its first known DTS and the decode tail are known.
        head = packets(f"%+#{delay + 1}")
        if (
            len(head) == delay + 1
            and all("dts_time" not in p for p in head[:delay])
            and abs(float(head[delay].get("dts_time", "inf")) - start) < 0.001
        ):
            decode_end = float(tail[-1]["dts_time"]) + float(tail[-1].get("duration_time", span))
            missing = end - decode_end
            if 0 < missing and missing < end - start:
                lead = (delay, round(missing / delay, 9))
    return end - start, lead


def video_input(source, media):
    # FFmpeg already subtracts format.start_time unless -copyts is set.
    # Move only the remaining gap, also for stream-copy and embedded captions.
    shift = media.get("video_shift_us", 0)
    return [
        "-protocol_whitelist",
        "file,pipe",
        *(["-itsoffset", f"{shift / 1e6:.6f}"] if shift else []),
        "-i",
        source,
    ]


def source_info(path: Path) -> dict:
    meta = probe(path)
    vid = next(
        (
            s
            for s in meta["streams"]
            if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    aud = next((s for s in meta["streams"] if s["codec_type"] == "audio"), None)
    if not vid or not aud:
        raise DubError("输入必须有视频和音频流。")
    try:
        origin = float(meta["format"].get("start_time") or 0)
        v0 = float(vid.get("start_time", origin))
        a0 = float(aud.get("start_time", origin))
        length, decode_lead = _video_clock(path, vid, meta["format"], v0)
    except (KeyError, ValueError, TypeError, ZeroDivisionError, OverflowError) as exc:
        raise DubError("视频时间戳无效，请重新封装后重试。", kind="media") from exc
    if not 0.001 <= length < float("inf") or not all(
        abs(t) < float("inf") for t in (origin, v0, a0)
    ):
        raise DubError("未能读取视频时长。请用 FFmpeg 重新封装后重试。", kind="media")
    tags = meta["format"].get("tags", {})
    if not vid.get("width") or not vid.get("height"):
        raise DubError("视频宽高无效。")
    aspect = vid["width"] / vid["height"]
    sar = vid.get("sample_aspect_ratio")
    if sar and sar not in {"0:1", "N/A"}:
        aspect *= float(Fraction(sar.replace(":", "/")))
    rotated = any(int(d.get("rotation", 0)) % 180 for d in vid.get("side_data_list", []))
    if rotated:
        aspect = 1 / aspect
    audio_ms = round(float(aud.get("duration") or 0) * 1000)
    copy_audio = (
        aud.get("codec_name") == "aac"
        and abs(a0 - v0) < 0.001
        and abs(audio_ms - length * 1000) <= 120
    )
    english_streams = [
        track["index"]
        for track in meta["streams"]
        if track["codec_type"] == "subtitle"
        and track.get("codec_name") in {"subrip", "webvtt", "mov_text", "ass", "ssa", "text"}
        and str(track.get("tags", {}).get("language", "")).lower()
        in {"en", "eng", "en-us", "en-gb"}
        and not track.get("disposition", {}).get("forced")
    ]
    return dict(
        english_stream=english_streams[0] if len(english_streams) == 1 else None,
        duration=round(length * 1000),
        video=vid["index"],
        audio=aud["index"],
        copyright=tags.get("copyright", tags.get("COPYRIGHT", ""))[:1400],
        codec=vid["codec_name"],
        offset=round((a0 - v0) * 1000),
        video_shift_us=round((origin - v0) * 1e6),
        decode_lead=decode_lead,
        aspect=aspect,
        display_height=vid["width"] if rotated else vid["height"],
        frames=int(vid.get("nb_frames", 0)),
        copy_audio=copy_audio,
        width=vid["width"],
        height=vid["height"],
    )


def samples(audio, start, end):
    """Read a half-open frame interval from an array or an open SoundFile."""
    if not hasattr(audio, "seek"):
        return audio[start:end]
    audio.seek(start)
    return audio.read(end - start, dtype="float32")


def progress(label, i, total, detail=""):
    if total < 26 or i <= 1 or i % 5 == 0 or i == total:
        print(f"  {label} {i}/{total} {detail}", flush=True)


class Job:
    def __init__(self, config: dict):
        self.cfg = config
        self.source = Path(config["input"])
        self.path = Path(config["output"])
        self.run = Path(config["run"])
        self.cache = self.path / ".cache"
        if self.cache.is_symlink():
            raise DubError("任务缓存目录不能是符号链接。", kind="conflict")
        self.cache.mkdir(exist_ok=True)
        self.info = config["media"]
        self.duration = self.info["duration"]
        self.en = self.path / "en.srt"
        self.zh = self.path / "zh.srt"
        self.voice = self.cache / "voice.wav"
        self.music = self.cache / "background.flac"
        self.reference = self.cache / "reference.wav"
        self.asr_wav = self.cache / "speech16.wav"
        self.mp4 = self.path / "dubbed.mp4"

    def ensure_current(self, *, publish=False):
        """Check known stage inputs. Same-tick writes can evade stat comparisons."""
        expected = self.cfg.get("source_stat")
        if expected and (
            not self.source.is_file()
            or file_identity(self.source) != expected
            or publish
            and sha(self.source) != self.cfg["sha256"]
        ):
            raise DubError("运行期间片源发生变化，已停止。请检查原片并重新运行。", kind="conflict")
        for path, stage, field in (
            (self.en, "asr", "english_sha256"),
            (self.zh, "translate", "chinese_sha256"),
        ):
            checksum = read(self.run / (stage + ".json"), {}).get(field)
            if checksum and (not path.is_file() or sha(path) != checksum):
                raise DubError(
                    f"运行期间 {path.name} 已修改，保留现有稿件，请重新运行。", kind="conflict"
                )

    def cache_dir(self, name):
        path = self.cache / name
        if path.is_symlink() or not path.resolve().is_relative_to(self.cache.resolve()):
            raise DubError(f"缓存子目录越界 {path}", kind="conflict")
        path.mkdir(exist_ok=True, parents=True)
        return path

    def save_user_file(self, path: Path, data: str):
        if path.exists():
            if path.read_bytes() == data.encode("utf-8"):
                return
            backup = self.run / ("previous-" + path.name)
            if not backup.exists():
                backup.write_bytes(path.read_bytes())
        write_text(path, data)


def cuda_stats():
    import torch

    torch.cuda.synchronize()
    return {
        "torch_allocated_mib": round(torch.cuda.max_memory_allocated() / 2**20, 1),
        "torch_reserved_mib": round(torch.cuda.max_memory_reserved() / 2**20, 1),
    }
