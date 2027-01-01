"""Small, dependency-free IO helpers shared by the controller and workers."""

from __future__ import annotations

from fractions import Fraction
import errno
import hashlib
import io
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import __version__

CODE = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("LECTUREDUB_ZH_HOME", CODE)).resolve()
MODELS = ROOT / "models"
TOOLS = ROOT / ".tools" / "bin"
SR = 48000
MIN_TEMPO = 0.86


def _cpu_threads(cpus, root=Path("/sys/fs/cgroup"), membership=Path("/proc/self/cgroup")):
    """Use an explicit cgroup v2 budget, otherwise share the machine with desktop work."""
    default = min(6, max(1, cpus // 2))
    if sys.platform != "linux":
        return default
    # A container often sees its own group as /. A process in a systemd
    # slice can also inherit stricter limits from any visible ancestor.
    try:
        groups = membership.read_text().splitlines()
    except (OSError, UnicodeError):
        return default
    path = next((line[4:] for line in groups if line.startswith("0::/")), None)
    if path is None or ".." in path.split("/"):
        return default
    limits = []
    for part in ("", *filter(None, path.split("/"))):
        root = root / part
        try:
            amount, period = map(int, (root / "cpu.max").read_text().split())
        except (OSError, ValueError):  # Includes the unlimited "max <period>".
            continue
        if amount > 0 and period > 0:
            limits.append(max(1, amount // period))
    return min(6, cpus, *limits) if limits else default


CPUS = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
THREADS = _cpu_threads(CPUS)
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
        if (
            exc.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", -1)}
            or getattr(exc, "winerror", None) == 112
        ):
            return "disk_full"
        if exc.errno == errno.ENOMEM or getattr(exc, "winerror", None) == 1455:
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


def flush_file(stream):
    stream.flush()
    os.fsync(stream.fileno())


def sync_file(path):
    with path.open("r+b") as stream:
        flush_file(stream)


def sync_directory(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def atomic(path: Path, *, durable=False):
    """Leave the old version intact on failure, even for large media."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".ld-", suffix=path.suffix, dir=path.parent)
    os.close(fd)
    part = Path(name)
    try:
        yield part
        if not part.stat().st_size:
            raise DubError(f"生成的文件为空 {path}")
        if durable:
            sync_file(part)
        os.replace(part, path)
        if durable:
            sync_directory(path.parent)
    finally:
        part.unlink(missing_ok=True)


def write_text(path: Path, data: str, *, durable=False):
    with atomic(path, durable=durable) as tmp:
        tmp.write_text(data, encoding="utf-8", newline="\n")


def write(path: Path, obj, *, durable=False):
    write_text(
        path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", durable=durable
    )


def move_new(source, target):
    """Transfer ownership without replacing an entry created after preflight."""
    import ctypes

    try:
        if os.name == "nt":
            # Same volume, MOVEFILE_WRITE_THROUGH, without REPLACE_EXISTING.
            move = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
            if not move(str(source), str(target), 8):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            # Linux rename() alone can overwrite an existing empty directory.
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1):  # RENAME_NOREPLACE
                code = ctypes.get_errno()
                if code not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
                    raise OSError(code, os.strerror(code), str(target))
                if not source.is_file():
                    raise DubError(
                        "该文件系统不支持无覆盖的目录发布，请改用 Linux 本地目录或 Windows 工作站。",
                        kind="io",
                    )
                # DrvFS can reject RENAME_NOREPLACE but support NTFS hard links.
                # The journal recognizes a crash with both names still present.
                os.link(source, target, follow_symlinks=False)
                sync_directory(target.parent)
                if not source.samefile(target):
                    raise DubError(f"切换期间文件发生变化。{target}", kind="conflict")
                source.unlink()
    except FileExistsError as exc:
        raise DubError(f"目标已被占用，未覆盖。{target}", kind="conflict") from exc


def write_backup(path: Path, data: bytes):
    """Publish a complete, non-replacing manuscript copy before retiring its source."""
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".copy-", suffix=".tmp", delete_on_close=False
    ) as stream:
        stream.write(data)
        flush_file(stream)
        stream.close()
        pending = Path(stream.name)
        if pending.read_bytes() != data:
            raise DubError("备份写入不完整，未替换原稿。", kind="conflict")
        move_new(pending, path)
    sync_directory(path.parent)


def rollback_moves(target, staged, backup, expected, original, fingerprint):
    """Plan a two-rename switch or its inverse, without changing any file.

    A crash can leave the old target in place, in the backup slot, or already
    restored. A partial link transfer must also identify the same underlying file.
    """
    old = fingerprint(backup)
    new = fingerprint(staged)
    live = fingerprint(target)
    if old is not None and (original is None or old != original):
        raise DubError(f"备份内容不符，已保留现场。{backup}", kind="cache")
    if new is not None and new != expected:
        raise DubError(f"暂存内容不符，已保留现场。{staged}", kind="cache")
    if old is None and original is not None:
        if live == original and new == expected:
            return []
        raise DubError(f"缺少有效的原件或备份，已保留现场。{backup}", kind="cache")
    if old is not None and live == old and new == expected and backup.samefile(target):
        return [(backup, target)]
    moves = []
    if live == expected and (new is None or target.samefile(staged)):
        moves.append((target, staged))
    elif new is None or live is not None:
        raise DubError(f"恢复目标已变化，已保留现有文件与备份。{target}", kind="conflict")
    if old is not None:
        moves.append((backup, target))
    return moves


def reading_fingerprint(folder):
    path = folder / "spoken.json"
    if path.is_symlink() or path.exists() and not path.is_file():
        raise DubError("指定读稿必须是本地普通文件。", kind="conflict")
    return sha(path) if path.is_file() else None


def hold_reader(stack: ExitStack, path: Path):
    """Keep a local Windows file open for reading, denying writes and replacement."""
    import _winapi

    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 1, 0, _winapi.OPEN_EXISTING, 0, 0)
    stack.callback(_winapi.CloseHandle, handle)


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


def checked_audio(path, expected):
    """A cache producer's receipt must still describe the audio when it is consumed."""
    if not valid(path, expected):
        raise DubError(f"录音 {path.name} 缺失或与生成记录不符，请重新运行。", kind="cache")
    return path


# Capture is for metadata, one preview or one utterance. Longer media use ff_stream.
CAPTURE_LIMIT = 32 << 20
MEDIA_IDLE = 10 * 60

# Only the dedicated worker sets this path. It already owns the private run
# directory. Its timestamp is a liveness hint, never an artifact identity.
worker_run: Path | None = None
_last_activity = 0.0


def activity():
    global _last_activity
    now = time.monotonic()
    if worker_run is not None and now - _last_activity >= 10:
        os.utime(worker_run)
        _last_activity = now


def command(args, data=None, *, cwd=None, timeout=MEDIA_IDLE) -> bytes:
    output = io.BytesIO()
    with _stream(args, data=data, cwd=cwd, timeout=timeout) as stream:
        while block := stream.read(65536):
            if output.tell() + len(block) > CAPTURE_LIMIT:
                raise CommandError(f"{Path(args[0]).name} 输出超过 32 MiB。", kind="process")
            output.write(block)
    return output.getvalue()


def _ffmpeg_args(args):
    return [
        TOOLS / "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-xerror",
        "-nostats",
        "-stats_period",
        "10",
        "-progress",
        "pipe:2",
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


def ff_stream(*args, cwd=None):
    return _stream(_ffmpeg_args(args), cwd=cwd)


class _Output(io.RawIOBase):
    """Observe pipe reads even when a buffered consumer still needs more bytes."""

    def __init__(self, pipe):
        self.pipe = pipe
        self.active = time.monotonic()

    def readable(self):
        return True

    def readinto(self, buffer):
        n = self.pipe.readinto1(buffer)
        if n:
            self.active = time.monotonic()
            activity()
        return n


@contextmanager
def owned_process(args, *, interrupt_grace=0, **options):
    """Wait without releasing the leader's identity until its children are stopped."""
    with ExitStack() as stack:
        if os.name == "nt":
            import _winapi
            import ctypes as ct

            kernel = ct.WinDLL("kernel32", use_last_error=True)
            kernel.CreateJobObjectW.restype = ct.c_void_p
            handle = kernel.CreateJobObjectW(None, None)
            if not handle:
                raise ct.WinError(ct.get_last_error())
            stack.callback(_winapi.CloseHandle, handle)
            group = ct.c_void_p(handle)

            # A killed worker never reaches stop_tree. Ask the kernel to close
            # its nested job even while the enclosing desktop job is still live.
            class Limits(ct.Structure):
                _fields_ = [
                    ("times", ct.c_int64 * 2),
                    ("flags", ct.c_uint32),
                    ("working_sets", ct.c_size_t * 2),
                    ("active", ct.c_uint32),
                    ("affinity", ct.c_size_t),
                    ("priority", ct.c_uint32 * 2),
                    ("io", ct.c_uint64 * 6),
                    ("memory", ct.c_size_t * 4),
                ]

            limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel.SetInformationJobObject(group, 9, ct.byref(limits), ct.sizeof(limits)):
                raise ct.WinError(ct.get_last_error())
        elif worker_run is not None and threading.current_thread() is threading.main_thread():
            # A disappearing controller sends SIGTERM to its worker. Unwind
            # the media scope before releasing the inherited project locks.
            previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
            stack.callback(signal.signal, signal.SIGTERM, previous)
        proc = stack.enter_context(
            subprocess.Popen(args, start_new_session=os.name != "nt", **options)
        )
        if os.name == "nt":
            # Borrow the handle returned by CreateProcess, never reopen a recycled PID.
            if not kernel.AssignProcessToJobObject(group, ct.c_void_p(int(proc._handle))):
                error = ct.get_last_error()
                proc.kill()
                raise ct.WinError(error)

            def stop_tree():
                if not kernel.TerminateJobObject(group, 1):
                    proc.kill()

            def exited(ms=None):
                limit = _winapi.INFINITE if ms is None else ms
                return _winapi.WaitForSingleObject(proc._handle, limit) == _winapi.WAIT_OBJECT_0
        else:
            import select

            def stop_tree():
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

            # poll()/wait() on Popen would reap the PID, allowing group-ID reuse.
            # A pidfd is readable at exit without reaping, including abnormal exit.
            try:
                fd = os.pidfd_open(proc.pid)
                stack.callback(os.close, fd)
                poller = select.poll()
                poller.register(fd, select.POLLIN)
            except BaseException:
                stop_tree()
                raise

            def exited(ms=None):
                return bool(poller.poll(ms))

        try:
            yield proc, exited, stop_tree
        finally:
            try:
                if os.name != "nt" and interrupt_grace and not exited(0):
                    os.killpg(proc.pid, signal.SIGINT)
                    exited(round(1000 * interrupt_grace))
            except ProcessLookupError:
                pass
            finally:
                # A launcher may exit cleanly before its descendants close files and pipes.
                stop_tree()
                proc.wait()


@contextmanager
def _stream(args, *, data=None, cwd=None, timeout=MEDIA_IDLE):
    """Own a media process, drain both pipes, and expire only an idle producer."""
    name = Path(args[0]).name
    # A decoder in its own session survives SIGKILL of its worker unless
    # the kernel observes the owner as well. Avoid preexec_fn in threaded Python.
    launcher = [] if os.name == "nt" else ["/usr/bin/setpriv", "--pdeathsig", "KILL", "--"]
    with owned_process(
        launcher + [str(arg) for arg in args],
        cwd=cwd,
        stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as (proc, exited, stop_tree):
        output = _Output(proc.stdout)
        errors = bytearray()
        stop = threading.Event()
        expired = False

        def diagnostics():
            last = -1
            while line := proc.stderr.readline(8192):
                if line.startswith(b"out_time_us="):
                    try:
                        position = int(line.partition(b"=")[2])
                    except ValueError:
                        continue
                    if position > last:
                        last = position
                        output.active = time.monotonic()
                        try:
                            activity()
                        except OSError:
                            # Continue draining. The owner checks the run directory
                            # independently and must see any process exit.
                            pass
                    continue
                errors.extend(line)
                del errors[:-8192]

        def watch():
            nonlocal expired
            while not stop.is_set():
                remaining = output.active + timeout - time.monotonic()
                if remaining <= 0:
                    expired = True
                    stop_tree()
                    return
                stop.wait(remaining)

        def send():
            try:
                with proc.stdin:
                    proc.stdin.write(data)
            except BrokenPipeError:
                pass  # FFmpeg may finish early. Its exit status and stderr are authoritative.

        tasks = [watch, diagnostics]
        if data is not None:
            tasks.append(send)
        threads = []
        try:
            for task in tasks:
                thread = threading.Thread(target=task, daemon=True)
                thread.start()
                threads.append(thread)
            with io.BufferedReader(output, 65536) as stream:
                yield stream
                # Force late decode errors to surface even after the final requested cue.
                while stream.read(1 << 20):
                    pass
            # Keep the idle deadline armed for stderr and stdin too. Do not
            # reap the group leader while an inherited pipe is outstanding.
            for thread in threads[1:]:
                thread.join()
            exited()
        except BaseException:
            stop_tree()
            raise
        finally:
            stop.set()
            for thread in threads:
                thread.join()
    if expired:
        raise CommandError(f"{name} 连续 {timeout:g} 秒无有效进度，已停止。", kind="timeout")
    if proc.returncode:
        detail = errors.decode("utf-8", "replace")[-2000:]
        raise CommandError(f"{name} 退出码 {proc.returncode}\n{detail}")


# Keep the copy decision consistent with the final track check. A longer
# discrepancy requires the same explicit padding/trim as any offset source.
AUDIO_TOLERANCE_MS = 70


def probe_json(data):
    try:
        meta = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise DubError("无法读取媒体探测结果。", kind="media") from exc
    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("format", {}), dict)
        or not isinstance(meta.get("streams"), list)
        or any(not isinstance(s, dict) for s in meta["streams"])
    ):
        raise DubError("媒体探测结果缺少有效的轨道信息。", kind="media")
    return meta


def media_number(value, field, *, default=None):
    """An absent probe hint is recoverable. A malformed number is not."""
    if value in (None, "", "N/A", b"N/A"):
        return default
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
        if not math.isfinite(number) or abs(number) > 2**53:
            raise ValueError
        return number
    except (TypeError, ValueError, OverflowError) as exc:
        raise DubError(f"媒体字段 {field} 的数值无效。", kind="media") from exc


def media_count(track, field, *, default=None):
    number = media_number(track.get(field), field, default=default)
    if number is None or number < 0 or int(number) != number:
        raise DubError(f"媒体字段 {field} 必须为非负整数。", kind="media")
    return int(number)


def probe(path: Path) -> dict:
    return probe_json(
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


def video_packets(path, stream="v:0", interval="%"):
    """Iterate visible packet clocks without loading a complete ffprobe report."""
    args = [
        TOOLS / "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-select_streams",
        stream,
        *(["-read_intervals", interval] if interval != "%" else []),
        "-show_packets",
        "-count_packets",
        "-show_entries",
        "packet=pts_time,dts_time,duration_time,flags:stream=index,nb_read_packets",
        "-of",
        "csv=p=1",
        path,
    ]
    # The final stream record certifies the scan length. Count discard packets
    # too, but never treat preroll as a visible frame. MPEG-TS can also emit
    # program summaries and additional per-packet side data.
    total, expected = 0, None
    with _stream(args) as output:
        while line := output.readline(1 << 20):
            if len(line) == 1 << 20:
                raise DubError("视频包记录超出单行上限。", kind="media")
            fields = line.rstrip(b"\r\n").split(b",", 5)
            if fields[0] == b"stream":
                if expected is not None or len(fields) < 3:
                    raise DubError("视频包统计记录不完整或重复。", kind="media")
                expected = media_count({"nb_read_packets": fields[2]}, "nb_read_packets", default=0)
                continue
            if fields[0] != b"packet":
                continue
            if len(fields) < 5 or expected is not None:
                raise DubError("视频包时钟记录不完整或顺序异常。", kind="media")
            total += 1
            if b"D" in fields[4]:
                continue
            pts, dts, duration = fields[1:4]
            yield (
                media_number(pts, "pts_time"),
                media_number(dts, "dts_time"),
                media_number(duration, "duration_time", default=0.0),
            )
    if expected is None or total != expected or (not total and interval == "%"):
        raise DubError(
            f"视频包扫描不完整。轨道 {stream}，读取 {total}，报告 {expected if expected is not None else '缺失'}。",
            kind="media",
        )


def _video_clock(path, track, container, start):
    """Measure presentation duration and recover a missing initial decode clock."""
    length = media_number(track.get("duration"), "video.duration")
    if length is not None:
        return length, None

    # Matroska can report an absolute container end even when the video starts
    # later or is shorter. Read the tail packets without decoding pictures.
    hint = media_number(container.get("duration"), "format.duration", default=0)
    last = decode = None
    for interval in [f"{hint - 8:.6f}%", "%"] if hint > 8 else ["%"]:
        for pts, dts, duration in video_packets(path, track["index"], interval):
            if pts is not None and (last is None or pts > last[0]):
                last = pts, duration
            decode = dts, duration
        if last:
            break
    if not last:
        raise DubError("无法确定视频轨道的首尾时间，请重新封装后重试。", kind="media")
    span = last[1]
    if not span:
        rate = track.get("avg_frame_rate", "0/0")
        if rate not in {None, "", "0/0", "N/A", "0/1"}:
            span = 1 / float(Fraction(rate))
    if span <= 0 or not math.isfinite(span):
        raise DubError("缺少可用的末帧时长或帧率。", kind="media")
    end = last[0] + span
    lead = None
    delay = media_count(track, "has_b_frames", default=0)
    if delay and decode[0] is not None and "matroska" in container.get("format_name", ""):
        # MP4 derives duration from the decode clock. With VFR, filling unknown
        # DTS from nominal FPS can lose the final frames. Only fill the absent
        # prefix when both its first known DTS and the decode tail are known.
        head = list(video_packets(path, track["index"], f"%+#{delay + 1}"))
        if (
            len(head) == delay + 1
            and all(p[1] is None for p in head[:delay])
            and head[delay][1] is not None
            and abs(head[delay][1] - start) < 0.001
        ):
            decode_end = decode[0] + (decode[1] or span)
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


def source_info(path: Path, audio_track: int | None = None) -> dict:
    try:
        return _source_info(path, probe(path), audio_track)
    except (AttributeError, KeyError, ValueError, TypeError, ArithmeticError) as exc:
        raise DubError("媒体轨道、时钟或画幅参数无效，请检查片源。", kind="media") from exc


def _language(track):
    # MP4's mdhd field carries three lower-case letters. Keep unknown languages
    # explicitly undetermined instead of attributing an untagged recording to English.
    value = track.get("tags", {}).get("language")
    code = value.lower().replace("_", "-").partition("-")[0] if isinstance(value, str) else ""
    if len(code) == 3 and code.isascii() and code.isalpha():
        return code
    return {"en": "eng", "zh": "zho"}.get(code, "und")


def _audio_priority(track):
    flags = track.get("disposition", {})
    if not isinstance(flags, dict):
        raise DubError("音轨标志格式无效。", kind="media")

    def flag(name):
        value = flags.get(name, 0)
        if type(value) is not int or value not in (0, 1):
            raise DubError(f"音轨标志 {name} 无效。", kind="media")
        return value

    auxiliary = any(
        flag(k) for k in ("comment", "visual_impaired", "descriptions", "clean_effects", "karaoke")
    )
    return not auxiliary, _language(track) == "eng", flag("default"), flag("original")


def _audio_description(track, priority, recommended):
    # Stream titles are display hints, never the key used to address a stream.
    tags = track.get("tags", {})
    title = tags.get("title") or tags.get("handler_name")
    if not isinstance(title, str) or title == "SoundHandler":
        title = ""
    title = " ".join(title.split())[:80]
    return dict(
        language=_language(track),
        title=title if title.isprintable() else "",
        default=bool(priority[2]),
        auxiliary=not priority[0],
        recommended=recommended,
    )


def _source_info(path, meta, audio_track=None):
    tracks = meta["streams"]
    container = meta.get("format", {})
    vid = next(
        (
            s
            for s in tracks
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    audio_tracks = [s for s in tracks if s.get("codec_type") == "audio"]
    if not vid or not audio_tracks:
        raise DubError("输入必须有视频和音频流。", kind="media")
    if len({media_count(track, "index") for track in tracks}) != len(tracks):
        raise DubError("片源的轨道编号重复，无法可靠选轨。", kind="media")
    # Operators count from 1, LibVLC from 0. FFmpeg uses the global stream index.
    # Resolve once, before deriving timestamps, language and copy eligibility.
    priorities = [_audio_priority(t) for t in audio_tracks]
    automatic = max(range(len(priorities)), key=priorities.__getitem__)
    if audio_track is not None and (
        type(audio_track) is not int or not 1 <= audio_track <= len(audio_tracks)
    ):
        raise DubError(f"请选择第 1 至 {len(audio_tracks)} 条音轨。", kind="media")
    ordinal = automatic if audio_track is None else audio_track - 1
    aud = audio_tracks[ordinal]
    video = media_count(vid, "index")
    audio = media_count(aud, "index")
    if not isinstance(vid.get("codec_name"), str) or not vid["codec_name"].strip():
        raise DubError("视频编码或音视频轨道编号无效。", kind="media")
    origin = media_number(container.get("start_time"), "format.start_time", default=0)
    v0 = media_number(vid.get("start_time"), "video.start_time", default=origin)
    a0 = media_number(aud.get("start_time"), "audio.start_time", default=origin)
    length, decode_lead = _video_clock(path, vid, container, v0)
    if not 0.001 <= length <= (2**31 - 1) / 1000:
        raise DubError("视频时长无效或超出工作站时间范围。", kind="media")
    width, height = media_count(vid, "width"), media_count(vid, "height")
    if not width or not height:
        raise DubError("视频宽高无效。", kind="media")
    aspect = width / height
    sar = vid.get("sample_aspect_ratio")
    if sar and sar not in {"0:1", "N/A"}:
        aspect *= float(Fraction(sar.replace(":", "/")))
    if not 0 < aspect < math.inf:
        raise DubError("视频像素比例无效。", kind="media")
    rotated = any(
        media_number(d.get("rotation"), "rotation", default=0) % 180
        for d in vid.get("side_data_list", [])
    )
    audio_length = media_number(aud.get("duration"), "audio.duration")
    if audio_length is not None and audio_length <= 0:
        raise DubError("输入音轨时长无效。", kind="media")
    copy_audio = (
        aud.get("codec_name") == "aac"
        and abs(a0 - v0) < 0.001
        and audio_length is not None
        and abs(round(audio_length * 1000) - round(length * 1000)) <= AUDIO_TOLERANCE_MS
    )
    english_streams = [
        media_count(track, "index")
        for track in tracks
        if track.get("codec_type") == "subtitle"
        and track.get("codec_name") in {"subrip", "webvtt", "mov_text", "ass", "ssa", "text"}
        and _language(track) == "eng"
        and not track.get("disposition", {}).get("forced")
    ]
    tags = container.get("tags", {})
    return dict(
        english_stream=english_streams[0] if len(english_streams) == 1 else None,
        duration=round(length * 1000),
        video=video,
        audio=audio,
        audio_streams=len(audio_tracks),
        audio_ordinal=ordinal,
        audio_language=_language(aud),
        audio_tracks=[
            _audio_description(t, priorities[i], i == automatic) for i, t in enumerate(audio_tracks)
        ]
        if len(audio_tracks) > 1
        else None,
        copyright=str(tags.get("copyright") or tags.get("COPYRIGHT") or "")[:1400],
        codec=vid["codec_name"],
        offset=round((a0 - v0) * 1000),
        video_shift_us=round((origin - v0) * 1e6),
        decode_lead=decode_lead,
        aspect=1 / aspect if rotated else aspect,
        display_height=width if rotated else height,
        frames=media_count(vid, "nb_frames", default=0),
        copy_audio=copy_audio,
        width=width,
        height=height,
    )


def samples(audio, start, end):
    """Read a half-open frame interval from an array or an open SoundFile."""
    if not hasattr(audio, "seek"):
        return audio[start:end]
    audio.seek(start)
    return audio.read(end - start, dtype="float32")


# Desktop and engine ship as one unit. A partially applied upgrade must
# fail before dispatch, even when a new request resembles the old format.
PROTOCOL = __version__


def notify(event, **data):
    """Keep machine events separate from console output and third-party messages."""
    if os.environ.get("LECTUREDUB_ZH_EVENTS") == "1":
        message = json.dumps(
            dict(protocol=PROTOCOL, event=event, **data), ensure_ascii=False, allow_nan=False
        )
        try:
            sys.__stdout__.buffer.write(message.encode("utf-8") + b"\n")
            sys.__stdout__.buffer.flush()
        except BrokenPipeError:
            raise KeyboardInterrupt from None


def progress(label, i, total, detail=""):
    activity()
    if total < 26 or i <= 1 or i % 5 == 0 or i == total:
        notify("progress", label=label, current=i, total=total, detail=detail)
        print(f"  {label} {i}/{total} {detail}", flush=True)


class Job:
    def __init__(self, config: dict, *, staging=False):
        self.cfg = config
        self.model_checks = {}
        self._originals = dict(config.get("working_files", {}))
        self.handoff = None
        self.source = Path(config["input"])
        self.path = Path(config["output"])
        self.run = Path(config["run"])
        self.cache = self.path / ".cache"
        if self.cache.is_symlink() or self.cache.is_junction():
            raise DubError("任务缓存目录不能是符号链接。", kind="conflict")
        self.cache.mkdir(exist_ok=True)
        self.info = config["media"]
        self.duration = self.info["duration"]
        # Workers share only reusable caches. Edition files live in the run until commit.
        self.work = self.run / "pending" if staging else self.path
        self.en = self.work / "en.srt"
        self.zh = self.work / "zh.srt"
        self.asr = self.work / ".cache/asr.json"
        self.translation = self.work / ".cache/translation.json"
        self.voice = self.cache / "voice.wav"
        self.music = self.cache / "background.flac"
        self.reference = self.cache / "reference.wav"
        self.asr_wav = self.cache / "speech16.wav"
        self.mp4 = self.path / "dubbed.mp4"

    def result(self, name):
        """Large unchanged files are read in place, never copied into a new run."""
        staged = self.work / name
        return staged if staged.is_file() else self.path / name

    def ensure_current(self, *, publish=False):
        """Check known stage inputs. Same-tick writes can evade stat comparisons."""
        if self.work != self.path:
            for name in ("en.srt", "zh.srt"):
                expected = self.cfg["working_files"][name]
                path = self.path / name
                if (sha(path) if path.is_file() else None) != expected:
                    raise DubError(f"运行期间 {name} 已变化，保留当前工作稿。", kind="conflict")
        self.ensure_inputs(publish=publish)
        for path, stage, field in (
            (self.en, "asr", "english_sha256"),
            (self.zh, "translate", "chinese_sha256"),
        ):
            checksum = read(self.run / (stage + ".json"), {}).get(field)
            if checksum and (not path.is_file() or sha(path) != checksum):
                raise DubError(
                    f"运行期间 {path.name} 已修改，保留现有稿件，请重新运行。", kind="conflict"
                )

    def ensure_inputs(self, *, publish=False):
        """Inputs not moved by publication must remain valid right up to the commit."""
        expected = self.cfg.get("source_stat")
        if expected and (
            not self.source.is_file()
            or file_identity(self.source) != expected
            or publish
            and (sha(self.source) != self.cfg["sha256"] or file_identity(self.source) != expected)
        ):
            raise DubError("运行期间片源发生变化，已停止。请检查原片并重新运行。", kind="conflict")
        layout = self.path / "subtitle-layout.json"
        files = self.cfg.get("working_files", {})
        if (
            layout.name in files
            and (sha(layout) if layout.is_file() else None) != files[layout.name]
        ):
            raise DubError("运行期间字幕布局已改变。", kind="conflict")
        if self.cfg.get("spoken_sha256") != reading_fingerprint(self.path):
            raise DubError("运行期间指定读稿发生变化，请核对并重新生成。", kind="conflict")

    def cache_dir(self, name):
        path = self.cache / name
        if (
            path.is_symlink()
            or path.is_junction()
            or not path.resolve().is_relative_to(self.cache.resolve())
        ):
            raise DubError(f"缓存子目录越界 {path}", kind="conflict")
        path.mkdir(exist_ok=True, parents=True)
        return path

    def save_user_file(self, path: Path, data: str):
        if path.exists():
            previous = path.read_bytes()
            if previous == data.encode("utf-8"):
                return
            backup = self.run / ("previous-" + path.name)
            # Regrouping can rewrite the same track several times. Only the
            # first input is the original, not each intermediate rendition.
            current = hashlib.sha256(previous).hexdigest()
            if self._originals.get(path.name) is None:
                self._originals[path.name] = current
            original = self._originals[path.name]
            if not backup.exists() and current == original:
                write_backup(backup, previous)
            elif backup.is_symlink() or not backup.is_file() or sha(backup) != original:
                raise DubError(f"原稿备份已改变，未替换 {path.name}。", kind="conflict")
        write_text(path, data)


def cuda_stats():
    import torch

    torch.cuda.synchronize()
    return {
        "torch_allocated_mib": round(torch.cuda.max_memory_allocated() / 2**20, 1),
        "torch_reserved_mib": round(torch.cuda.max_memory_reserved() / 2**20, 1),
    }
