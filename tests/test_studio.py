import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lecturedub_zh import studio
from lecturedub_zh.common import DubError, Job, read, record, sha, write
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
        self.job = job = Job(
            dict(
                input=str(self.root / "source.mp4"),
                sha256="source",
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
        write(run / "review.json", _draft(job))
        publish_review(job, "mux")
        write(run / "metrics.json", dict(status="complete"))
        self.doc = self.do("open")
        self.cues = [
            dict(start=50, end=2000, text="如果 x 不大于二，打开 main.cpp。"),
            dict(start=2050, end=4550, text="请看这个文件。"),
        ]

    def do(self, op, **kwargs):
        return studio.dispatch(dict(op=op, output=str(self.job.path), **kwargs))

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

    def test_export_publishes_only_verified_files_and_respects_existing_folder(self):
        target = self.root / "首次交付"
        args = dict(voice=True, revision=self.doc["revision"], destination=str(target))
        self.do("deliver", **args)
        manifest = read(target / "delivery.json")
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

    def test_paused_jobs_do_not_reuse_finished_video(self):
        job = self.job
        write(job.run / "metrics.json", dict(status="paused"))
        for stop in ("translate", "align"):
            write(job.run / "config.json", {**job.cfg, "stop_after": stop})
            self.assertEqual(self.do("open")["stage"], stop)
        (job.cache / "mandarin.wav").write_bytes(b"broken")
        self.assertEqual(self.do("open")["stage"], "edited")
        job.zh.unlink()
        self.assertEqual(self.do("open")["lines"], [])
        self.assertEqual(self.do("open")["stage"], "source")

    def test_saving_during_generation_cannot_race(self):
        with (
            studio.cli.exclusive(self.job.cache / "edit.lock"),
            self.assertRaises(DubError) as failure,
        ):
            self.do("save", track="zh", cues=self.cues, revision=self.doc["revision"])
        self.assertEqual(failure.exception.kind, "busy")
