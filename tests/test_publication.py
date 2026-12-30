"""Exercise publication and recovery with real files, independent of model availability."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lecturedub_zh import project
from lecturedub_zh.common import CODE, DubError, digest, file_identity, read, record, sha, write
from lecturedub_zh.review import _draft, publish_review
from lecturedub_zh.subtitles import Cue, srt


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def edition(folder, number, *, reuse=False, stop=None):
    """A small controller/worker exchange with explicitly identified old/new bytes."""
    folder.mkdir(exist_ok=True)
    source = folder.parent / "input.mp4"
    if not source.exists():
        source.write_bytes(b"source video")
    job = project.begin(
        dict(
            input=str(source),
            sha256=sha(source),
            output=str(folder),
            run=str(folder / f"runs/{number}"),
            media=dict(duration=5000),
            stop_after=stop,
            no_separate=True,
            subtitles="bilingual",
            source_stat=file_identity(source),
            studio_options={},
        )
    )
    stages = []

    def finish(stage, names, **data):
        receipt = dict(summary=stage, artifacts={n: sha(job.result(n)) for n in names}, **data)
        write(job.run / f"{stage}.json", receipt)
        stages.append(dict(**receipt, stage=stage, returncode=0, receipt=digest(receipt)))

    suffix = "" if reuse or number == 1 else " 2"
    for name, text in (("en.srt", "One." + suffix), ("zh.srt", "一。" + suffix)):
        (job.work / name).write_text(srt([Cue(0, 5000, text)]), encoding="utf-8")
    write(job.asr, dict(english=number))
    write(job.translation, dict(chinese=number))
    finish("asr", ["en.srt", ".cache/asr.json"], english_sha256=sha(job.en))
    finish("translate", ["zh.srt", ".cache/translation.json"], chinese_sha256=sha(job.zh))

    def media(name, tag):
        if reuse:
            return [name, tag]
        (job.work / name).write_bytes(f"{number}-{name}".encode())
        write(job.work / tag, dict(file=record(job.work / name)))
        return [name, tag]

    review = _draft(job)
    write(job.run / "review.json", review)
    audio = media(".cache/mandarin.wav", ".cache/alignment.json")
    preview = None
    if stop:
        path = job.work / ".cache/preview.mkv"
        path.write_bytes(f"preview-{number}".encode())
        preview = record(path)
        publish_review(job, "align")
        audio.extend([".cache/preview.mkv", "review.html"])
    finish(
        "align",
        audio,
        preview=preview,
        reused_timeline=reuse,
        proof=digest(review, record(job.result(".cache/mandarin.wav")), preview),
    )
    if not stop:
        files = media("dubbed.mp4", ".cache/mux.json")
        publish_review(job, "mux")
        approved = read(job.work / "review.json")
        finish(
            "mux",
            files + ["review.json", "review.html"],
            files=approved["files"],
            review_digest=approved["digest"],
            cached=reuse,
        )
    metrics = dict(status="paused" if stop else "complete", run=job.run.name, stages=stages)
    write(job.run / "metrics.json", metrics)
    job.controller_metrics = metrics
    job.handoff = digest(project.control_files(job))
    return job


class Publication(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()

    def project(self, *, reuse=False, stop=None):
        folder = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        with project.locked(folder, create=True):
            first = edition(folder, 1, stop=stop)
            project.commit(first, first.controller_metrics)
        with project.locked(folder):
            return edition(folder, 2, reuse=reuse, stop=stop)

    def test_staging_copy_must_match_its_input_before_handoff(self):
        copy = project.shutil.copyfile
        for name in project.TRACKS:
            with self.subTest(name=name):
                old = self.project()
                project.recover(old.path)
                original = (old.path / name).read_bytes()

                def corrupt(source, dest):
                    copy(source, dest)
                    if source == old.path / name:
                        dest.write_bytes(b"!" * len(original))

                with patch.object(project.shutil, "copyfile", corrupt), self.assertRaises(DubError):
                    project.begin({**old.cfg, "run": str(old.path / "runs/3")})
                project.recover(old.path)
                self.assertEqual((old.path / name).read_bytes(), original)
                self.assertEqual(project.latest(old.path).run.name, "1")

    def test_worker_reopens_a_verified_backup_after_interruption(self):
        old = self.project()
        project.recover(old.path)
        job = project.begin({**old.cfg, "run": str(old.path / "runs/3")})
        previous = job.run / "previous-zh.srt"
        original = job.zh.read_bytes()
        with (
            patch("lecturedub_zh.common.write_text", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            job.save_user_file(job.zh, "new")
        self.assertEqual(previous.read_bytes(), original)
        self.assertEqual(job.zh.read_bytes(), original)
        reopened = type(job)(job.cfg, staging=True)
        reopened.save_user_file(reopened.zh, "new")
        self.assertEqual(reopened.zh.read_text(), "new")
        self.assertEqual(previous.read_bytes(), original)
        previous.write_bytes(b"external")
        with self.assertRaises(DubError):
            reopened.save_user_file(reopened.zh, "changed")
        self.assertEqual(reopened.zh.read_text(), "new")

    def test_worker_refuses_an_unrelated_previous_script(self):
        old = self.project()
        project.recover(old.path)
        job = project.begin({**old.cfg, "run": str(old.path / "runs/3")})
        previous = job.run / "previous-zh.srt"
        previous.write_bytes(b"external")
        with self.assertRaises(DubError):
            job.save_user_file(job.zh, "new")
        self.assertEqual(previous.read_bytes(), b"external")
        self.assertEqual(job.zh.read_bytes(), (job.path / "zh.srt").read_bytes())

    def test_failed_attempt_keeps_a_displaced_working_copy_outside_cleanup(self):
        # A human changed a line after the last complete edition. An external
        # file move during generation leaves the worker's copy as the only one.
        for name in ("en.srt", "zh.srt"):
            for replacement in (None, b"external change"):
                with self.subTest(name=name, replacement=replacement):
                    old = self.project()
                    project.recover(old.path)
                    live = old.path / name
                    manual = srt([Cue(0, 5000, "Manual correction 甲")]).encode()
                    live.write_bytes(manual)
                    job = project.begin({**old.cfg, "run": str(old.path / "runs/3")})
                    self.assertEqual((job.work / name).read_bytes(), manual)
                    if replacement is None:
                        live.unlink()
                    else:
                        live.write_bytes(replacement)
                    with self.assertRaises(DubError):
                        job.ensure_current()
                    for _ in range(2):
                        project.recover(job.path)
                        self.assertEqual((job.run / ("previous-" + name)).read_bytes(), manual)
                        self.assertEqual(live.read_bytes() if live.exists() else None, replacement)
                        self.assertEqual(project.latest(job.path).run.name, "1")

    def test_failed_attempt_does_not_replace_an_occupied_recovery_slot(self):
        old = self.project()
        project.recover(old.path)
        job = project.begin({**old.cfg, "run": str(old.path / "runs/3")})
        (job.path / "zh.srt").unlink()
        backup = job.run / "previous-zh.srt"
        backup.write_bytes(b"unrelated")
        with self.assertRaises(DubError):
            project.recover(job.path)
        self.assertEqual(backup.read_bytes(), b"unrelated")
        self.assertTrue((job.work / "zh.srt").exists())

    def test_displaced_copies_are_preflighted_and_preservation_can_restart(self):
        old = self.project()
        project.recover(old.path)
        job = project.begin({**old.cfg, "run": str(old.path / "runs/3")})
        originals = {name: (job.path / name).read_bytes() for name in ("en.srt", "zh.srt")}
        for name in originals:
            (job.path / name).unlink()
        job.zh.write_bytes(b"partial")
        before = snapshot(job.path)
        with self.assertRaises(DubError):
            project.recover(job.path)
        self.assertEqual(snapshot(job.path), before)
        job.zh.write_bytes(originals["zh.srt"])
        move = project.move_new

        def stop_after_first(source, target):
            move(source, target)
            raise SystemExit

        with patch.object(project, "move_new", stop_after_first), self.assertRaises(SystemExit):
            project.recover(job.path)
        project.recover(job.path)
        self.assertEqual(
            {name: (job.run / ("previous-" + name)).read_bytes() for name in originals}, originals
        )

    def test_a_change_during_final_source_read_cannot_advance_an_invalid_set(self):
        from lecturedub_zh import common

        for name in ("dubbed.mp4", "en.srt", ".cache/mandarin.wav", "review.json"):
            with self.subTest(name=name):
                job = self.project()
                changed = False

                def write_during_read(path):
                    nonlocal changed
                    if path == job.source:
                        target = job.path / name
                        try:
                            target.write_bytes(b"other")
                            changed = True
                        except PermissionError:
                            pass  # Windows may prevent the write at the filesystem.
                    return sha(path)

                with patch.object(common, "sha", write_during_read):
                    try:
                        project.commit(job, job.controller_metrics)
                    except DubError:
                        self.assertTrue(changed)
                self.assertEqual(read(job.path / "job.json")["current"], "1" if changed else "2")
                if changed:
                    self.assertTrue((job.work / ("old-" + Path(name).name)).is_file())

    def test_an_audio_track_switch_cannot_inherit_the_old_working_copy(self):
        job = self.project()
        project.recover(job.path)
        path = job.path / "job.json"
        # An existing source fingerprint covers the whole container, not one track.
        record = read(path)
        record.pop("state_digest", None)
        record["media"]["audio"] = 1
        write(path, record)
        before = snapshot(job.path)
        with self.assertRaisesRegex(DubError, "音轨"):
            project.begin(
                {**job.cfg, "media": dict(job.info, audio=2), "run": str(job.path / "runs/3")}
            )
        self.assertEqual(snapshot(job.path), before)

    def test_missing_staged_movie_never_certifies_old_movie(self):
        job = self.project()
        old = job.mp4.read_bytes()
        (job.work / "dubbed.mp4").unlink()
        with self.assertRaises(DubError):
            project.commit(job, job.controller_metrics)
        self.assertEqual(read(job.path / "job.json")["current"], "1")
        self.assertEqual(job.mp4.read_bytes(), old)

    def test_commit_checks_staged_media_against_approved_file_set(self):
        from lecturedub_zh import studio

        job = self.project()
        original = job.mp4.read_bytes()
        movie = job.work / "dubbed.mp4"
        # Replace both the media and its matching local cache record. The
        # completed worker still approved the original bytes.
        movie.write_bytes(b"another version")
        write(job.work / ".cache/mux.json", dict(file=record(movie)))
        with self.assertRaisesRegex(DubError, "mux 阶段成果"):
            project.commit(job, job.controller_metrics)
        doc = studio.dispatch(dict(op="open", output=str(job.path)))
        self.assertEqual(doc["edition"], "1")
        self.assertEqual(doc["stage"], "mux")
        self.assertEqual(job.mp4.read_bytes(), original)

    def test_controller_evidence_is_not_optional_at_commit(self):
        job = self.project()
        old = job.mp4.read_bytes()
        with self.assertRaises(DubError):
            project.commit(job, None)
        with self.assertRaises(DubError):
            project.commit(job, {**job.controller_metrics, "stages": []})
        write(job.run / "selected.json", [{"index": 1}])
        with self.assertRaises(DubError):
            project.commit(job, job.controller_metrics)
        self.assertEqual(read(job.path / "job.json")["current"], "1")
        self.assertEqual(job.mp4.read_bytes(), old)

    def test_staged_files_and_stage_receipts_are_mandatory(self):
        for name in project.FILES:
            for change in ("remove", "replace"):
                with self.subTest(name=name, change=change):
                    job = self.project(stop="align" if name.endswith(".mkv") else None)
                    path = job.work / name
                    if change == "remove":
                        path.unlink()
                    else:
                        path.write_bytes(b"!" * path.stat().st_size)
                    with self.assertRaises(DubError):
                        project.commit(job, job.controller_metrics)
                    self.assertEqual(read(job.path / "job.json")["current"], "1")
        for name in ("asr", "translate", "align", "mux", "metrics", "config", "review"):
            with self.subTest(receipt=name):
                job = self.project()
                (job.run / (name + ".json")).write_bytes(b"{")
                with self.assertRaises(DubError):
                    project.commit(job, job.controller_metrics)

    def test_reuse_requires_real_content_and_cannot_substitute_for_staging(self):
        job = self.project(reuse=True)
        project.commit(job, job.controller_metrics)
        with project.locked(job.path):
            self.assertEqual(project.latest(job.path).run.name, "2")
        for name in ("dubbed.mp4", ".cache/mandarin.wav"):
            with self.subTest(name=name):
                job = self.project(reuse=True)
                path = job.path / name
                stat = path.stat()
                path.write_bytes(b"!" * stat.st_size)
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                with self.assertRaises(DubError):
                    project.commit(job, job.controller_metrics)
            with self.subTest(substitute=name):
                job = self.project()
                tag = ".cache/mux.json" if name == "dubbed.mp4" else ".cache/alignment.json"
                for n in (name, tag):
                    (job.work / n).unlink()
                with self.assertRaises(DubError):
                    project.commit(job, job.controller_metrics)

    def switched(self, stop=None):
        job = self.project(stop=stop)
        replace = os.replace

        def crash(source, target):
            if Path(target) == job.path / "job.json" and read(source)["current"] == job.run.name:
                raise SystemExit
            replace(source, target)

        with patch("os.replace", crash), self.assertRaises(SystemExit):
            project.commit(job, job.controller_metrics)
        return job

    def test_first_switch_with_no_backups_still_requires_the_journal(self):
        for cut in ("en.srt", "zh.srt", "review.html", "committed"):
            with self.subTest(cut=cut):
                folder = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
                job = edition(folder, 1)
                move = project.move_new

                def interrupt(source, target):
                    move(source, target)
                    if target == folder / cut:
                        raise SystemExit

                if cut == "committed":
                    project.commit(job, job.controller_metrics)
                else:
                    with (
                        patch.object(project, "move_new", interrupt),
                        self.assertRaises(SystemExit),
                    ):
                        project.commit(job, job.controller_metrics)
                self.assertFalse(list(job.work.glob("old-*")))
                journal = job.work / "rollback.json"
                plan = journal.read_bytes()
                journal.unlink()
                before = snapshot(folder)
                with self.assertRaises(DubError):
                    project.recover(folder)
                self.assertEqual(snapshot(folder), before)
                journal.write_bytes(plan)
                for _ in range(2):
                    project.recover(folder)
                    active = cut == "committed"
                    self.assertEqual(read(folder / "job.json")["current"], "1" if active else None)
                    self.assertEqual(job.mp4.is_file(), active)
                    self.assertEqual((folder / "zh.srt").is_file(), active)
                    self.assertFalse(job.work.exists())

    def test_lost_pending_directory_during_publication_requires_intervention(self):
        job = self.switched()
        job.work.rename(job.run / "detached")
        before = snapshot(job.path)
        with self.assertRaises(DubError), project.locked(job.path):
            self.fail("opened a mixed project")
        self.assertEqual(snapshot(job.path), before)
        (job.run / "detached").rename(job.work)
        project.recover(job.path)
        self.assertEqual(job.mp4.read_bytes(), b"1-dubbed.mp4")

    def test_internally_consistent_replacement_plan_still_needs_original_intent(self):
        job = self.switched()
        plan = job.work / "rollback.json"
        changed = read(plan)
        backup = job.work / "old-dubbed.mp4"
        backup.write_bytes(b"an unrelated backup")
        changed["originals"]["dubbed.mp4"] = sha(backup)
        changed["digest"] = digest(
            job.run.name, changed["files"], changed["originals"], changed["retained"]
        )
        write(plan, changed)
        before = snapshot(job.path)
        with self.assertRaises(DubError):
            project.recover(job.path)
        self.assertEqual(snapshot(job.path), before)

    def test_every_backup_verified_before_first_recovery_move(self):
        for name in project.FILES:
            with self.subTest(name=name):
                job = self.switched("align" if name.endswith(".mkv") else None)
                backup = job.work / ("old-" + Path(name).name)
                if not backup.exists():
                    # This file was unchanged or absent. An extra backup is also ambiguous.
                    backup.write_bytes(b"unknown")
                else:
                    backup.write_bytes(b"!" * backup.stat().st_size)
                before = snapshot(job.path)
                with self.assertRaises(DubError):
                    project.recover(job.path)
                self.assertEqual(snapshot(job.path), before)

    def test_missing_rollback_or_wrong_candidate_does_not_discard_other_files(self):
        for name in ("rollback.json", "dubbed.mp4", ".cache/mandarin.wav", "review.json"):
            with self.subTest(name=name):
                job = self.switched()
                if name == "rollback.json":
                    (job.work / name).unlink()
                else:
                    (job.path / name).write_bytes(b"modified after crash")
                before = snapshot(job.path)
                with self.assertRaises(DubError):
                    project.recover(job.path)
                self.assertEqual(snapshot(job.path), before)

    def test_displaced_backup_blocks_publication_before_the_pointer_can_move(self):
        job = self.project()
        backup = job.run / "previous-zh.srt"
        live = job.path / "zh.srt"
        original = live.read_bytes()
        backup.write_bytes(b"!" * len(original))
        with self.assertRaises(DubError):
            project.commit(job, job.controller_metrics)
        self.assertEqual(read(job.path / "job.json")["current"], "1")
        project.recover(job.path)
        self.assertEqual(live.read_bytes(), original)
        self.assertEqual(backup.read_bytes(), b"!" * len(original))

    def test_cleanup_protects_the_only_previous_script(self):
        for replaced in (False, True):
            with self.subTest(replaced=replaced):
                job = self.project()
                old = {name: (job.path / name).read_bytes() for name in project.TRACKS[:2]}
                project.commit(job, job.controller_metrics)
                occupied = job.run / "previous-zh.srt"
                if replaced:
                    occupied.write_bytes(b"x" * len(old["zh.srt"]))
                    held = snapshot(job.path)
                    with self.assertRaises(DubError):
                        project.recover(job.path)
                    self.assertEqual(held, snapshot(job.path))
                    occupied.unlink()
                for _ in range(2):
                    project.recover(job.path)
                    for name, data in old.items():
                        self.assertEqual((job.run / ("previous-" + name)).read_bytes(), data)
                    self.assertEqual(project.latest(job.path).run.name, "2")

    def test_late_commit_crash_cannot_clean_evidence_without_verified_targets(self):
        for name in (
            "dubbed.mp4",
            "review.json",
            ".cache/translation.json",
            ".cache/mandarin.wav",
            "runs/2/config.json",
        ):
            with self.subTest(name=name):
                job = self.project()
                project.commit(job, job.controller_metrics)
                (job.path / name).write_bytes(b"damaged after commit")
                before = snapshot(job.path)
                with self.assertRaises(DubError):
                    project.recover(job.path)
                self.assertEqual(snapshot(job.path), before)

    def test_missing_or_shifted_pointer_is_not_an_invitation_to_scan_by_date(self):
        for field in ("current", "attempt", "proof", "completed", "origins"):
            with self.subTest(field=field):
                job = self.project()
                path = job.path / "job.json"
                identity = read(path)
                del identity[field]
                write(path, identity)
                before = snapshot(job.path)
                with self.assertRaises(DubError), project.locked(job.path):
                    project.latest(job.path)
                self.assertEqual(snapshot(job.path), before)

    def test_last_moment_input_and_journal_changes_block_commit(self):
        replace = project.move_new
        for which in (
            "source",
            "spoken.json",
            "subtitle-layout.json",
            "rollback.json",
            "runs/2/review.json",
        ):
            with self.subTest(which=which):
                job = self.project()
                old = job.mp4.read_bytes()

                def change(src, dst):
                    replace(src, dst)
                    if Path(dst) == job.path / "review.json":
                        if which == "source":
                            job.source.write_bytes(b"other source")
                        elif which == "rollback.json":
                            (job.work / which).write_bytes(b"broken")
                        else:
                            (job.path / which).write_text("[]")

                with patch.object(project, "move_new", change), self.assertRaises(DubError):
                    project.commit(job, job.controller_metrics)
                self.assertEqual(read(job.path / "job.json")["current"], "1")
                if which == "rollback.json":
                    before = snapshot(job.path)
                    with self.assertRaises(DubError):
                        project.recover(job.path)
                    self.assertEqual(snapshot(job.path), before)
                else:
                    project.recover(job.path)
                    self.assertEqual(job.mp4.read_bytes(), old)

    def test_source_replaced_while_final_hash_is_in_flight(self):
        job = self.project()

        def replace(path):
            value = sha(path)
            if path == job.source:
                other = path.with_suffix(".other")
                other.write_bytes(b"changed copy")
                os.replace(other, path)
            return value

        with patch("lecturedub_zh.common.sha", replace), self.assertRaises(DubError):
            project.commit(job, job.controller_metrics)
        self.assertEqual(read(job.path / "job.json")["current"], "1")

    def test_competing_backup_after_plan_is_not_replaced(self):
        job = self.project()
        backup = job.work / "old-dubbed.mp4"
        original = job.mp4.read_bytes()

        def create_backup(path, *args, **kwargs):
            write(path, *args, **kwargs)
            if path.name == "rollback.json":
                backup.write_bytes(b"independent copy")

        with patch.object(project, "write", create_backup), self.assertRaises(DubError):
            project.commit(job, job.controller_metrics)
        self.assertEqual(backup.read_bytes(), b"independent copy")
        self.assertEqual(job.mp4.read_bytes(), original)
        self.assertEqual(read(job.path / "job.json")["current"], "1")
        before = snapshot(job.path)
        with self.assertRaises(DubError):
            project.recover(job.path)
        self.assertEqual(snapshot(job.path), before)

    def test_recovery_handles_interrupted_noreplace_links_but_not_copies(self):
        for old in (True, False):
            with self.subTest(old_link=old):
                job = self.project()
                original = job.mp4.read_bytes()
                move = project.move_new

                def partial(source, target):
                    if source == job.mp4 if old else target == job.mp4:
                        os.link(source, target)
                        raise SystemExit
                    move(source, target)

                with patch.object(project, "move_new", partial), self.assertRaises(SystemExit):
                    project.commit(job, job.controller_metrics)
                duplicate = job.work / ("old-dubbed.mp4" if old else "dubbed.mp4")
                self.assertTrue(duplicate.samefile(job.mp4))
                duplicate.unlink()
                duplicate.write_bytes(job.mp4.read_bytes())
                before = snapshot(job.path)
                with self.assertRaises(DubError):
                    project.recover(job.path)
                self.assertEqual(snapshot(job.path), before)
                duplicate.unlink()
                os.link(job.mp4, duplicate)
                project.recover(job.path)
                project.recover(job.path)
                self.assertEqual(job.mp4.read_bytes(), original)
                self.assertEqual(project.latest(job.path).run.name, "1")

    def test_reused_bytes_changed_during_switch_cannot_be_committed(self):
        job = self.project(reuse=True)
        replace = project.move_new

        def change(source, target):
            replace(source, target)
            if Path(target) == job.path / "review.json":
                job.mp4.write_bytes(b"unrelated movie")

        with patch.object(project, "move_new", change), self.assertRaises(DubError):
            project.commit(job, job.controller_metrics)
        self.assertEqual(read(job.path / "job.json")["current"], "1")
        before = snapshot(job.path)
        with self.assertRaises(DubError):
            project.recover(job.path)
        self.assertEqual(snapshot(job.path), before)

    def test_original_altered_during_rollback_preserves_the_candidate(self):
        job = self.switched()
        replace = project.move_new

        def damaged(source, target):
            replace(source, target)
            if Path(source).name == "old-dubbed.mp4":
                Path(target).write_bytes(b"unrelated")

        with patch.object(project, "move_new", damaged), self.assertRaises(DubError):
            project.recover(job.path)
        self.assertEqual((job.work / "dubbed.mp4").read_bytes(), b"2-dubbed.mp4")
        self.assertTrue((job.work / "rollback.json").exists())

    def test_unverified_previous_run_blocks_rollback_and_preserves_backups(self):
        job = self.switched()
        (job.path / "runs/1/config.json").write_bytes(b"{}")
        before = snapshot(job.path)
        with self.assertRaises(DubError):
            project.recover(job.path)
        self.assertEqual(snapshot(job.path), before)

    def test_corrupt_plan_and_unexpected_slot_preserve_every_copy(self):
        for name in ("rollback.json", ".cache/preview.mkv", "old-unregistered"):
            with self.subTest(name=name):
                job = self.switched()
                (job.work / name).write_bytes(b"unexpected")
                before = snapshot(job.path)
                with self.assertRaises(DubError):
                    project.recover(job.path)
                self.assertEqual(snapshot(job.path), before)

    def test_failed_summary_is_repaired_without_reversing_the_commit(self):
        job = self.project()
        project.commit(job, job.controller_metrics)

        def full(path, *args, **kwargs):
            if path.name == "last-run.json":
                raise OSError("disk full")
            write(path, *args, **kwargs)

        with patch.object(project, "write", full):
            project.recover(job.path)
        with project.locked(job.path):
            self.assertEqual(project.latest(job.path).run.name, "2")
            self.assertEqual(read(job.path / "last-run.json")["run"], "2")

    def test_worker_rejects_replaced_dependency_before_consuming_it(self):
        from lecturedub_zh.common import ff

        video = self.root / "lecture.mp4"
        ff(
            "-f",
            "lavfi",
            "-i",
            "color=s=320x180:r=25:d=6",
            "-f",
            "lavfi",
            "-i",
            "sine=f=230:d=6",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            video,
        )
        for lang, text in (("en", "The sample is small."), ("zh", "样本很小。")):
            (self.root / (lang + ".srt")).write_text(srt([Cue(0, 5000, text)]), encoding="utf8")
        script = """
