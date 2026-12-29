"""Real pipes: a quiet child is different from an active, long-running encoder."""

from pathlib import Path
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from lecturedub_zh import common
from lecturedub_zh.common import CommandError, command


def python(script):
    return [sys.executable, "-u", "-c", script]


class MediaProcesses(unittest.TestCase):
    def test_finite_capture_cannot_buffer_an_entire_unexpected_track(self):
        with self.assertRaises(CommandError) as failure:
            command(python("import sys;sys.stdout.buffer.write(b'x' * (33 << 20))"))
        self.assertEqual(failure.exception.kind, "process")

    def test_deadline_stops_a_silent_child_and_one_producing_only_diagnostics(self):
        for emit in ("", "print('stalled', file=sys.stderr)"):
            with self.subTest(emit=emit):
                script = "import time,sys\nfor _ in range(80):\n    time.sleep(.05)\n    " + emit
                start = time.monotonic()
                with self.assertRaises(CommandError) as failure:
                    command(python(script), timeout=0.5)
                self.assertEqual(failure.exception.kind, "timeout")
                self.assertLess(time.monotonic() - start, 3)

    def test_stdout_and_advancing_media_clock_renew_only_the_idle_deadline(self):
        for line in ("print(i)", "print(f'out_time_us={i}',file=sys.stderr)"):
            with self.subTest(line=line):
                data = command(
                    python(
                        "import time,sys\nfor i in range(8):\n    " + line + "\n    time.sleep(.18)"
                    ),
                    timeout=0.85,
                )
                self.assertEqual(
                    data.splitlines(),
                    [str(i).encode() for i in range(8)] if line == "print(i)" else [],
                )
        with self.assertRaises(CommandError) as stalled:
            command(
                python(
                    "import sys,time\nfor i in range(20):\n print('out_time_us=1',file=sys.stderr);time.sleep(.1)"
                ),
                timeout=0.6,
            )
        self.assertEqual(stalled.exception.kind, "timeout")

    def test_duplex_and_large_diagnostics_do_not_deadlock_or_own_a_spool_file(self):
        data = b"abcdef" * (1 << 18)
        script = (
            "import sys;sys.stderr.buffer.write(b'!'*(4<<20));"
            "sys.stdout.buffer.write(b'abc'*(1<<18));sys.stdout.buffer.write(sys.stdin.buffer.read())"
        )
        self.assertEqual(command(python(script), data), b"abc" * (1 << 18) + data)
        with patch.object(common.tempfile, "TemporaryFile", side_effect=OSError("no temp space")):
            with self.assertRaisesRegex(CommandError, "tail-marker") as failed:
                with common._stream(
                    python(
                        "import sys;print('x'*2_000_000+'tail-marker',file=sys.stderr);sys.exit(6)"
                    )
                ) as stream:
                    stream.read(1)
        self.assertLess(len(str(failed.exception)), 3000)

    def test_consumer_failure_reaps_the_real_child(self):
        script = "import os,time;print(os.getpid(),os.getppid());time.sleep(10)"
        created = []
        popen = subprocess.Popen

        def start(*args, **kwargs):
            created.append(popen(*args, **kwargs))
            return created[-1]

        with (
            patch.object(common.subprocess, "Popen", start),
            self.assertRaisesRegex(ValueError, "stop"),
        ):
            with common._stream(python(script)) as stream:
                pid, parent = map(int, stream.readline().split())
                if os.name == "nt":
                    import _winapi

                    # A venv redirector may own the interpreter. Observe the
                    # actual interpreter handle as well as the launcher.
                    self.assertIn(created[0].pid, (pid, parent))
                    handle = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
                    self.addCleanup(_winapi.CloseHandle, handle)
                else:
                    self.assertEqual(pid, created[0].pid)
                raise ValueError("stop")
        self.assertIsNotNone(created[0].poll())
        if os.name == "nt":
            self.assertEqual(_winapi.WaitForSingleObject(handle, 1000), _winapi.WAIT_OBJECT_0)


class WorkerProcesses(unittest.TestCase):
    def child(self, program):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from lecturedub_zh import cli

        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        (root / "work").mkdir()
        module = root / "lecturedub_zh"
        module.mkdir()
        (module / "__init__.py").touch()
        (module / "worker.py").write_text(
            "import sys,os,time,json,signal\nfrom pathlib import Path\nrun = Path(sys.argv[2]).parent\n"
            + program,
            encoding="utf-8",
        )
        job = common.Job(
            dict(input="local", output=str(root), run=str(root / "runs"), media=dict(duration=5000))
        )
        job.run.mkdir()
        job.lock_fds = ()
        gpu = SimpleNamespace(used=lambda: None, temperature=lambda: None, utilization=lambda: None)
        with (
            patch.object(cli, "CODE", root),
            patch.object(cli, "ROOT", root),
            patch.object(cli, "STAGE_IDLE", 1.0),
            patch.object(cli, "STOP_GRACE", 0.3),
        ):
            return cli.child("align", job, gpu)

    def test_idle_worker_that_ignores_interrupt_is_reaped(self):
        start = time.monotonic()
        with self.assertRaises(common.DubError) as expired:
            self.child("signal.signal(signal.SIGINT, signal.SIG_IGN)\ntime.sleep(4)")
        self.assertEqual(expired.exception.kind, "timeout")
        self.assertLess(time.monotonic() - start, 3.5)

    def test_active_long_worker_and_abnormal_exit(self):
        result = self.child(
            "for _ in range(8):\n os.utime(run)\n time.sleep(.25)\n"
            "(run/'align.json').write_text(json.dumps(dict(summary='done')), encoding='utf8')"
        )
        self.assertEqual(result["summary"], "done")
        failure = self.child("os._exit(19)")
        self.assertEqual((failure["returncode"], failure["error_kind"]), (19, "process"))
