import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lecturedub_zh import studio
from lecturedub_zh.offline import exclusive
from lecturedub_zh.common import DubError, Job, digest, read, record, sha, write
from lecturedub_zh.review import _draft, publish_review
from lecturedub_zh.subtitles import Cue, srt


class Studio(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        folder = self.root / "课程 & test"
        run = folder / "runs" / "20261201"
        run.mkdir(parents=True)
        source = self.root / "source.mp4"
        source.write_bytes(b"original video")
        self.job = job = Job(
            dict(
                input=str(source),
                sha256=sha(source),
                run=str(run),
                output=str(folder),
                media=dict(duration=6000),
                glossary={},
                readings={},
            )
        )
        write(folder / "job.json", job.cfg)
        write(run / "config.json", job.cfg)
        job.en.write_text(
            srt([Cue(0, 1000, "If x <= 2,"), Cue(1000, 4500, "open main.cpp.")]), encoding="utf8"
        )
        job.zh.write_text(
            srt(
                [Cue(0, 2000, "如果 x 大于二，打开 main.cpp。"), Cue(2000, 4500, "请看这个文件。")]
            ),
            encoding="utf8",
        )
        write(run / "asr.json", dict(english_sha256=sha(job.en)))
        write(run / "translate.json", dict(chinese_sha256=sha(job.zh)))
        job.mp4.write_bytes(b"completed edition")
        timeline = job.cache / "mandarin.wav"
        timeline.write_bytes(b"voice only")
        write(job.cache / "alignment.json", dict(file=record(timeline)))
        write(job.cache / "mux.json", dict(file=record(job.mp4)))
        report = _draft(job)
        write(run / "review.json", report)
        preview = job.cache / "preview.mkv"
        preview.write_bytes(b"source picture and voice")
        file = record(preview)
        write(run / "align.json", dict(preview=file, proof=digest(report, record(timeline), file)))
        publish_review(job, "mux")
        write(run / "metrics.json", dict(status="complete"))
        self.doc = self.do("open")
        self.cues = [
            dict(start=50, end=2000, text="如果 x 不大于二，打开 main.cpp。"),
            dict(start=2050, end=4550, text="请看这个文件。"),
        ]

    def do(self, op, **kwargs):
        return studio.dispatch(dict(op=op, output=str(self.job.path), **kwargs))

    def test_origin_from_another_edition_cannot_classify_edits_or_target_a_review(self):
        from lecturedub_zh.subtitles import read_srt

        job = self.job
        source = [cue.json() for cue in read_srt(job.en, job.duration)]
        target = [cue.json() for cue in read_srt(job.zh, job.duration)]
        approved = dict(en=source, imported=target, digest=digest(None, source, target))
        write(job.translation, approved)
        proof = {".cache/translation.json": sha(job.translation)}
        write(job.run / "translate.json", dict(chinese_sha256=sha(job.zh), artifacts=proof))
        self.assertFalse(any(row["manual"] for row in self.do("open")["lines"]))
        unchanged = job.zh.read_bytes()
        other = self.cues
        for state in (
            dict(en=source, imported=other, digest=digest(None, source, other)),
            {},
            None,
        ):
            if state is None:
                job.translation.unlink()
            else:
                write(job.translation, state)
            doc = self.do("open")
            self.assertEqual(doc["stage"], "mux")
            self.assertFalse(any(row["manual"] for row in doc["lines"]))
            self.assertIn("来源", doc["warning"])
            self.assertEqual(job.zh.read_bytes(), unchanged)
        write(job.translation, approved)
        saved = self.do("save", track="zh", cues=self.cues, revision=doc["revision"])
        self.assertTrue(all(row["manual"] for row in saved["lines"]))
        self.assertFalse(saved["warning"])

    def test_mismatched_counts_and_simultaneous_changes(self):
        doc = self.doc
        self.assertEqual(doc["stage"], "mux")
        self.assertEqual([r["sources"] for r in doc["lines"]], [[0, 1], [1]])
        self.assertEqual(doc["lines"][0]["translation_checks"][0]["level"], "conflict")
        en = self.job.en.read_bytes()
        before = self.job.zh.read_bytes()
        current = self.do("save", track="zh", cues=self.cues, revision=doc["revision"])
        self.assertNotEqual(current["revision"], doc["revision"])
        self.assertEqual(self.job.en.read_bytes(), en)
        self.assertEqual(current["stage"], "edited")
        self.assertEqual(current["lines"][0]["start"], 50)
        self.assertFalse(current["warning"])
        self.assertEqual(next((self.job.path / "edits").glob("*-zh.srt")).read_bytes(), before)
        self.assertNotIn("speed", current["lines"][0])
        with self.assertRaises(DubError) as failure:
            self.do("deliver", destination=str(self.root / "copy"), revision=current["revision"])
        self.assertEqual(failure.exception.kind, "conflict")
        before = self.job.zh.read_bytes()
        self.job.en.write_text(srt([Cue(0, 3000, "Outside change.")]), encoding="utf8")
        with self.assertRaises(DubError) as failure:
            self.do("save", track="zh", cues=self.cues, revision=current["revision"])
        self.assertEqual(failure.exception.kind, "conflict")
        self.assertEqual(self.job.zh.read_bytes(), before)
        self.assertEqual(self.do("open")["lines"][0]["english"], "Outside change.")

    def test_edit_keeps_waveform_without_rereading_source_audio(self):
        with patch.object(studio, "waveform", return_value="AQID") as waveform:
            doc = self.do("open")
            self.assertEqual(doc["waveform"], "AQID")
            edited = self.do("save", track="zh", cues=self.cues, revision=doc["revision"])
            self.assertIsNone(edited["waveform"])
            reading = self.do("spoken", revision=edited["revision"], index=1, spoken="核对读法。")
            self.assertIsNone(reading["waveform"])
            waveform.assert_called_once_with(self.job.asr_wav)
            self.assertEqual(self.do("open")["waveform"], "AQID")
            self.assertEqual(waveform.call_count, 2)

    def test_invalid_or_interrupted_edit_never_truncates(self):
        original = self.job.zh.read_bytes()
        for changes in (
            {"end": 2200},
            {"text": "   "},
            {"start": -10},
            {"text": "25\n\n2\n00:00:02,100 --> 00:00:02,500\nfake"},
        ):
            with self.subTest(changes), self.assertRaises(DubError):
                self.do(
                    "save",
                    track="zh",
                    cues=[{**self.cues[0], **changes}, self.cues[1]],
                    revision=self.doc["revision"],
                )
        with (
            patch("lecturedub_zh.common.os.replace", side_effect=OSError("disk")),
            self.assertRaises(OSError),
        ):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(self.job.zh.read_bytes(), original)

    def test_english_edits_keep_source_indices_but_invalidate_finished_audio(self):
        english = self.doc["english"]
        english[0]["text"] = "If x > 2,"
        current = self.do("save", track="en", cues=english, revision=self.doc["revision"])
        self.assertEqual(current["lines"][0]["english"], "If x > 2, open main.cpp.")
        self.assertEqual(current["stage"], "edited")
        self.assertEqual(current["lines"][1]["english"], "open main.cpp.")

    def test_same_text_and_duration_cannot_approve_a_different_recording(self):
        from lecturedub_zh.render import align
        from lecturedub_zh.synthesize import make_plan, wav
        from lecturedub_zh.common import SR
        import numpy as np
        import soundfile as sf

        job = self.job
        write(job.cache / "reference.json", {"file": {"sha256": "reference"}})
        job.cache_dir("tts")
        rows = make_plan(job)
        write(job.run / "selected.json", rows)

        def record_line(n, frequency):
            item = rows[n]
            file = wav(job, item)
            duration = item["end"] - item["start"]
            x = 0.12 * np.sin(2 * np.pi * frequency * np.arange(duration * SR // 1000) / SR)
            sf.write(file, x, SR)
            write(
                file.with_suffix(".json"),
                dict(
                    key=item["key"],
                    spoken=item["spoken"],
                    take=item["take"],
                    audio=record(file),
                    ms=duration,
                    limit=False,
                ),
            )

        def identifiers():
            align(job)
            publish_review(job, "mux")
            return [r["identity"] for r in self.do("open")["lines"]]

        record_line(0, 200)
        record_line(1, 230)
        first = identifiers()
        self.assertEqual(identifiers(), first)
        record_line(0, 260)
        second = identifiers()
        self.assertEqual(second[1], first[1])
        self.assertNotEqual(second[0], first[0])

    def test_export_publishes_only_verified_files_and_respects_existing_folder(self):
        target = self.root / "首次交付"
        args = dict(voice=True, revision=self.doc["revision"], destination=str(target))
        receipt = self.do("deliver", **args)
        manifest = read(target / "delivery.json")
        self.assertEqual(receipt, manifest)
        self.assertEqual(manifest["edition"], self.doc["edition"])
        self.assertEqual(manifest["revision"], self.doc["revision"])
        self.assertEqual(
            set(manifest["sha256"]), {"en.srt", "zh.srt", "dubbed.mp4", "mandarin.wav"}
        )
        for name, value in manifest["sha256"].items():
            self.assertEqual(sha(target / name), value)
        self.assertNotIn(str(self.root), json.dumps(manifest))
        (target / "zh.srt").write_bytes(b"personal")
        with self.assertRaises(DubError):
            self.do("deliver", **args)
        self.assertEqual((target / "zh.srt").read_bytes(), b"personal")
        self.job.mp4.write_bytes(b"corrupt")
        args["destination"] = str(self.root / "second")
        with self.assertRaises(DubError):
            self.do("deliver", **args)
        self.assertFalse(Path(args["destination"]).exists())
        self.assertEqual(self.do("open")["stage"], "edited")

    def test_self_consistent_files_from_another_run_do_not_authorize_export(self):
        job = self.job
        manifest = read(job.path / "review.json")
        write(job.run / "mux.json", dict(files=manifest["files"], review_digest=manifest["digest"]))
        self.assertEqual(self.do("open")["stage"], "mux")
        # Restore an older MP4 together with the matching review, project texts unchanged.
        job.mp4.write_bytes(b"different movie")
        manifest.pop("digest")
        manifest["files"]["dubbed.mp4"] = sha(job.mp4)
        write(job.path / "review.json", dict(manifest, digest=digest(manifest)))
        self.assertEqual(self.do("open")["stage"], "edited")
        target = self.root / "wrong-version"
        with self.assertRaises(DubError):
            self.do("deliver", revision=self.doc["revision"], destination=str(target))
        self.assertFalse(target.exists())

    def test_restoring_a_previous_report_does_not_rebind_the_approved_version(self):
        job = self.job
        report = read(job.path / "review.json")
        write(job.run / "mux.json", dict(files=report["files"], review_digest=report["digest"]))
        report.pop("digest")
        report["lines"][0]["notes"] = ["属于另一轮生成"]
        write(job.path / "review.json", dict(report, digest=digest(report)))
        self.assertEqual(self.do("open")["stage"], "edited")

    def test_run_cannot_claim_another_edition_or_a_changed_working_copy(self):
        request = dict(op="run", input=str(self.job.source), output=str(self.job.path))
        with patch.object(studio.cli, "execute", return_value=self.job.run.name):
            self.assertEqual(studio.run(request)["stage"], "mux")
            with self.assertRaises(DubError):
                studio.run({**request, "stop": "translate"})
            self.job.zh.write_text(srt([Cue(0, 2400, "其他窗口的修订。")]))
            with self.assertRaises(DubError):
                studio.run(request)
        with patch.object(studio.cli, "execute", return_value="other"), self.assertRaises(DubError):
            studio.run(request)

    def test_updated_edition_rejects_an_export_of_the_same_text(self):
        target = self.root / "same-script"
        with self.assertRaises(DubError) as blocked:
            self.do(
                "deliver",
                revision=self.doc["revision"],
                edition="superseded",
                destination=str(target),
            )
        self.assertEqual(blocked.exception.kind, "conflict")
        self.assertFalse(target.exists())

    def test_each_export_flush_failure_stops_publication(self):
        import errno
        import os
        import stat

        target = self.root / "flush"
        before = self.job.mp4.read_bytes()
        flush = os.fsync
        for cut in range(1, 6):  # The movie, both scripts, the voice and the receipt.
            remaining = cut

            def full(fd):
                nonlocal remaining
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    remaining -= 1
                    if not remaining:
                        raise OSError(errno.ENOSPC, "full")
                flush(fd)

            with self.subTest(cut=cut), patch("os.fsync", full), self.assertRaises(OSError):
                self.do(
                    "deliver", destination=str(target), revision=self.doc["revision"], voice=True
                )
            self.assertFalse(target.exists())
            self.assertEqual(self.job.mp4.read_bytes(), before)
            self.assertFalse(list(self.root.glob(".lecturedub-*")))

    def test_export_does_not_replace_a_newly_created_empty_directory(self):
        target = self.root / "occupied"
        staging = self.root / "ready"
        staging.mkdir()
        target.mkdir()
        (staging / "movie").write_bytes(b"verified")
        with self.assertRaises(DubError) as blocked:
            studio.publish_directory(staging, target)
        self.assertEqual(blocked.exception.kind, "conflict")
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual((staging / "movie").read_bytes(), b"verified")

    def test_delivery_rechecks_final_copy_and_edition(self):
        for name in ("dubbed.mp4", "zh.srt", "review.json", "runs/20261201/config.json"):
            with self.subTest(name=name):
                target = self.root / Path(name).stem
                original = (self.job.path / name).read_bytes()

                def late_change(path, data, **kwargs):
                    write(path, data, **kwargs)
                    if path.name == "delivery.json":
                        root = path.parent if name in ("dubbed.mp4", "zh.srt") else self.job.path
                        (root / name).write_bytes(b"!" * len(original))

                with patch.object(studio, "write", late_change), self.assertRaises(DubError):
                    self.do("deliver", destination=str(target), revision=self.doc["revision"])
                self.assertFalse(target.exists())
                self.assertEqual(list(self.root.glob(".lecturedub-*")), [])
                (self.job.path / name).write_bytes(original)

    def test_edit_must_recheck_revision_after_staging_flush(self):
        from lecturedub_zh import common

        other = srt([Cue(0, 4500, "另一位校对者的现场修改。")]).encode()
        old, flush = self.job.zh.read_bytes(), common.flush_file

        def racing_write(stream):
            flush(stream)
            if Path(stream.name).name.startswith(".ld-"):
                self.job.zh.write_bytes(other)

        with patch.object(common, "flush_file", racing_write), self.assertRaises(DubError):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(self.job.zh.read_bytes(), other)
        self.assertEqual([p.read_bytes() for p in (self.job.path / "edits").glob("*.srt")], [old])

    def test_changed_staged_manuscript_is_not_a_successful_save(self):
        from lecturedub_zh import common

        original, flush = self.job.zh.read_bytes(), common.flush_file

        def damaged_copy(stream):
            flush(stream)
            path = Path(stream.name)
            if path.name.startswith(".ld-"):
                path.write_bytes(b"!" * path.stat().st_size)

        with (
            patch.object(common, "flush_file", damaged_copy),
            self.assertRaises(DubError) as caught,
        ):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(self.job.zh.read_bytes(), original)
        self.assertEqual(caught.exception.kind, "conflict")

    def test_export_cannot_publish_a_copy_changed_after_its_own_readback(self):
        import os

        target = self.root / "late"
        changed = False

        def readback(path):
            nonlocal changed
            value = sha(path)
            if path.name == "zh.srt" and path.parent.name.startswith(".lecturedub-"):
                changed = True
                movie = path.parent / "dubbed.mp4"
                stat = movie.stat()
                try:
                    movie.write_bytes(b"x" * stat.st_size)
                    os.utime(movie, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                except PermissionError:
                    pass  # A Windows reader may exclude the writer instead.
            return value

        with patch.object(studio, "sha", readback):
            try:
                result = self.do("deliver", destination=str(target), revision=self.doc["revision"])
            except DubError as exc:
                self.assertEqual(exc.kind, "conflict")
                self.assertFalse(target.exists())
            else:
                self.assertEqual(sha(target / "dubbed.mp4"), result["sha256"]["dubbed.mp4"])
        self.assertTrue(changed)
        self.assertEqual(list(self.root.glob(".lecturedub-*")), [])

    def test_transactional_review_does_not_infer_missing_receipts_or_completion(self):
        from lecturedub_zh.project import proof

        job = self.job
        job.cfg["working_files"] = {"zh.srt": sha(job.zh), "en.srt": sha(job.en)}
        write(job.run / "config.json", job.cfg)
        review = read(job.path / "review.json")
        receipt = dict(files=review["files"], review_digest=review["digest"])
        for omit in (None, "files", "review_digest", "completed"):
            with self.subTest(omit=omit):
                write(job.run / "mux.json", {k: v for k, v in receipt.items() if k != omit})
                identity = dict(
                    job.cfg, current=job.run.name, completed=job.run.name, proof=proof(job.run)
                )
                if omit == "completed":
                    identity.pop("completed")
                write(job.path / "job.json", identity)
                doc = self.do("open")
                self.assertEqual(doc["stage"], "mux" if omit is None else "edited")
                if omit is not None:
                    target = self.root / omit
                    with self.assertRaises(DubError):
                        self.do("deliver", destination=str(target), revision=doc["revision"])
                    self.assertFalse(target.exists())

    def test_failed_backup_creation_never_exposes_a_partial_manuscript(self):
        import os

        live = self.job.zh
        old = live.read_bytes()

        def short_write(fd):
            os.ftruncate(fd, 4)
            raise OSError("write interrupted")

        with patch("os.fsync", short_write), self.assertRaises(OSError):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(live.read_bytes(), old)
        self.assertEqual(list((self.job.path / "edits").iterdir()), [])

    def test_corruption_during_the_last_flush_does_not_retire_the_original(self):
        from lecturedub_zh import common

        old, flush = self.job.zh.read_bytes(), common.flush_file

        def change_backup(stream):
            flush(stream)
            if Path(stream.name).parent == self.job.path:
                backup = next((self.job.path / "edits").glob("*-zh.srt"))
                backup.write_bytes(b"!" * len(old))

        with patch.object(common, "flush_file", change_backup), self.assertRaises(DubError):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(self.job.zh.read_bytes(), old)

    def test_edit_backup_flush_failure_leaves_the_original(self):
        import os
        import stat

        before = self.job.zh.read_bytes()
        sync = os.fsync
        flushed = []

        def observe(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                flushed.append(os.fstat(fd).st_size)
                if len(flushed) == 2:
                    raise OSError("disk full")
            sync(fd)

        with patch("os.fsync", observe), self.assertRaises(OSError):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(flushed[0], len(before))
        self.assertEqual(self.job.zh.read_bytes(), before)
        self.assertEqual(next((self.job.path / "edits").glob("*-zh.srt")).read_bytes(), before)

    def test_export_preflights_space_and_cancels_without_partial_delivery(self):
        from types import SimpleNamespace

        args = dict(voice=True, revision=self.doc["revision"], destination=str(self.root / "out"))
        with patch.object(studio.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
            with self.assertRaises(DubError) as insufficient:
                self.do("deliver", **args)
        self.assertEqual(insufficient.exception.kind, "disk_full")

        def stop(event, **data):
            if event == "progress":
                raise KeyboardInterrupt

        with patch.object(studio, "notify", side_effect=stop), self.assertRaises(KeyboardInterrupt):
            self.do("deliver", **args)
        self.assertFalse((self.root / "out").exists())
        self.assertEqual(list(self.root.glob(".lecturedub-*")), [])
        self.assertEqual(self.do("open")["stage"], "mux")

    def test_paused_jobs_do_not_reuse_finished_video(self):
        job = self.job
        write(job.run / "metrics.json", dict(status="paused"))
        for stop in ("translate", "align"):
            write(job.run / "config.json", {**job.cfg, "stop_after": stop})
            self.assertEqual(self.do("open")["stage"], stop)
        preview = job.cache / "preview.mkv"
        payload = preview.read_bytes()
        preview.write_bytes(b"!" * len(payload))
        self.assertEqual(self.do("open")["stage"], "edited")
        preview.write_bytes(payload)
        before = read(job.run / "review.json")
        wrong = {**before, "lines": list(reversed(before["lines"]))}
        write(job.run / "review.json", wrong)
        invalid = self.do("open")
        self.assertEqual(invalid["stage"], "edited")
        self.assertIn("预览不完整", invalid["warning"])
        self.assertEqual(invalid["lines"][0]["chinese"], before["lines"][0]["chinese"])
        write(job.run / "review.json", before)
        (job.cache / "mandarin.wav").write_bytes(b"broken")
        self.assertEqual(self.do("open")["stage"], "edited")
        job.zh.unlink()
        self.assertEqual(self.do("open")["lines"], [])
        self.assertEqual(self.do("open")["stage"], "source")

    def test_spoken_edits_only_change_one_recording_and_block_stale_delivery(self):
        from lecturedub_zh.synthesize import make_plan
        from lecturedub_zh.common import reading_fingerprint
        from lecturedub_zh.review import checked_report

        job = self.job
        write(job.cache / "reference.json", {"file": {"sha256": "ref"}})
        old = make_plan(job)
        tracks = [sha(job.en), sha(job.zh)]
        doc = self.do(
            "spoken", revision=self.doc["revision"], index=1, spoken="如果艾克斯大于二，打开文件。"
        )
        self.assertEqual(doc["stage"], "edited")
        self.assertTrue(doc["lines"][0]["custom_spoken"])
        self.assertFalse(doc["lines"][1]["custom_spoken"])
        new = make_plan(job)
        self.assertEqual(new[0]["spoken"], doc["lines"][0]["spoken"])
        self.assertNotEqual(old[0]["key"], new[0]["key"])
        self.assertEqual(old[1], new[1])
        self.assertEqual(tracks, [sha(job.en), sha(job.zh)])
        with self.assertRaises(DubError):
            checked_report(job)
        with self.assertRaises(DubError):
            job.ensure_current()
        job.cfg["spoken_sha256"] = reading_fingerprint(job.path)
        job.ensure_current()
        with self.assertRaises(DubError):
            self.do("spoken", revision=self.doc["revision"], index=1, spoken="不能覆盖。")
        doc = self.do("spoken", revision=doc["revision"], index=1, spoken="")
        self.assertFalse(doc["lines"][0]["custom_spoken"])
        self.assertEqual(make_plan(job), old)
        self.assertEqual(len(list((job.path / "edits").glob("*-spoken.json"))), 1)

    def test_reading_never_follows_a_different_caption_in_the_same_slot(self):
        doc = self.do("spoken", revision=self.doc["revision"], index=2, spoken="只给旧句的读法。")
        updated = self.do("save", revision=doc["revision"], track="zh", cues=self.cues)
        self.assertFalse(any(line["custom_spoken"] for line in updated["lines"]))
        self.assertNotIn("只给旧句", updated["lines"][1]["spoken"])

    def test_waveform_tracks_quiet_gaps_without_losing_window_boundaries(self):
        import base64
        import wave

        with wave.open(str(self.job.asr_wav), "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", ""))
            f.writeframes((b"\x00\x10" * 320 + b"\0\0" * 320) * 128 + b"\0\0")
        wave_data = base64.b64decode(studio.waveform(self.job.asr_wav))
        self.assertEqual(wave_data, bytes([255, 0]) * 128 + b"\0")
        self.job.asr_wav.write_bytes(b"invalid")
        self.assertFalse(studio.waveform(self.job.asr_wav))

    def test_saving_during_generation_cannot_race(self):
        with (
            exclusive(self.job.cache / "edit.lock"),
            self.assertRaises(DubError) as failure,
        ):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(failure.exception.kind, "busy")


class Protocol(unittest.TestCase):
    def test_invalid_pipe_messages_stop_before_dispatch(self):
        for data in (
            b"{}\n",
            b"[1,2]\n",
            b"{broken\n",
            b"\xff\n",
            b'{"protocol":"0.0.0","request":{"op":"health"}}\n',
            b'{"protocol":1,"request":{"op":"health"}}\n',
            b'{"protocol":false,"request":{"op":"health"}}\n',
            b'{"protocol":2,"request":{"op":"health"}}\n',
        ):
            with self.subTest(data=data), self.assertRaises(DubError) as blocked:
                studio.decode_request(data)
            self.assertEqual(blocked.exception.kind, "protocol")

    def test_rejects_type_confusion_and_incomplete_commands(self):
        for command in (
            dict(op="health", verify="false"),
            dict(op="run", input="a", output="b", options=dict(keep_original="false")),
            dict(op="run", input="a", output="b", options=dict(bg_db=float("inf"))),
            dict(op="run", input="a", output="b", options=dict(unknown=True)),
            dict(op="run", input="a", output="b", options=dict(audio_track=False)),
            dict(op="run", input="a", output="b", options=dict(audio_track=0)),
            dict(op="run", input="a", output="b", options=dict(audio_track=1.0)),
            dict(op="save", input="a", output="b", revision="v", track="other", cues=[]),
            dict(
                op="save",
                input="a",
                output="b",
                revision="v",
                track="en",
                cues=[dict(start=False, end=100, text="a")],
            ),
            dict(op="spoken", input="a", output="b", revision="v", index=True, spoken="a"),
            dict(op="deliver", input="a", output="b", revision="v", destination="c", voice=True),
            dict(op="open", output="b"),
            dict(op="other"),
            dict(op=[]),
        ):
            raw = json.dumps(dict(protocol=studio.PROTOCOL, request=command)).encode() + b"\n"
            with self.subTest(command=command), self.assertRaises(DubError) as blocked:
                studio.decode_request(raw)
            self.assertEqual(blocked.exception.kind, "protocol")
        raw = (
            json.dumps(
                dict(protocol=studio.PROTOCOL, request=dict(op="health", verify=False))
            ).encode()
            + b"\n"
        )
        self.assertEqual(studio.decode_request(raw), dict(op="health", verify=False))
        with patch.object(studio, "REQUEST_LIMIT", len(raw) - 1), self.assertRaises(DubError):
            studio.decode_request(raw)

    def test_explicit_audio_selection_reaches_the_controller(self):
        request = dict(op="run", input="lecture.mp4", output="job", options=dict(audio_track=2))
        raw = json.dumps(dict(protocol=studio.PROTOCOL, request=request)).encode() + b"\n"
        with (
            patch.object(studio.cli, "execute", return_value="run") as execute,
            patch.object(studio, "dispatch", return_value={"edition": "run", "stage": "mux"}),
        ):
            studio.run(studio.decode_request(raw))
        self.assertEqual(execute.call_args.args[0].audio_track, 2)

    def test_a_pipe_error_is_one_versioned_terminal_message(self):
        import subprocess
        import sys
        from lecturedub_zh.common import CODE

        result = subprocess.run(
            [sys.executable, "-B", "-m", "lecturedub_zh.studio"],
            input=b'{"protocol":2,"request":{"op":"health"}}\n',
            cwd=CODE,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 1)
        data = json.loads(result.stdout)
        self.assertEqual(
            (data["event"], data["kind"], data["protocol"]), ("error", "protocol", studio.PROTOCOL)
        )
        self.assertNotIn(b"Traceback", result.stderr)
