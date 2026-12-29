"""Project invariants at process, file and media boundaries."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lecturedub_zh import cli, project, studio
from lecturedub_zh.common import DubError, Job, read, sha, write
from lecturedub_zh.offline import exclusive
from lecturedub_zh.subtitles import Cue, srt
from lecturedub_zh.translate import translate


def switch(job):
    """Exercise the file switch with arbitrary bytes in all eleven slots.

    The full controller/receipt contract is exercised separately in test_publication.
    """
    from lecturedub_zh.project import FILES, _switch, proof

    staged = {n: sha(job.work / n) for n in FILES if (job.work / n).is_file()}
    _switch(job, staged, {}, proof(job.run))


class ProjectIntegrity(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.src = self.root / "movie.mp4"
        self.src.write_bytes(b"original video")
        self.folder = self.root / "course"
        run = self.folder / "runs/20261201"
        run.mkdir(parents=True)
        self.media = dict(duration=5000)
        cfg = dict(
            input=str(self.src),
            output=str(self.folder),
            run=str(run),
            sha256=sha(self.src),
            no_separate=True,
            media=self.media,
            stop_after="translate",
            glossary={},
        )
        self.job = Job(cfg)
        write(self.folder / "job.json", cfg)
        write(run / "config.json", cfg)
        write(run / "metrics.json", dict(status="paused"))
        self.job.en.write_text(srt([Cue(0, 2500, "Hello.")]))
        self.job.zh.write_text(srt([Cue(0, 2500, "你好。")]))
        write(run / "asr.json", dict(english_sha256=sha(self.job.en)))
        write(run / "translate.json", dict(chinese_sha256=sha(self.job.zh)))

    def execute(self):
        args = cli.parser().parse_args([str(self.src), "-o", str(self.folder), "--no-separate"])
        with (
            patch.object(cli, "source_info", return_value=self.media),
            patch.object(cli.signal, "signal"),
            patch.object(cli, "ROOT", self.root),
        ):
            (self.root / "work").mkdir(exist_ok=True)
            cli.execute(args)

    def test_busy_attempt_cannot_create_a_run_or_change_active_document(self):
        before = studio.snapshot(studio.latest(self.folder))
        self.assertEqual(before["stage"], "translate")
        with exclusive(self.job.cache / "edit.lock"), self.assertRaises(DubError) as blocked:
            self.execute()
        self.assertEqual(blocked.exception.kind, "busy")
        self.assertEqual(studio.snapshot(studio.latest(self.folder)), before)
        self.assertEqual(list((self.folder / "runs").iterdir()), [self.job.run])

    def test_failed_attempt_cannot_displace_success(self):
        rejected = self.folder / "runs/20261202"
        write(rejected / "config.json", {**self.job.cfg, "run": str(rejected)})
        write(rejected / "metrics.json", dict(status="failed"))
        self.assertEqual(studio.latest(self.folder).run, self.job.run)
        self.assertEqual(
            studio.dispatch(dict(op="open", output=str(self.folder)))["stage"], "translate"
        )

    def test_replaced_source_rejected_even_at_same_size_and_date(self):
        stamp = self.src.stat()
        self.src.write_bytes(b"replaced video")
        os.utime(self.src, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaises(DubError) as blocked:
            studio.dispatch(dict(op="open", output=str(self.folder), input=str(self.src)))
        self.assertEqual(blocked.exception.kind, "source")

    def test_interrupted_origin_write_never_converts_machine_text_to_import(self):
        self.job.zh.unlink()
        tag = self.job.cache / "translation.json"
        replace = os.replace

        def full(src, dest):
            if Path(dest) == tag:
                raise OSError("cannot publish origin")
            replace(src, dest)

        rows = [Cue(0, 2500, "第一次。")]
        with (
            patch("lecturedub_zh.translate._load", return_value=(rows, 1)),
            patch("os.replace", side_effect=full),
            self.assertRaises(OSError),
        ):
            translate(self.job)
        self.job.en.write_text(srt([Cue(0, 2500, "Changed.")]))
        new = [Cue(0, 2500, "第二次。")]
        with patch("lecturedub_zh.translate._load", return_value=(new, 1)):
            translate(self.job)
        self.assertEqual(self.job.zh.read_text(), srt(new))
        self.assertNotIn("imported", read(tag))

    def prepared(self, number):
        from lecturedub_zh.project import begin, FILES

        job = begin(
            {**self.job.cfg, "run": str(self.folder / f"runs/{number}"), "subtitles": "bilingual"}
        )
        for name in FILES:
            (job.work / name).write_bytes(f"new:{name}".encode())
        write(job.run / "metrics.json", {"status": "paused"})
        return job

    def test_every_rename_is_recoverable_before_or_after_the_commit(self):
        from lecturedub_zh.project import FILES, locked

        # Cover both an in-place upgrade and newly introduced outputs.
        for i, name in enumerate(FILES):
            if i % 2 and not (self.folder / name).is_file():
                (self.folder / name).write_bytes(f"previous:{name}".encode())

        def snapshot():
            return {
                name: (self.folder / name).read_bytes()
                for name in FILES
                if (self.folder / name).exists()
            }

        previous = snapshot()
        # One intent replacement precedes the moves and one commit follows them.
        count = len(previous) + len(FILES) + 2
        replace, move = os.replace, project.move_new
        for cut in range(1, count + 1):
            with self.subTest(cut=cut):
                remaining = cut

                def crash(src, dst):
                    nonlocal remaining
                    if Path(dst).name in ("rollback.json", "job.json"):
                        replace(src, dst)
                    else:
                        move(src, dst)
                    if Path(dst).name == "rollback.json":
                        return
                    remaining -= 1
                    if not remaining:
                        raise SystemExit("abrupt exit")

                with locked(self.folder):
                    job = self.prepared(20261202 + cut)
                    with (
                        patch("os.replace", crash),
                        patch.object(project, "move_new", crash),
                        self.assertRaises(SystemExit),
                    ):
                        switch(job)
                # Reopening triggers recovery. Repeating it must be harmless.
                for _ in range(2):
                    with locked(self.folder):
                        current = studio.latest(self.folder)
                        if cut < count:
                            self.assertEqual(snapshot(), previous)
                            self.assertEqual(current.run, self.job.run)
                        else:
                            self.assertEqual(current.run, job.run)
                            self.assertEqual(snapshot(), {n: f"new:{n}".encode() for n in FILES})
                    self.assertFalse(job.work.exists())

    def test_rollback_can_restart_after_each_of_its_own_file_moves(self):
        from lecturedub_zh.project import locked, FILES

        original = {}
        for name in FILES:
            path = self.folder / name
            if not path.exists() and name.endswith(".json"):
                path.write_bytes(b"{}")
            if path.exists():
                original[name] = path.read_bytes()
        replace = project.move_new

        def stop_after_switch(src, dst):
            replace(src, dst)
            if Path(dst) == self.folder / FILES[-1]:
                raise SystemExit

        with locked(self.folder):
            job = self.prepared(20261202)
            with (
                patch.object(project, "move_new", side_effect=stop_after_switch),
                self.assertRaises(SystemExit),
            ):
                switch(job)

        def stop_after_move(src, dst):
            replace(src, dst)
            raise SystemExit

        with patch.object(project, "move_new", side_effect=stop_after_move):
            for i in range(len(FILES) + len(original)):
                with self.subTest(move=i), self.assertRaises(SystemExit), locked(self.folder):
                    self.fail("recovery still had work to do")
        with locked(self.folder):
            self.assertEqual(
                {n: (self.folder / n).read_bytes() for n in FILES if (self.folder / n).exists()},
                original,
            )
            self.assertFalse(job.work.exists())

    def test_interrupted_recovery_keeps_both_unexpected_edit_and_backup(self):
        from lecturedub_zh.project import locked

        replace = project.move_new

        def crash(src, dst):
            replace(src, dst)
            if Path(dst) == self.job.zh:
                raise KeyboardInterrupt

        original = self.job.zh.read_bytes()
        with locked(self.folder):
            job = self.prepared(20261202)
            with (
                patch.object(project, "move_new", side_effect=crash),
                self.assertRaises(KeyboardInterrupt),
            ):
                switch(job)
        self.job.zh.write_bytes(b"outside edit")
        with self.assertRaises(DubError) as blocked, locked(self.folder):
            self.fail("outside edit must not be overwritten")
        self.assertEqual(blocked.exception.kind, "conflict")
        self.assertEqual(self.job.zh.read_bytes(), b"outside edit")
        self.assertEqual((job.work / "old-zh.srt").read_bytes(), original)

    def test_missing_or_damaged_backup_cannot_erase_the_surviving_working_copy(self):
        from lecturedub_zh.project import locked

        replace = project.move_new

        def crash(src, dst):
            replace(src, dst)
            if Path(dst) == self.job.zh:
                raise KeyboardInterrupt

        old = self.job.zh.read_bytes()
        with locked(self.folder):
            job = self.prepared(20261202)
            with (
                patch.object(project, "move_new", side_effect=crash),
                self.assertRaises(KeyboardInterrupt),
            ):
                switch(job)
        backup = job.work / "old-zh.srt"
        backup.unlink()
        for damaged in (None, b"corrupt"):
            if damaged:
                backup.write_bytes(damaged)
            with self.assertRaises(DubError), locked(self.folder):
                self.fail("incomplete rollback discarded the only remaining copy")
            self.assertEqual(self.job.zh.read_bytes(), b"new:zh.srt")
            self.assertTrue((job.work / "rollback.json").exists())
        backup.write_bytes(old)
        with locked(self.folder):
            self.assertEqual(self.job.zh.read_bytes(), old)

    def test_edit_during_generation_and_nonlocal_pointer_are_rejected(self):
        from lecturedub_zh.project import locked

        with locked(self.folder):
            job = self.prepared(20261202)
            self.job.zh.write_bytes(b"manual")
            with self.assertRaises(DubError) as blocked:
                switch(job)
            self.assertEqual(blocked.exception.kind, "conflict")
        with locked(self.folder):
            self.assertEqual(self.job.zh.read_bytes(), b"manual")
            self.assertEqual((job.run / "unpublished-zh.srt").read_bytes(), b"new:zh.srt")
            self.assertEqual(studio.latest(self.folder).run, self.job.run)
        path = self.folder / "job.json"
        write(path, {**read(path), "current": "../other"})
        with self.assertRaises(DubError):
            studio.latest(self.folder)

    def test_published_run_is_not_ordered_by_wall_clock(self):
        from lecturedub_zh.project import locked

        with locked(self.folder):
            job = self.prepared(20251101)
            switch(job)
        with locked(self.folder):
            self.assertEqual(studio.latest(self.folder).run, job.run)
            write(job.run / "config.json", {**job.cfg, "readings": {"a": "b"}})
            with self.assertRaises(DubError):
                studio.latest(self.folder)

    def test_terminated_process_at_switch_recovers_on_next_open(self):
        import subprocess
        import sys

        before = self.job.zh.read_bytes()
        script = """