from lecturedub_zh import cli
from lecturedub_zh.common import write
real = cli.child
def change(stage, job, *args):
    if stage == "translate":
        write(job.cache / "separate.json", {"key":"from another source"})
    return real(stage,job,*args)
cli.child=change
raise SystemExit(cli.main())
"""
        target = self.root / "job"
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                "-c",
                script,
                str(video),
                "-o",
                str(target),
                "--english",
                str(self.root / "en.srt"),
                "--chinese",
                str(self.root / "zh.srt"),
                "--no-separate",
                "--stop-after",
                "translate",
            ],
            cwd=CODE,
            timeout=60,
            capture_output=True,
        )
        reason = child.stderr.decode("utf-8", "replace")
        self.assertEqual(child.returncode, 1, reason)
        self.assertIn("[conflict]", reason)
        self.assertIsNone(read(target / "job.json")["current"])
        self.assertEqual(read(target / "last-run.json")["error_kind"], "conflict")
        self.assertFalse((target / "zh.srt").exists())

    def test_process_death_at_each_write_switch_recovery_and_cleanup_boundary(self):
        # A real exit skips finally blocks and releases the kernel's file locks.
        for phase in ("prepare", "publish", "rollback", "cleanup"):
            for cut in range(1, 201):
                with self.subTest(phase=phase, cut=cut), TemporaryDirectory(dir=self.root) as root:
                    folder = Path(root) / "job"
                    child = subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            "import sys;sys.path.insert(0,'tests');from test_publication import interrupt;interrupt()",
                            str(folder),
                            phase,
                            str(cut),
                        ],
                        timeout=30,
                    )
                    if child.returncode not in (0, 75):
                        raise RuntimeError(f"test worker failed: {child.returncode}")
                    version = read(folder / "job.json")["current"]
                    self.assertIn(version, ("1", "2"))
                    if phase in ("prepare", "rollback"):
                        self.assertEqual(version, "1")
                    elif phase == "cleanup" or child.returncode == 0:
                        self.assertEqual(version, "2")
                    for _ in range(2):
                        with project.locked(folder):
                            self.assertEqual(project.latest(folder).run.name, version)
                            expected = read(folder / "runs" / version / "metrics.json")
                            for stage in expected["stages"]:
                                for name, checksum in stage["artifacts"].items():
                                    self.assertEqual(sha(folder / name), checksum, name)
                            identity = read(folder / "job.json")
                            last = read(folder / "last-run.json")
                            self.assertEqual(last["run"], identity["attempt"])
                            if identity["attempt"] != version:
                                self.assertEqual(last["status"], "interrupted")
                    if child.returncode == 0:
                        break
            else:
                self.fail("fault sequence never terminated")
            print(f"{phase}: {cut - 1} process exits")


def interrupt():
    import shutil

    folder, phase, cut = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    folder.mkdir()
    with project.locked(folder, create=True):
        first = edition(folder, 1)
        project.commit(first, first.controller_metrics)

    def trace(owner, operation):
        original = getattr(owner, operation)

        def step(*args, **kwargs):
            nonlocal cut
            result = original(*args, **kwargs)
            cut -= 1
            if not cut:
                os._exit(75)
            return result

        setattr(owner, operation, step)

    def observe():
        for name in ("mkdir", "fsync", "replace", "unlink", "rmdir"):
            trace(os, name)
        trace(shutil, "copyfile")
        trace(project, "move_new")

    with project.locked(folder):
        if phase == "prepare":
            observe()
        job = edition(folder, 2)
        if phase == "prepare":
            return
        if phase == "publish":
            observe()
        if phase == "rollback":
            replace = os.replace

            def crash(source, target):
                if Path(target) == folder / "job.json" and read(source)["current"] == job.run.name:
                    raise SystemExit
                replace(source, target)

            with patch("os.replace", crash):
                try:
                    project.commit(job, job.controller_metrics)
                except SystemExit:
                    pass
        else:
            project.commit(job, job.controller_metrics)
        if phase in ("rollback", "cleanup"):
            observe()
            project.recover(folder)
