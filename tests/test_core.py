import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lecturedub_zh.common import CODE, ROOT, DubError, Job, atomic, record, valid, write
from lecturedub_zh.subtitles import clean_english, Cue, compact, parse_srt, read_srt, sentences, srt
from lecturedub_zh.recognize import time_ranges, _decode
from lecturedub_zh.translate import _merge, _parse_group, _sentence_groups, terms_for, translate
from lecturedub_zh.synthesize import make_plan, pieces, spoken
from lecturedub_zh.quality import compare


class Subtitles(unittest.TestCase):
    def test_negation_at_an_asr_boundary(self):
        parts = "The output is not. necessarily correct for every input.".split()
        words = [dict(text=w, start=i * 330, end=i * 330 + 210) for i, w in enumerate(parts)]
        complete = " ".join(c.text for c in sentences(words, 4000))
        self.assertIn("not necessarily", complete)
        self.assertEqual(words[3]["text"], "not.")
        words[4]["text"] = "But"
        self.assertIn("not. But", " ".join(c.text for c in sentences(words, 4000)))
        words[4]["text"] = "but"
        self.assertIn("not. but", " ".join(c.text for c in sentences(words, 4000)))
        for w in words[4:]:
            w["start"] += 1050
            w["end"] += 1050
        words[4]["text"] = "necessarily"
        self.assertIn("not. necessarily", " ".join(c.text for c in sentences(words, 5000)))
        words[4]["inferred_pause"] = True
        self.assertIn("not necessarily", " ".join(c.text for c in sentences(words, 5000)))

    def test_spoken_extension_spacing(self):
        self.assertEqual(clean_english("It ends in.py ."), "It ends in .py.")
        self.assertEqual(
            clean_english("This is hello.py , or main.py ."), "This is hello.py, or main.py."
        )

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
        from types import SimpleNamespace

        model = mock.Mock()
        words = [
            SimpleNamespace(word=word, start=start, end=end)
            for word, start, end in [
                (" Hello", 0.0, 0.14),
                (",", 0.16, 0.18),
                (" world", 0.3, 0.48),
                ("!", 0.5, 0.51),
            ]
        ]
        model.transcribe.return_value = ([SimpleNamespace(text="Hello, world!", words=words)], None)
        out = _decode(model, None, 1600, 19200)
        self.assertEqual([w["text"] for w in out], ["Hello,", "world!"])
        self.assertEqual(out[-1]["end"], 610)

    def test_join_filename_and_hyphenated_words(self):
        from types import SimpleNamespace

        model = mock.Mock()
        words = [
            SimpleNamespace(word=t, start=i / 4, end=(i + 1) / 4)
            for i, t in enumerate([" built", "-in", " hello", ".py", ",", " test", " -i"])
        ]
        model.transcribe.return_value = (
            [SimpleNamespace(text="built-in hello.py, test -i", words=words)],
            None,
        )
        rows = _decode(model, None, 0, 32000)
        self.assertEqual([row["text"] for row in rows], ["built-in", "hello.py,", "test", "-i"])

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

    def test_keep_numeric_atoms_and_ranges_together_across_pressure_for_a_break(self):
        for fragment, atom in (
            ("3 ,000", "3,000"),
            ("7 .025", "7.025"),
            ("2 ,500 ,000", "2,500,000"),
            ("between 0 and 1", "between 0 and 1"),
            ("from 3 to 5", "from 3 to 5"),
            ("between 10 and 90", "between 10 and 90"),
        ):
            text = f"Let us look in more detail at the examples with values {fragment} before we consider all the other cases that are possible here."
            words = [
                dict(text=v, start=450 * i, end=450 * i + 415) for i, v in enumerate(text.split())
            ]
            raw = [w.copy() for w in words]
            with self.subTest(fragment=fragment):
                parts = sentences(words, 14000)
                self.assertTrue(any(atom in c.text for c in parts))
                self.assertEqual(" ".join(c.text for c in parts), text.replace(fragment, atom))
                self.assertTrue(all(a.end <= b.start for a, b in zip(parts, parts[1:])))
                self.assertEqual(raw, words)

    def test_windows(self):
        import numpy as np

        x = np.full(16000 * 110, 0.1, np.float32)
        x[16000 * 34 : 16000 * 35] = 0
        spans = list(time_ranges(x, seconds=35))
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
                glossary={},
            )
        )
        write(self.job.cache / "reference.json", {"file": {"sha256": "fixture"}})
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
        self.job.cfg["engine_device"] = "cpu"
        cpu = make_plan(self.job)
        self.assertTrue(all(a["key"] != b["key"] for a, b in zip(cpu, original, strict=True)))
        self.job.cfg["engine_device"] = "cuda"
        self.assertEqual(make_plan(self.job), original)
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
        write(self.job.cache / "reference.json", {"file": {"sha256": "new-voice"}})
        self.assertNotEqual(edited[0]["key"], make_plan(self.job)[0]["key"])

    def test_translate_resume(self):
        self.job.zh.unlink()
        en = [Cue(0, 3000, "One."), Cue(3000, 6000, "Two."), Cue(6000, 9000, "Three.")]
        self.job.en.write_text(srt(en))

        def fake(engine, text, terms, suggestion, seconds, *, pace, context):
            if text == "Two." and fail:
                raise RuntimeError("deliberate interrupt")
            from lecturedub_zh.translate import _grade

            return _grade(text, text + "译文", seconds, pace)

        with (
            mock.patch(
                "lecturedub_zh.translate.Translator",
                return_value=mock.Mock(calls=0, scored=0, generate=mock.Mock(return_value="")),
            ),
            mock.patch("lecturedub_zh.translate._infer", side_effect=fake),
            mock.patch("lecturedub_zh.translate._group_candidate", return_value=None) as group,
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
            # Previous calls contextualize single statements. Count the
            # requests made specifically by the following regroup.
            self.assertTrue(all(call.kwargs["context"] for call in group.call_args_list))
            group.reset_mock()
            en[1] = Cue(3100, 5800, "Two,")
            self.job.en.write_text(srt(en))
            # The new comma joins the second and third clauses into one request.
            self.assertEqual(translate(self.job)["generated"], 2)
            group.assert_called_once()
            self.assertEqual(group.call_args.args[1], en[1:])
            self.assertEqual(read_srt(self.job.zh, 10000)[0].text, "第一条手改")
            self.assertEqual(read_srt(self.job.zh, 10000)[1].end, 5800)
            self.assertEqual(read_srt(self.job.zh, 10000)[2].text, "Four.译文")

    def test_worker_inherits_read_only_imports(self):
        import os

        # -B on a controller does not automatically apply to a new interpreter.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "local_probe.py").write_text("loaded = True")
            env = dict(os.environ, LECTUREDUB_ZH_HOME=tmp)
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            env.pop("PYTHONPYCACHEPREFIX", None)
            code = """
import subprocess, sys
from lecturedub_zh.offline import local_environment
local_environment()
subprocess.run([sys.executable, "-c", "import local_probe; assert local_probe.loaded"],
               cwd=sys.argv[1], check=True)
"""
            subprocess.run(
                [sys.executable, "-B", "-c", code, tmp], cwd=CODE, env=env, check=True, timeout=20
            )
            self.assertFalse((folder / "__pycache__").exists())

    def test_offline_grandchild_without_project_imports(self):
        # A third-party helper can start another ordinary interpreter. This test
        # never opens a connection, even if the policy is missing.
        probe = """
import socket
for kind in (socket.AF_INET, socket.AF_INET6):
    try:
        s = socket.socket(kind, socket.SOCK_STREAM)
    except PermissionError:
        continue
    s.close()
    raise RuntimeError("unguarded socket")
"""
        child = f"import sys,subprocess;subprocess.check_call([sys.executable,'-s','-c',{probe!r}])"
        parent = (
            "from lecturedub_zh.offline import deny_ip;deny_ip();import sys,subprocess;"
            f"subprocess.check_call([sys.executable,'-s','-c',{child!r}])"
        )
        subprocess.run([sys.executable, "-c", parent], cwd=CODE, check=True, timeout=20)

    def test_offline_inheritance(self):
        code = (
            "from lecturedub_zh.offline import deny_ip; deny_ip(); import subprocess,sys; "
            "subprocess.check_call([sys.executable, '-c', "
            "'from lecturedub_zh.offline import verify_offline; verify_offline()'])"
        )
        subprocess.run([sys.executable, "-c", code], cwd=CODE, check=True)


if __name__ == "__main__":
    unittest.main()


class PauseTiming(unittest.TestCase):
    def test_short_break_inside_a_word_needs_speech_after_it(self):
        import numpy as np
        from lecturedub_zh.recognize import _recover_pauses

        audio = np.full(16 * 3000, 0.1, dtype="float32")
        audio[16 * 1090 : 16 * 1480] = 0
        audio[16 * 1310] = 0.6
        audio[16 * 2450 :] = 0
        words = [
            dict(text="Ready.", start=0, end=1000),
            dict(text="Begin", start=1000, end=1980),
            dict(text="now.", start=1980, end=3000),
        ]
        _recover_pauses(audio, words)
        self.assertTrue(1090 <= words[0]["end"] <= 1160)
        self.assertTrue(1400 <= words[1]["start"] <= 1480)
        self.assertEqual(words[1]["end"], 1980)
        self.assertEqual(words[2], dict(text="now.", start=1980, end=3000))
        self.assertTrue(words[1]["inferred_pause"])
        self.assertEqual([w["text"] for w in words], ["Ready.", "Begin", "now."])

    def test_quiet_onset_requires_more_than_a_transient_on_either_side(self):
        import numpy as np
        from lecturedub_zh.recognize import _recover_pauses

        for start, end, click in [(630, 1030, 1010), (1390, 1860, 1390)]:
            with self.subTest(start=start):
                audio = np.full(16 * 2000, 0.1, dtype="float32")
                audio[16 * 1030 : 16 * 1390] = 0
                audio[16 * start : 16 * end] = 0
                audio[16 * click : 16 * (click + 20)] = 0.3
                words = [
                    dict(text="Any", start=0, end=1000),
                    dict(text="questions?", start=1000, end=1800),
                ]
                previous = [w.copy() for w in words]
                _recover_pauses(audio, words)
                self.assertEqual(words, previous)

    def test_inferred_break_is_weaker_than_an_explicit_interval(self):
        from lecturedub_zh.subtitles import sentences

        text = "Keep this number somewhere between 12 and 15 per second."
        words = []
        t = 0
        for token in text.split():
            if token == "and":
                t += 590
            words.append(dict(text=token, start=t, end=t + 620))
            t += 620
        self.assertEqual(len(sentences(words, t)), 2)
        words[6]["inferred_pause"] = True
        self.assertEqual([v.text for v in sentences(words, t)], [text])

    def test_trim_token_pause(self):
        import numpy as np
        from lecturedub_zh.recognize import trim_word_pauses

        sr = 16000
        speech = np.zeros(sr * 12, dtype="float32")
        speech[: int(sr * 1.42)] = 0.12
        speech[4 * sr : 4 * sr + 80] = 0.6
        speech[11 * sr :] = 0.07
        words = [
            dict(text="Click", start=0, end=520),
            dict(text="here", start=520, end=980),
            dict(text="instead.", start=980, end=11000),
            dict(text="Proceed.", start=11000, end=12000),
        ]
        trim_word_pauses(speech, words)
        self.assertTrue(1420 <= words[2]["end"] <= 1510)
        self.assertEqual(words[3]["end"], 12000)
        self.assertEqual([w["start"] for w in words], [0, 520, 980, 11000])
        result = sentences(words, 12000)
        self.assertEqual([c.text for c in result], ["Click here instead.", "Proceed."])
        self.assertLess(result[0].end, 1650)

    def test_quiet_audio_does_not_invent_a_boundary(self):
        import numpy as np
        from lecturedub_zh.recognize import trim_word_pauses

        for amplitude in (0.0, 0.01, 0.3):
            words = [dict(text="Example.", start=0, end=1300)]
            trim_word_pauses(np.full(20800, amplitude, dtype="float32"), words)
            self.assertEqual(words[0]["end"], 1300)
