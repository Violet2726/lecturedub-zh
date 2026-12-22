import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from localdub.common import ROOT, DubError, Job, atomic, record, valid, write
from localdub.subtitles import Cue, compact, parse_srt, read_srt, sentences, srt
from localdub.recognize import time_ranges, tokens_to_words
from localdub.translate import _merge, _parse_group, _sentence_groups, terms_for, translate
from localdub.synthesize import make_plan, pieces, spoken
from localdub.quality import compare


class Subtitles(unittest.TestCase):
    def test_unicode_and_hour(self):
        rows = [Cue(500, 700, "编程。"), Cue(360000000, 360000200, "hello 你好")]
        self.assertEqual(parse_srt("\ufeff" + srt(rows).replace("\n", "\r\n"), 999999999), rows)
        self.assertEqual(compact("<i>上\n下</i> test  two"), "上下 test two")

    def test_bad_edits(self):
        for data in [
            "",
            "1\n00:00:00,000 --> 00:00:00,120\n",
            "1\n00:00:00,100 --> 00:00:00,090\n错",
            "1\n00:00:01,000 --> 00:00:02,000\n超长",
            srt([Cue(0, 500, "甲"), Cue(490, 710, "乙")]),
            "0\n00:00:00,000 --> 00:00:00,400\n甲\n2\n00:00:00,500 --> 00:00:00,800\n乙",
        ]:
            with self.subTest(data=data), self.assertRaises(DubError):
                parse_srt(data, 1000)

    def test_words(self):
        out = tokens_to_words(
            [" Hello", ",", " wor", "ld", "!"],
            [0.0, 0.16, 0.3, 0.41, 0.5],
            [0.14, 0.18, 0.4, 0.48, 0.51],
            100,
            1200,
        )
        self.assertEqual([w["text"] for w in out], ["Hello,", "world!"])
        self.assertEqual(out[-1]["end"], 610)

    def test_group_no_drop_or_overlap(self):
        words = []
        text = "I like this. And we should not skip a thing, even if it takes a very long time. "
        for i, word in enumerate((text * 6).split()):
            start = 100 + i * 310 + 2200 * (i >= 19)
            words.append(dict(text=word, start=start, end=start + 270))
        rows = sentences(words, 60000)
        self.assertEqual(" ".join(x.text for x in rows), (text * 6).strip())
        self.assertTrue(all(a.end <= b.start for a, b in zip(rows, rows[1:])))
        self.assertTrue(all(x.length < 9450 for x in rows))
        self.assertTrue(any(b.start - a.end > 1500 for a, b in zip(rows, rows[1:])))

    def test_windows(self):
        import numpy as np

        x = np.full(16000 * 95, 0.1, np.float32)
        x[16000 * 34 : 16000 * 35] = 0
        spans = list(time_ranges(x))
        self.assertEqual(spans[0][0], 0)
        self.assertTrue(34 < spans[0][1] / 16000 < 35)
        self.assertEqual(spans[-1][1], len(x))
        self.assertTrue(all(a[1] == b[0] for a, b in zip(spans, spans[1:])))


class Text(unittest.TestCase):
    def test_punctuation_and_qc(self):
        self.assertFalse(compare("你好，大家好。", "你好大家好")["suspect"])
        self.assertTrue(compare("这是我此行最重视的一件事。", "这是我的事。")["suspect"])
        self.assertFalse(compare("上课", "尚客")["suspect"])
        self.assertTrue(compare("有声音", "")["suspect"])
        self.assertIn("点", spoken("输入 hello.py。"))
        text = "我们今天来试试，能不能完整地读完所有的文字。" * 7
        self.assertEqual("".join(pieces(text)), text)

    def test_cross_clause_translation(self):
        grouped = [
            Cue(100, 1800, "I am glad"),
            Cue(1800, 3500, "that you came."),
            Cue(3600, 4200, "Really?"),
        ]
        self.assertEqual(list(_sentence_groups(grouped)), [[0, 1], [2]])
        self.assertEqual(
            _parse_group("<s1>很高兴</s1>\n<s2>你来了。</s2>", 2), ["很高兴", "你来了。"]
        )
        for value in (
            "<s1>高兴</s1>",
            "<s2>高兴</s2><s1>你来了</s1>",
            "<s1>高兴</s1><s2></s2>",
            "注释<s1>高兴</s1><s2>欢迎</s2>",
        ):
            self.assertIsNone(_parse_group(value, 2))

    def test_terms_and_merge(self):
        self.assertEqual(
            terms_for("The AI task remains.", {"ai": "人工智能", "main": "主函数"}),
            {"ai": "人工智能"},
        )
        a = [Cue(0, 500, "一"), Cue(500, 1000, "二")]
        b = [Cue(0, 500, "手改"), a[1]]
        c = [Cue(0, 450, "新一"), Cue(450, 1000, "新二")]
        rows, count = _merge(a, b, c, a, b)
        self.assertEqual((count, rows[0].text, rows[0].end), (1, "手改", 450))
        with self.assertRaises(DubError):
            _merge(a, b, c[:1], a, b)