import os,sys
from lecturedub_zh import project
from pathlib import Path
from lecturedub_zh.common import read,write,sha
from lecturedub_zh.project import locked, begin, _switch, proof

folder = Path(sys.argv[1])
with locked(folder):
    cfg=read(folder / 'job.json')
    job=begin({**cfg, 'run':str(folder/'runs/20261203'),'subtitles':'bilingual'})
    job.zh.write_bytes(b'replacement')
    write(job.run/'metrics.json',dict(status='paused',run=job.run.name))
    real=project.move_new
    def interrupt(src,dst):
        real(src,dst)
        if Path(dst)==folder/'zh.srt':
            os._exit(75)
    project.move_new=interrupt
    _switch(job, {"en.srt":sha(job.en), "zh.srt":sha(job.zh)}, {}, proof(job.run))
"""
        run = subprocess.run([sys.executable, "-c", script, str(self.folder)], timeout=20)
        self.assertEqual(run.returncode, 75)
        self.assertNotEqual(self.job.zh.read_bytes(), before)
        doc = studio.dispatch(dict(op="open", output=str(self.folder)))
        self.assertEqual(doc["stage"], "translate")
        self.assertEqual(self.job.zh.read_bytes(), before)
        self.assertIn("中断", doc["warning"])
        self.assertEqual(doc["edition"], self.job.run.name)
        self.assertEqual(read(self.folder / "runs/20261203/metrics.json")["status"], "interrupted")
        self.assertEqual(read(self.folder / "last-run.json")["run"], "20261203")
        self.assertEqual(studio.latest(self.folder).run.name, "20261201")

    def test_failed_first_configuration_is_resumable(self):
        from lecturedub_zh.project import begin, locked
        import errno

        folder = self.root / "new"
        folder.mkdir()
        config = {
            **self.job.cfg,
            "output": str(folder),
            "subtitles": "existing",
            "run": str(folder / "runs/20261202"),
        }
        replace = os.replace

        def full(src, dst):
            if Path(dst).name == "config.json":
                raise OSError(errno.ENOSPC, "disk full")
            replace(src, dst)

        with (
            locked(folder, create=True),
            patch("os.replace", side_effect=full),
            self.assertRaises(OSError),
        ):
            begin(config)
        with locked(folder, create=True):
            job = begin({**config, "run": str(folder / "runs/20261203")})
            write(job.run / "metrics.json", dict(status="paused"))
            switch(job)
        with locked(folder):
            self.assertEqual(studio.latest(folder).run, job.run)

    def test_existing_text_without_origin_requires_explicit_import(self):
        # An interrupted write or a partial restore can predate job.json origins.
        original = self.job.zh.read_bytes()
        self.job.en.write_text(srt([Cue(0, 2500, "Changed source.")]))
        with self.assertRaisesRegex(DubError, "--chinese") as blocked:
            translate(self.job)
        self.assertEqual(blocked.exception.kind, "cache")
        self.assertFalse(self.job.translation.exists())
        self.assertEqual(self.job.zh.read_bytes(), original)
        self.job.cfg["chinese"] = [Cue(0, 2500, "你好。").json()]
        self.assertEqual(translate(self.job)["generated"], 0)
        self.assertEqual(read(self.job.translation)["imported"], self.job.cfg["chinese"])
        self.assertEqual(self.job.zh.read_bytes(), original)

    def test_missing_origin_cannot_change_ownership_of_working_text(self):
        from lecturedub_zh.project import begin, locked

        with locked(self.folder):
            job = self.prepared(20261202)
            switch(job)
        # Finish the normal post-commit cleanup first. Damage before cleanup
        # must block recovery itself and preserve the journal and backups.
        with locked(self.folder):
            self.assertEqual(studio.latest(self.folder).run, job.run)
        self.job.translation.unlink()
        with locked(self.folder), self.assertRaisesRegex(DubError, "--chinese"):
            begin(
                {**self.job.cfg, "run": str(self.folder / "runs/20261203"), "subtitles": "existing"}
            )
        self.assertEqual(self.job.zh.read_bytes(), b"new:zh.srt")

    def test_worker_without_a_fresh_receipt_is_not_a_success(self):
        from unittest.mock import Mock

        gpu = Mock()
        gpu.used.return_value = None
        gpu.utilization.return_value = None
        gpu.temperature.return_value = None
        module = self.root / "lecturedub_zh"
        module.mkdir()
        (module / "__init__.py").touch()
        (module / "worker.py").write_text("raise SystemExit(0)")
        self.job.lock_fds = ()
        (self.root / "work").mkdir()
        with (
            patch.object(cli, "ROOT", self.root),
            patch.object(cli, "CODE", self.root),
        ):
            with self.assertRaises(DubError) as failed:
                cli.child("translate", self.job, gpu)
        self.assertEqual(failed.exception.kind, "process")
        self.assertFalse((self.job.run / "translate.json").exists())
