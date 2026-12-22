"""Manual subtitle ingestion, isolation from models and editing conflicts."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lecturedub_zh.common import DubError, Job, read
from lecturedub_zh.recognize import asr
from lecturedub_zh.subtitles import (
    Cue,
    import_subtitles,
    join_phrases,
    supplied_tracks,
    read_srt,
    srt,
)
from lecturedub_zh.translate import translate


class TranscriptTest(unittest.TestCase):
    def test_webvtt(self):
        data = """WEBVTT

NOTE not a cue
ignore

comment-id
00:00.350 --> 00:01.250 position:50%
<v Sam><c.red>Check</c> if x &lt; 5

00:01.300 --> 00:03.000
and y &gt; 0.

00:03.200 --> 00:03.900
[Music]

00:04.000 --> 00:06.050
<i>Then</i> call f(x).
"""
        cues = import_subtitles(data, 6000)
        self.assertEqual(len(cues), 3)
        self.assertEqual(
            join_phrases(cues),
            [
                Cue(350, 3000, "Check if x < 5 and y > 0."),
                Cue(4000, 6000, "Then call f(x)."),
            ],
        )

    def test_pause_and_overlap(self):
        cues = [Cue(0, 1000, "If this"), Cue(2100, 3000, "is true")]
        self.assertEqual(join_phrases(cues), cues)
        with self.assertRaisesRegex(DubError, "重叠"):
            import_subtitles(srt([cues[0], Cue(900, 2100, "is false")]), 3000)

    def test_embedded_and_sidecar_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "lecture.mkv"
            meta = {"duration": 2000, "english_stream": 2}
            data = srt([Cue(0, 2000, "One.")])
            with patch("lecturedub_zh.common.ff", return_value=data.encode()) as ff:
                self.assertEqual(supplied_tracks(p, meta, None, None)["english"][0]["text"], "One.")
                p.with_suffix(".en.srt").write_text(data.replace("One", "Two"))
                self.assertEqual(supplied_tracks(p, meta, None, None)["english"][0]["text"], "Two.")
                supplied = p.with_suffix(".edited.srt")
                supplied.write_text(data.replace("One", "Three"))
                self.assertEqual(
                    supplied_tracks(p, meta, supplied, None)["english"][0]["text"], "Three."
                )
                ff.assert_called_once()
            supplied.write_bytes(b"\xff\xf0")
            with self.assertRaises(DubError):
                supplied_tracks(p, meta, supplied, None)

    def test_edit_and_frozen_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run = base / "run"
            run.mkdir()
            source = [Cue(0, 2500, "Hello.").json()]
            cfg = dict(
                input="src",
                output=base,
                run=run,
                media={"duration": 3000},
                english=source,
                chinese=[Cue(0, 2500, "你好。").json()],
                glossary={},
            )
            job = Job(cfg)
            with (
                patch("lecturedub_zh.recognize._recognize", side_effect=AssertionError),
                patch("lecturedub_zh.translate._engine", side_effect=AssertionError),
            ):
                self.assertEqual(asr(job)["generated"], 0)
                self.assertEqual(translate(job)["generated"], 0)
                updated = [Cue(0, 2500, "Hello again.").json()]
                cfg["english"] = updated
                cfg["chinese"] = [Cue(0, 2500, "再次问好。").json()]
                asr(job)
                translate(job)
                self.assertEqual(read(job.cache / "asr.json")["original"], source)
                self.assertEqual(read_srt(job.en, job.duration)[0].text, "Hello again.")
                manual = srt([Cue(0, 2500, "大家好。")])
                job.zh.write_text(manual)
                translate(job)
                self.assertEqual(job.zh.read_text(), manual)
                cfg["chinese"] = [Cue(0, 2500, "新稿。").json()]
                with self.assertRaisesRegex(DubError, "同时被修改"):
                    translate(job)
                self.assertEqual(job.zh.read_text(), manual)
