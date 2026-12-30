"""Exercise interruption, text and timing edits and cache repair in a fresh job.

Call .venv/bin/python scripts/test_resume.py examples/one-minute.mp4 [--no-separate].
Uses real models, requires an input with at least four distinct lines of speech.
"""

import sys
import time
import subprocess as sp
import signal
import tempfile
import argparse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lecturedub_zh.common import CODE, ROOT, sha, read, write, write_text
from lecturedub_zh.subtitles import read_srt, Cue, srt


def main():
    parser = argparse.ArgumentParser(
        description="在新目录实测中断恢复、单句与时间修订、回滚和缓存修复"
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("--no-separate", action="store_true")
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error("请输入存在的带英文讲话的视频")
    scratch = ROOT / "work" / "acceptance"
    scratch.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="resume-", dir=scratch))
    source = args.input.resolve()
    command = [str(CODE / "dub"), str(source), "-o", str(out)]
    if args.no_separate:
        command.append("--no-separate")
    log = out.parent / (out.name + ".log")
    state = dict(folder=out.name)

    def run(stop=False):
        with log.open("a") as f:
            p = sp.Popen(command, cwd=CODE, stdout=f, stderr=sp.STDOUT)
            if stop:
                while p.poll() is None:
                    if len(list((out / ".cache/tts").glob("*.json"))) >= 3:
                        p.send_signal(signal.SIGINT)
                        break
                    time.sleep(0.12)
            ret = p.wait()
        metrics = read(out / "last-run.json")
        print(ret, metrics["status"], metrics["seconds"], flush=True)
        if stop:
            assert ret == 130 and metrics["status"] == "interrupted", ret
        else:
            assert ret == 0 and metrics["status"] == "complete", ret
        return metrics

    def copies(sub):
        return {
            p.name: (sha(p), p.stat().st_mtime_ns) for p in (out / ".cache" / sub).glob("*.wav")
        }

    def get(status, stage):
        return next(r for r in status["stages"] if r["stage"] == stage)

    def same(a, b):
        return all(b.get(k) == v for k, v in a.items())

    print("testing", out, flush=True)
    first = run(True)
    state.update(interrupt=first)
    partial = copies("tts")
    assert len(partial) >= 3
    second = run()
    tts = get(second, "tts")
    assert tts["generated"] <= tts["total"] - len(partial)
    assert same(partial, copies("tts"))
    assert all(get(second, n)["cached"] for n in ["asr", "translate", "extract", "separate"])
    state.update(interrupted_after=len(partial), preserved_partial=True, resume=second)
    write(out / "test-results.json", state)
    all_audio = copies("tts")
    all_aligned = copies("aligned")
    orig_hash = sha(out / "dubbed.mp4")
    original_zh = (out / "zh.srt").read_text()
    duration = read(out / "job.json")["media"]["duration"]
    cues = read_srt(out / "zh.srt", duration)
    edited = max(range(len(cues)), key=lambda i: cues[i].length)
    c = cues[edited]
    new = "接下来，" + c.text
    cues[edited] = Cue(c.start, c.end, new)
    write_text(out / "zh.srt", srt(cues))
    third = run()
    assert sha(out / "dubbed.mp4") != orig_hash
    assert get(third, "asr")["cached"] and get(third, "translate")["cached"]
    assert get(third, "tts")["generated_lines"] == [edited + 1]
    assert get(third, "align")["generated_lines"] == [edited + 1]
    assert same(all_audio, copies("tts")) and same(all_aligned, copies("aligned"))
    assert read_srt(out / "zh.srt", duration)[edited].text == new
    state.update(edited=edited + 1, changed_only_one=True, edit_run=third)
    write(out / "test-results.json", state)
    fourth = run()
    for name in (
        "extract",
        "separate",
        "asr",
        "translate",
        "reference",
        "tts",
        "check",
        "align",
        "mux",
    ):
        assert get(fourth, name)["cached"], name
    state.update(noop=fourth)
    # A shorter slot can legitimately select a different take. It must never
    # invalidate the first reading, its transcript or an unrelated interval.
    change = min(250, c.length // 4)
    assert c.length - change >= 150 and change > 0
    cues[edited] = Cue(c.start, c.end - change, new)
    before_timing = copies("tts")
    write_text(out / "zh.srt", srt(cues))
    timing = run()
    assert all(get(timing, k)["cached"] for k in ("asr", "translate", "tts", "check"))
    assert same(before_timing, copies("tts"))
    assert set(get(timing, "align")["generated_lines"]) <= {edited + 1}
    report = read(out / "review.json")["lines"][edited]
    assert (report["start"], report["end"], report["chinese"]) == (c.start, c.end - change, new)
    state.update(retime_ms=-change, retime_run=timing)
    write(out / "test-results.json", state)
    write_text(out / "zh.srt", original_zh)
    final = run()
    assert get(final, "tts")["generated"] == 0 and get(final, "align")["generated"] == 0
    state.update(restore=final, restored_bytes_equal=(orig_hash == sha(out / "dubbed.mp4")))
    write(out / "test-results.json", state)
    assert state["restored_bytes_equal"]

    # Corrupt one reproducible artefact in this private scratch job. Keep the
    # length identical so a size-only cache check would miss the damage.
    name = min(all_aligned)
    damaged = out / ".cache/aligned" / name
    assert not damaged.is_symlink() and damaged.resolve().is_relative_to(out.resolve())
    intact = copies("aligned")
    intact.pop(name)
    with damaged.open("r+b") as stream:
        stream.seek(-1, 2)
        last = stream.read(1)
        stream.seek(-1, 2)
        stream.write(bytes([last[0] ^ 1]))
    repaired = run()
    assert get(repaired, "tts")["cached"] and get(repaired, "check")["cached"]
    assert get(repaired, "align")["generated"] == 1
    assert get(repaired, "mux")["cached"] and sha(out / "dubbed.mp4") == orig_hash
    assert sha(damaged) == all_aligned[name][0] and same(intact, copies("aligned"))
    state.update(repaired_one=True, repair_run=repaired)
    write(out / "test-results.json", state)
    print(
        "PASS",
        state["folder"],
        state["interrupted_after"],
        state["edited"],
        state["restored_bytes_equal"],
    )


if __name__ == "__main__":
    main()
