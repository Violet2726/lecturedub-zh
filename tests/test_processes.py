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

    def test_idle_deadline_covers_descendants_that_keep_inherited_pipes_open(self):
        # The launcher exits with code zero. Its child still holds an output
        # descriptor. Waiting only on the launcher cannot unblock a pipe read.
        for stream in ("stdout", "stderr"):
            with self.subTest(inherited=stream):
                child = (
                    "import sys,subprocess as sp;"
                    "sp.Popen([sys.executable,'-c','import time;time.sleep(4)'],"
                    + ("stderr" if stream == "stdout" else "stdout")
                    + "=sp.DEVNULL)"
                )
                start = time.monotonic()
                with self.assertRaises(CommandError) as failure:
                    command(python(child), timeout=0.75)
                self.assertEqual(failure.exception.kind, "timeout")
                self.assertLess(time.monotonic() - start, 3)

    @unittest.skipIf(os.name == "nt", "POSIX parent-death signal")
    def test_terminated_worker_releases_the_media_process_lock(self):
        import fcntl
        import selectors
        from tempfile import TemporaryDirectory

        tmp = Path(self.enterContext(TemporaryDirectory()))
        marker = tmp / "child.lock"
        # The worker normally receives SIGTERM when its controller dies. Its
        # decoder must not outlive the project lock, even in a separate group.
        script = """
from lecturedub_zh import common
from pathlib import Path
import sys
common.worker_run=Path(sys.argv[1]).parent
child="import fcntl,sys,time; f=open(sys.argv[1],'w'); fcntl.flock(f,fcntl.LOCK_EX); print('locked',flush=True); time.sleep(4)"
try:
    with common._stream([sys.executable,'-c',child,sys.argv[1]]) as pipe:
        print(pipe.readline().decode().strip(),flush=True)
        pipe.read()
except KeyboardInterrupt:
    pass
"""
        with subprocess.Popen([*python(script), marker], stdout=subprocess.PIPE) as worker:
            try:
                with selectors.DefaultSelector() as events:
                    events.register(worker.stdout, selectors.EVENT_READ)
                    self.assertTrue(events.select(timeout=5))
                    self.assertEqual(worker.stdout.readline(), b"locked\n")
            finally:
                worker.terminate()
                worker.wait(timeout=3)
        with marker.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_abrupt_worker_death_does_not_leave_a_decoder_alive(self):
        # No finally block can run after TerminateProcess or SIGKILL. Retain a
        # kernel reference to this exact decoder until we have observed its exit.
        from contextlib import ExitStack
        from tempfile import TemporaryDirectory

        root = self.enterContext(TemporaryDirectory())
        script = """
from lecturedub_zh import common
from pathlib import Path
import sys
common.worker_run = Path(sys.argv[1])
child = "import os,time; print(os.getpid(),flush=True); time.sleep(5)"
with common._stream([sys.executable,"-c",child]) as stream:
    print(int(stream.readline()),flush=True)
    sys.stdin.read(1)
"""
        with ExitStack() as stack:
            worker = stack.enter_context(
                subprocess.Popen(
                    [*python(script), root], stdin=subprocess.PIPE, stdout=subprocess.PIPE
                )
            )
            try:
                pid = int(worker.stdout.readline())
                if os.name == "nt":
                    import _winapi

                    handle = _winapi.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
                    stack.callback(_winapi.CloseHandle, handle)
                else:
                    import select

                    fd = os.pidfd_open(pid)
                    stack.callback(os.close, fd)
            finally:
                worker.kill()
                worker.wait(timeout=3)
            if os.name == "nt":
                self.assertEqual(_winapi.WaitForSingleObject(handle, 2000), _winapi.WAIT_OBJECT_0)
            else:
                self.assertTrue(select.select([fd], [], [], 2)[0])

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
    def child(self, program, *, idle=1.0):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from lecturedub_zh import cli

        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.worker_root = root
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
            patch.object(cli, "STAGE_IDLE", idle),
            patch.object(cli, "STOP_GRACE", 0.3),
        ):
            return cli.child("align", job, gpu)

    def test_studio_waits_for_shared_engine_before_accepting_a_job(self):
        import json
        from tempfile import TemporaryDirectory

        from lecturedub_zh.offline import exclusive

        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        (root / "work").mkdir()
        folder = root / "job"
        request = {"op": "run", "input": str(root / "missing.mp4"), "output": str(folder)}
        payload = json.dumps({"protocol": common.PROTOCOL, "request": request}) + "\n"
        for cancel in (True, False):
            with self.subTest(cancel=cancel):
                log = root / f"events-{cancel}"
                with log.open("wb") as events:
                    with exclusive(root / "work/dub.lock"):
                        proc = self.enterContext(
                            subprocess.Popen(
                                [sys.executable, "-B", "-u", "-m", "lecturedub_zh.studio"],
                                cwd=common.CODE,
                                env={**os.environ, "LECTUREDUB_ZH_HOME": str(root)},
                                stdin=subprocess.PIPE,
                                stdout=events,
                                stderr=subprocess.PIPE,
                            )
                        )
                        self.addCleanup(proc.kill)
                        proc.stdin.write(payload.encode())
                        proc.stdin.flush()
                        until = time.monotonic() + 12
                        while (
                            proc.poll() is None
                            and b"\n" not in log.read_bytes()
                            and time.monotonic() < until
                        ):
                            time.sleep(0.03)
                        self.assertFalse(folder.exists())
                        if cancel:
                            proc.stdin.close()
                            proc.wait(timeout=10)
                    proc.wait(timeout=10)
                replies = [json.loads(s) for s in log.read_bytes().splitlines()]
                self.assertEqual([r["event"] for r in replies], ["stage", "error"], replies)
                self.assertEqual(replies[0]["stage"], "wait")
                self.assertEqual(replies[-1]["kind"], "interrupted" if cancel else "input")
                self.assertEqual(proc.returncode, 130 if cancel else 1)
                self.assertFalse(folder.exists())

    def test_idle_worker_that_ignores_interrupt_is_reaped(self):
        start = time.monotonic()
        with self.assertRaises(common.DubError) as expired:
            self.child("signal.signal(signal.SIGINT, signal.SIG_IGN)\ntime.sleep(4)")
        self.assertEqual(expired.exception.kind, "timeout")
        self.assertLess(time.monotonic() - start, 3.5)

    def test_worker_exit_releases_native_child_resources(self):
        from lecturedub_zh.offline import exclusive

        helper = """
import os,signal,time
signal.signal(signal.SIGINT,signal.SIG_IGN)
with open('resource.lock','a+b') as f:
    if os.name=='nt':
        import msvcrt
        msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
    else:
        import fcntl
        fcntl.flock(f,fcntl.LOCK_EX)
    with open('opening','w') as marker:marker.write(str(os.getpid()))
    os.replace('opening','opened')
    time.sleep(30)
    open('expired','w').close()
"""
        program = (
            "import subprocess\nsignal.signal(signal.SIGINT,signal.SIG_IGN)\n"
            f"subprocess.Popen([sys.executable,'-c',{helper!r}])\n"
            "while not Path('opened').exists():time.sleep(.01)\n"
            "os.utime(run)\n"
        )
        for stop in ("deadline", "crash"):
            with self.subTest(stop=stop):
                # Give both interpreters time to start on a busy host. The
                # last activity marks a live helper holding the actual lock.
                if stop == "deadline":
                    with self.assertRaises(common.DubError) as expired:
                        self.child(program + "time.sleep(30)", idle=4.0)
                    self.assertEqual(expired.exception.kind, "timeout")
                else:
                    result = self.child(program + "os._exit(19)", idle=4.0)
                    self.assertEqual(result["returncode"], 19)
                pid = int((self.worker_root / "opened").read_text())
                # A signal is asynchronous. Observe kernel exit, not a fixed sleep,
                # then demand a real lock acquisition before natural expiry.
                if os.name == "nt":
                    import _winapi

                    try:
                        handle = _winapi.OpenProcess(0x00100000, False, pid)
                    except OSError as exc:
                        if exc.winerror != 87:  # ERROR_INVALID_PARAMETER: no such PID
                            raise
                    else:
                        try:
                            self.assertEqual(
                                _winapi.WaitForSingleObject(handle, 500), _winapi.WAIT_OBJECT_0
                            )
                        finally:
                            _winapi.CloseHandle(handle)
                else:
                    import select

                    try:
                        fd = os.pidfd_open(pid)
                    except ProcessLookupError:
                        pass
                    else:
                        try:
                            self.assertTrue(select.select([fd], [], [], 0.5)[0])
                        finally:
                            os.close(fd)
                with exclusive(self.worker_root / "resource.lock"):
                    self.assertFalse((self.worker_root / "expired").exists())

    def test_active_long_worker_and_abnormal_exit(self):
        result = self.child(
            "for _ in range(8):\n os.utime(run)\n time.sleep(.25)\n"
            "(run/'align.json').write_text(json.dumps(dict(summary='done')), encoding='utf8')"
        )
        self.assertEqual(result["summary"], "done")
        failure = self.child("os._exit(19)")
        self.assertEqual((failure["returncode"], failure["error_kind"]), (19, "process"))
