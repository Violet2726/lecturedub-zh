"""Optional diagnostic. Listen to the actual MP4 after time stretching and mixing.

The child runs a single local recognizer. Only one model step runs at a time.
These pronunciation discrepancies can be false alarms, especially on names,
numbers, code, mixed languages, accents, and very short utterances.
"""

from __future__ import annotations

import argparse
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lecturedub_zh import speech_backend
from lecturedub_zh.common import ROOT, DubError, ff, read, sha, write
from lecturedub_zh.offline import local_environment, deny_ip, verify_offline
from lecturedub_zh.subtitles import read_srt


def check(folder):
    import numpy as np
    from lecturedub_zh.quality import compare, transcribe

    start = time.monotonic()
    report = read(folder / "review.json")
    path = folder / "dubbed.mp4"
    if not report or not path.is_file():
        raise DubError("找不到完整的 review.json 和 dubbed.mp4。")
    rows = report["lines"]
    subs = read_srt(folder / "zh.srt", report["video_ms"])
    if [(c.start, c.end, c.text) for c in subs] != [
        (r["start"], r["end"], r["chinese"]) for r in rows
    ]:
        raise DubError("字幕与合成时的版本不同，请先重新运行配音。")
    pcm = np.frombuffer(
        ff(
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            path,
            "-map",
            "0:a:0",
            "-ac",
            1,
            "-ar",
            16000,
            "-f",
            "f32le",
            "pipe:1",
        ),
        dtype="<f4",
    )
    recognizer = speech_backend.model()
    result = []
    for i, line in enumerate(rows, 1):
        first, last = line["start"] * 16, line["speech_end"] * 16
        info = compare(line["spoken"], transcribe(recognizer, pcm[first:last]))
        result.append(dict(index=i, text=line["spoken"], **info))
        if i % 20 == 0 or i == len(rows):
            print("成片回听", i, "/", len(rows), flush=True)
    units = sum(v["units"] for v in result)
    edits = sum(v["edits"] for v in result)
    data = dict(
        device=speech_backend.device(),
        model="faster-whisper-large-v2",
        audio="MP4 first AAC",
        video_sha256=sha(path),
        total=len(rows),
        edits=edits,
        units=units,
        pronunciation_error=round(edits / max(1, units), 5),
        empty=[r["index"] for r in result if not r["transcript"].strip()],
        review=[r["index"] for r in result if r["suspect"]],
        high_discrepancy=[r["index"] for r in result if r["edits"] >= 3 and r["error"] > 0.25],
        seconds=round(time.monotonic() - start, 3),
        lines=result,
    )
    write(folder / "mix-check.json", data)
    print("读音差异率", data["pronunciation_error"], "差异较大", data["high_discrepancy"])


def main():
    p = argparse.ArgumentParser(description="解码成片，用独立进程回听最终混音，生成 mix-check.json")
    p.add_argument("job", type=Path, help="含 review.json、zh.srt 与 dubbed.mp4 的目录")
    p.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    p.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args()
    folder = args.job.resolve()
    if args.worker:
        verify_offline()
        try:
            check(folder)
        except DubError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    local_environment()
    deny_ip()
    with (ROOT / "work/dub.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DubError("另一任务正在使用本项目，请等它结束。") from exc
        if not (folder / "review.json").is_file():
            raise DubError("找不到 review.json，请指定成片目录。")

        def execute(dev):
            print(f"成片回听 [{dev.upper()}]", flush=True)
            env = dict(os.environ, HOME=str(ROOT / "work/runtime-home"))
            speech_backend.set_env(env, dev)
            return subprocess.call(
                [sys.executable, str(Path(__file__).resolve()), str(folder), "--worker"],
                cwd=ROOT,
                pass_fds=(lock.fileno(),),
                env=env,
            )

        auto = args.device == "auto"
        rc = speech_backend.run_device("cuda" if auto else args.device, auto, execute)
        return rc if rc >= 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except DubError as exc:
        sys.exit(str(exc))