class Reuse(unittest.TestCase):
    def setUp(self):
        (ROOT / "work" / "tmp").mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "work" / "tmp")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.job = Job(
            dict(
                input="fixture",
                output=str(self.path),
                run=str(self.path),
                media={"duration": 10000},
                voice="xvector",
                glossary={},
            )
        )
        write(self.job.cache / "reference.json", {"file": {"sha256": "fixture"}, "text": "prompt"})
        self.rows = [
            Cue(0, 3000, "今天阳光明媚。"),
            Cue(3000, 6000, "我们一起走吧。"),
            Cue(6000, 9000, "一会儿见。"),
        ]
        self.job.zh.write_text(srt(self.rows))

    def test_atomic(self):
        p = self.path / "x"
        p.write_text("original")
        before = record(p)
        with self.assertRaises(RuntimeError), atomic(p) as tmp:
            tmp.write_text("unfinished")
            raise RuntimeError("interrupted")
        self.assertTrue(valid(p, before))
        p.write_text("replaced")
        self.assertFalse(valid(p, before))

    def test_edit_and_retime(self):
        original = make_plan(self.job)
        self.rows[1] = Cue(3200, 5900, "我们一起走吧。")
        self.job.zh.write_text(srt(self.rows))
        retimed = make_plan(self.job)
        self.assertEqual(original[1]["key"], retimed[1]["key"])
        self.rows[1] = Cue(3200, 5900, "我们出发吧。")
        self.job.zh.write_text(srt(self.rows))
        edited = make_plan(self.job)
        self.assertEqual(
            [v["index"] for k, v in zip(original, edited) if k["key"] != v["key"]], [2]
        )
        self.job.cfg["voice"] = "icl"
        self.assertNotEqual(edited[0]["key"], make_plan(self.job)[0]["key"])

    def test_translate_resume(self):
        self.job.zh.unlink()
        en = [Cue(0, 3000, "One."), Cue(3000, 6000, "Two."), Cue(6000, 9000, "Three.")]
        self.job.en.write_text(srt(en))

        def fake(engine, text, terms, context, seconds):
            if text == "Two." and fail:
                raise RuntimeError("deliberate interrupt")
            return {"text": text + "译文", "notes": []}

        with (
            mock.patch("localdub.translate._engine", return_value=object()),
            mock.patch("localdub.translate._infer", side_effect=fake),
        ):
            fail = True
            with self.assertRaises(RuntimeError):
                translate(self.job)
            self.assertFalse(self.job.zh.exists())
            fail = False
            self.assertEqual(translate(self.job)["generated"], 2)
            self.job.zh.write_text(self.job.zh.read_text().replace("One.译文", "第一条手改"))
            self.assertEqual(translate(self.job)["generated"], 0)
            en[2] = Cue(6000, 9000, "Four.")
            self.job.en.write_text(srt(en))
            self.assertEqual(translate(self.job)["generated"], 1)
            self.assertEqual(read_srt(self.job.zh, 10000)[0].text, "第一条手改")
            en[1] = Cue(3100, 5800, "Two,")
            self.job.en.write_text(srt(en))
            self.assertEqual(translate(self.job)["generated"], 1)
            self.assertEqual(read_srt(self.job.zh, 10000)[1].end, 5800)
            self.assertEqual(read_srt(self.job.zh, 10000)[2].text, "Four.译文")

    def test_offline_inheritance(self):
        code = (
            "from localdub.offline import deny_ip; deny_ip(); import subprocess,sys; "
            "subprocess.check_call([sys.executable, '-c', "
            "'from localdub.offline import verify_offline; verify_offline()'])"
        )
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


if __name__ == "__main__":
    unittest.main()
