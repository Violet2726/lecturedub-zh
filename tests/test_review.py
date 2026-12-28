import json
import re
import tempfile
import unittest
from pathlib import Path

from lecturedub_zh.common import ROOT, Job, read, record, write, DubError
from lecturedub_zh.review import make_page, checked_report, publish_review


class ReviewPage(unittest.TestCase):
    def test_embed_as_text(self):
        (ROOT / "work/tmp").mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as name:
            folder = Path(name)
            job = Job(
                {"input": "视频 test.mp4", "run": name, "output": name, "media": {"duration": 2000}}
            )
            text = "你好 <hi> & </script>。"
            write(
                folder / "review.json",
                {
                    "lines": [
                        {
                            "start": 200,
                            "end": 1800,
                            "speech_end": 1750,
                            "english": "hello",
                            "chinese": text,
                            "spoken": "你好，n 的平方。",
                            "notes": ["核对"],
                            "qc": {"transcript": "你好。"},
                            "speed": 1.02,
                        }
                    ]
                },
            )
            make_page(job, read(folder / "review.json"), "mux")
            data = (folder / "review.html").read_text()
            self.assertNotIn("/*LECTUREDUB_ZH_", data)
            self.assertNotIn(text, data)
            self.assertIn("function buildSrt", data)
            self.assertIn('src="dubbed.mp4"', data)
            payload = re.search(r'id="payload">(.*?)</script>', data, re.S)[1]
            obj = json.loads(payload)
            self.assertEqual(obj["rows"][0]["zh"], text)
            self.assertEqual(obj["rows"][0]["spoken"], "你好，n 的平方。")
            self.assertEqual(obj["rows"][0]["heard"], "你好。")
            self.assertEqual(obj["rows"][0]["a"], 200)
            self.assertNotIn("https://", data)

    def test_ambiguous_speech_shows_the_matching_video_frame_only_on_a_draft(self):
        import base64
        from unittest.mock import patch
        from lecturedub_zh.common import ff, source_info
        from lecturedub_zh.subtitles import Cue, srt
        from lecturedub_zh.review import _draft

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            src = path / "delayed.mp4"
            ff(
                "-f",
                "lavfi",
                "-i",
                "color=red:s=320x180:r=25:d=0.8",
                "-f",
                "lavfi",
                "-i",
                "color=blue:s=320x180:r=25:d=1.2",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=48000:d=2.8",
                "-filter_complex",
                "[0:v][1:v]concat=n=2:v=1:a=0,setpts=PTS+0.8/TB[v]",
                "-map",
                "[v]",
                "-map",
                "2:a",
                "-fps_mode",
                "passthrough",
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                src,
            )
            job = Job(dict(input=str(src), output=tmp, run=tmp, media=source_info(src)))
            self.assertEqual(job.info["video_shift_us"], -800000)
            job.en.write_text(
                srt(
                    [
                        Cue(0, 600, "Look here."),
                        Cue(700, 1700, "Consider f of x squared."),
                    ]
                )
            )
            job.zh.write_text(srt([Cue(0, 600, "看这里。"), Cue(700, 1700, "注意这个函数。")]))
            report = _draft(job)
            make_page(job, report, "translate")

            def payload():
                body = (path / "review.html").read_text()
                return json.loads(re.search(r'id="payload">(.*?)</script>', body, re.S)[1])["rows"]

            first, second = payload()
            self.assertNotIn("frame", first)
            frame = base64.b64decode(second["frame"])
            # At 1.2 s relative to video the blue slide is present. Seeking on
            # the audio clock would still show the red slide.
            rgb = ff(
                "-i",
                "pipe:0",
                "-vf",
                "scale=1:1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
                data=frame,
            )
            self.assertGreater(rgb[2], 200)
            self.assertLess(rgb[0], 30)
            self.assertNotIn("frame", report["lines"][1])
            with patch("lecturedub_zh.review.ff", side_effect=AssertionError):
                make_page(job, report, "mux")
                self.assertNotIn("frame", payload()[1])

    def test_visual_evidence_has_a_bounded_cost_and_decoding_failure_keeps_text(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from lecturedub_zh.common import CommandError
        from lecturedub_zh.review import _illustrate_scope

        job = SimpleNamespace(source=Path("source.mkv"), info={"video": 1})

        def rows():
            return [
                dict(a=i * 1000, b=i * 1000 + 500, evidence=[dict(code="scope")]) for i in range(40)
            ]

        examples = rows()
        with patch("lecturedub_zh.review.ff", return_value=b"frame") as ff, patch("builtins.print"):
            _illustrate_scope(job, examples)
        self.assertEqual(ff.call_count, 16)
        self.assertEqual(sum("frame" in x for x in examples), 16)
        examples = rows()
        with (
            patch("lecturedub_zh.review.ff", side_effect=CommandError("decode")) as ff,
            patch("builtins.print") as warn,
        ):
            _illustrate_scope(job, examples)
        ff.assert_called_once()
        warn.assert_called_once()
        self.assertEqual(examples, rows())

    def test_draft_and_finished_report_share_evidence_without_stale_media(self):
        from lecturedub_zh.subtitles import Cue, srt

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            run = folder / "runs" / "test"
            run.mkdir(parents=True)
            job = Job(dict(input="lesson.mp4", run=str(run), output=tmp, media={"duration": 4000}))
            job.en.write_text(srt([Cue(200, 3200, "If x <= 2, open main.cpp.")]))
            job.zh.write_text(srt([Cue(200, 3200, "如果 x 大于二，打开 main.c。")]))
            previous = folder / "review.json"
            previous.write_text("prior")
            job.mp4.write_bytes(b"old video")

            def page():
                raw = (folder / "review.html").read_text()
                payload = re.search(r'id="payload">(.*?)</script>', raw, re.S)[1]
                return raw, json.loads(payload)

            publish_review(job, "translate")
            raw, preview = page()
            self.assertEqual(preview["stage"], "translate")
            self.assertIn('src=".cache/source.flac"', raw)
            self.assertNotIn('src="dubbed.mp4"', raw)
            self.assertIn('id="evidence"', raw)
            self.assertIn('id="start"', raw)
            self.assertEqual(previous.read_text(), "prior")
            draft = preview["rows"][0]
            self.assertIsNone(draft["speed"])
            self.assertIn("比较符号需核对", draft["flags"])
            self.assertIn("文件名需核对", draft["flags"])
            relation = next(x for x in draft["evidence"] if x["code"] == "relation")
            self.assertEqual(relation["level"], "conflict")
            self.assertNotEqual(relation["expected"], relation["observed"])

            row = dict(
                start=200,
                end=3200,
                speech_end=3180,
                english=draft["en"],
                chinese=draft["zh"],
                spoken=draft["spoken"],
                qc={},
                notes=draft["flags"],
                translation_checks=draft["evidence"],
                speed=1.18,
            )
            write(run / "review.json", dict(video_ms=4000, lines=[row]))
            publish_review(job, "align")
            raw, alignment = page()
            self.assertIn('src=".cache/mandarin.wav"', raw)
            self.assertNotIn('src="dubbed.mp4"', raw)
            self.assertEqual(alignment["stage"], "align")
            self.assertEqual(previous.read_text(), "prior")

            job.mp4.write_bytes(b"new video")
            timeline = job.cache / "mandarin.wav"
            timeline.write_bytes(b"sound")
            write(job.cache / "alignment.json", dict(file=record(timeline)))
            write(job.cache / "mux.json", dict(file=record(job.mp4)))
            publish_review(job, "mux")
            raw, finished = page()
            self.assertIn('src="dubbed.mp4"', raw)
            self.assertEqual(finished["rows"][0]["evidence"], draft["evidence"])
            self.assertEqual(checked_report(folder, timeline=True)["lines"], [row])
            job.cfg["subtitles"] = "bilingual"
            publish_review(job, "mux")
            layout = folder / "subtitle-layout.json"
            write(layout, [{"first": 1, "last": 1, "lift_pct": 5}])
            with self.assertRaisesRegex(DubError, "布局"):
                checked_report(folder)
            layout.unlink()
            for path in (job.mp4, job.zh, job.en, timeline):
                payload = path.read_bytes()
                path.write_bytes(b"x" * len(payload))
                with self.assertRaises(DubError) as caught:
                    checked_report(folder, timeline=True)
                self.assertEqual(caught.exception.kind, "conflict")
                path.write_bytes(payload)
            corrupted = read(previous)
            corrupted["lines"][0]["speech_end"] -= 500
            write(previous, corrupted)
            with self.assertRaises(DubError) as caught:
                checked_report(folder)
            self.assertEqual(caught.exception.kind, "cache")
