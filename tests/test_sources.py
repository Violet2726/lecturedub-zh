"""Manual subtitle ingestion, isolation from models and editing conflicts."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lecturedub_zh.common import DubError, Job, read, record, write
from lecturedub_zh.recognize import asr
from lecturedub_zh.subtitles import (
    Cue,
    import_subtitles,
    join_phrases,
    parse_srt,
    supplied_tracks,
    read_srt,
    srt,
)
from lecturedub_zh.translate import translate


class TranscriptTest(unittest.TestCase):
    def test_distinguish_same_duration_excerpts_and_unmarked_clips(self):
        from scripts.verify import example_info

        tags = dict(title="CS50P excerpt, 32.009s")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("scripts.verify.probe", return_value={"format": {"tags": tags}}),
        ):
            job = Job(dict(input="src", output=tmp, run=tmp, media=dict(duration=600000)))
            for wrong in ("ten-minutes", "one-minute"):
                with self.assertRaisesRegex(DubError, "--example"):
                    example_info(job, wrong)
            self.assertTrue(example_info(job, "course-600")["cut_tag_matched"])
            tags.clear()
            self.assertFalse(example_info(job, "course-600")["cut_tag_matched"])
            with self.assertRaisesRegex(DubError, "--example"):
                example_info(job, "linear")

    def test_measure_the_recognizer_separately_from_the_working_script(self):
        from lecturedub_zh.common import sha
        from scripts.verify import english_evidence

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("scripts.verify.official_cues", return_value=[(0, "State is unchanged.")]),
        ):
            job = Job(dict(input="src", output=tmp, run=tmp, media=dict(duration=2500)))
            source = job.cache / "asr.json"
            script = [Cue(0, 2000, "State is unchanged.")]
            raw = [dict(text=s, start=i * 500) for i, s in enumerate("state is changed".split())]

            def save(backend, words):
                write(source, dict(backend=backend, words=words))
                write(
                    job.run / "asr.json",
                    dict(cached=True, artifacts={".cache/asr.json": sha(source)}),
                )
                return english_evidence(job, "sample", script)

            result = save("cpu", raw)
            self.assertEqual(result["english"]["edits"], 0)
            self.assertFalse(result["english"]["matches_asr_tokens"])
            self.assertEqual(result["asr_output"]["edits"], 1)
            self.assertEqual(
                result["asr_output"]["differences"],
                [
                    dict(
                        reference_cue_ms=0,
                        recognized_word_ms=1000,
                        reference="unchanged",
                        recognized="changed",
                    )
                ],
            )
            self.assertTrue(result["asr_output"]["reused"])
            self.assertEqual(result["asr_anchors"]["matched"], 1)
            imported = save("subtitles", [])
            self.assertIsNone(imported["asr_output"])
            self.assertIsNone(imported["asr_anchors"])
            write(source, dict(backend="cpu", words=raw))
            with self.assertRaisesRegex(DubError, "识别记录"):
                english_evidence(job, "sample", script)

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

    def test_disagreements_keep_cue_times_and_recognizer_times_distinct(self):
        from scripts.verify import _asr_comparison, _timed_tokens

        reference = _timed_tokens([(150, "Checked."), (450, "Only if these two conditions hold.")])
        words = [
            dict(start=80, text="Well,"),
            dict(start=250, text="checked."),
            dict(start=910, text="if"),
            dict(start=990, text="these"),
            dict(start=1090, text="both"),
            dict(start=1200, text="necessary"),
            dict(start=1400, text="conditions"),
            dict(start=1650, text="hold."),
        ]
        _, counts, anchors = _asr_comparison(reference, words)
        self.assertEqual((counts["edits"], anchors["matched"]), (4, 1))
        self.assertEqual(
            counts["differences"],
            [
                dict(reference_cue_ms=None, recognized_word_ms=80, reference="", recognized="well"),
                dict(
                    reference_cue_ms=450, recognized_word_ms=None, reference="only", recognized=""
                ),
                dict(
                    reference_cue_ms=450,
                    recognized_word_ms=1090,
                    reference="two",
                    recognized="both necessary",
                ),
            ],
        )

    def test_timed_gaps_in_course_captions_are_not_spoken_or_retimed(self):
        before = Cue(0, 900, "Run --help.")
        after = Cue(2500, 3200, "Then x--.")
        for marker in ("", "--"):
            data = srt([before, Cue(900, 2500, marker), after])
            cues = import_subtitles(data, 3200)
            self.assertEqual(cues, [before, after])
            self.assertEqual(join_phrases(cues), cues)
            self.assertEqual(parse_srt(srt(cues), 3200), cues)
            with self.assertRaises(DubError):
                parse_srt(data, 3200)  # A missing line in an editable draft is an error.
        vtt = "WEBVTT\n\n00:00.000 --> 00:02.500\n\n00:02.500 --> 00:03.200\talign:end\n[1]"
        self.assertEqual(import_subtitles(vtt, 3200), [Cue(2500, 3200, "[1]")])

    def test_external_gaps_still_require_valid_times_and_some_speech(self):
        cue = Cue(1000, 2000, "Read.")
        for marker in ("", "--", "[Music]"):
            with self.assertRaisesRegex(DubError, "没有讲话"):
                import_subtitles(srt([Cue(0, 900, marker)]), 3000)
            for start, end in [(0, 1001), (0, 0), (700, 600)]:
                with self.assertRaises(DubError):
                    import_subtitles(srt([Cue(start, end, marker), cue]), 3000)
            for start, end in [(1900, 2300), (2200, 3201)]:
                with self.assertRaises(DubError):
                    import_subtitles(srt([cue, Cue(start, end, marker)]), 3000)
        for bad in ("+", "x --&gt; y", "00:00:02,000 --> 00:00:03,000\nOops"):
            with self.assertRaises(DubError):
                import_subtitles(srt([cue, Cue(2200, 2500, bad)]), 3000)
        for bad in ("00:00:02,200 -->", "00:00:02,200 --> 00:00:02,500 -->"):
            with self.assertRaises(DubError):
                import_subtitles(srt([cue]) + "\n\n" + bad, 3000)

    def test_rebalance_a_short_tail_without_inventing_word_times(self):
        cues = [
            Cue(0, 2900, "We use all twenty-six letters,"),
            Cue(2900, 6100, "ignoring capitalization"),
            Cue(6100, 8500, "and omitting"),
            Cue(8500, 9333, "punctuation."),
        ]
        self.assertEqual(
            join_phrases(cues),
            [cues[0], Cue(2900, 9333, "ignoring capitalization and omitting punctuation.")],
        )
        # A separate utterance after a real pause keeps its own clock.
        bye = Cue(16900, 17300, "Bye!")
        self.assertEqual(join_phrases([*cues, bye])[-1], bye)

    def test_speaker_marks_separate_answers_even_beside_a_timing_diagnostic(self):
        from lecturedub_zh.subtitles import dialogue, turns

        lines = [
            "JANE SMITH: Could you",
            "give an example?",
            "STUDENT: Why?",
            "JANE SMITH: Consider",
            "the left edge.",
        ]
        cues = [Cue(i * 900, (i + 1) * 900, text) for i, text in enumerate(lines)]
        grouped = join_phrases(cues, isolated=[2])
        self.assertEqual([c.start for c in grouped], [0, 1800, 2700])
        self.assertEqual(" ".join(c.text for c in grouped), " ".join(lines))
        question = Cue(0, 2700, "AUDIENCE: What should I do?")
        self.assertEqual(turns([question, cues[3]]), {0: "AUDIENCE: ", 1: "JANE SMITH: "})
        steps = [question, Cue(2700, 4300, "STEP 1: Load the table."), question]
        self.assertNotIn(1, turns(steps * 2))
        self.assertEqual(
            [c.text for c in dialogue(grouped, turns(grouped))],
            ["Could you give an example?", "Why?", "Consider the left edge."],
        )
        technical = ["API: a common interface", "API: a second interface", ">> 2", "a >> b"]
        self.assertEqual(turns([Cue(0, 1000, t) for t in technical]), {})
        self.assertFalse(turns([Cue(0, 1000, ">> Result")]))
        marked = [Cue(0, 700, ">> Is it linear?"), Cue(700, 2000, ">> No.")]
        self.assertEqual(join_phrases(marked), marked)
        self.assertEqual(
            [c.text for c in dialogue(marked, turns(marked))], ["Is it linear?", "No."]
        )

    def test_auto_regroup_of_same_sidecar_preserves_a_working_edit_and_detects_new_conflicts(self):
        source = [Cue(0, 1400, "A question?"), Cue(1400, 3000, "STUDENT: Why?")]
        edited = [Cue(0, 3000, "A question? Why now?")]
        rows = [c.json() for c in source]
        with tempfile.TemporaryDirectory() as tmp:
            job = Job(
                dict(input="in", run=tmp, output=tmp, media=dict(duration=3000), english=rows)
            )
            job.en.write_text(srt(edited))
            old = [Cue(0, 3000, "A question? STUDENT: Why?").json()]
            write(job.asr, dict(submitted=rows, paired=False, imported=old, original=old))
            with (
                patch("lecturedub_zh.recognize.checked_audio"),
                patch("lecturedub_zh.recognize._check_track", return_value=(rows, [])) as check,
            ):
                asr(job)
                self.assertTrue(asr(job)["cached"])
                check.assert_called_once()
                job.cfg["english"] = [Cue(0, 3000, "Replaced track.").json()]
                check.return_value = job.cfg["english"], []
                with self.assertRaisesRegex(DubError, "同时被修改"):
                    asr(job)
            self.assertEqual(read_srt(job.en, 3000), edited)
            self.assertEqual(read(job.asr)["original"], old)

    def test_group_only_unpaired_english_and_preserve_original_clocks(self):
        import numpy as np
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmp:
            source = [Cue(0, 1400, "Read the code"), Cue(1400, 3000, "and run it.")]
            grouped = [Cue(0, 3000, "Read the code and run it.")]
            pair = [Cue(0, 1400, "读代码，"), Cue(1400, 3000, "然后运行它。")]
            path = Path(tmp) / "manual.srt"
            path.write_text(srt(source))
            tracks = supplied_tracks(Path(tmp) / "clip.mp4", dict(duration=3000), path, None)
            job = Job(
                dict(input="example", run=tmp, output=tmp, media=dict(duration=3000), **tracks)
            )
            sf.write(job.asr_wav, np.full(48000, 0.15, dtype="float32"), 16000)
            write(job.cache / "separate.json", {"speech16": record(job.asr_wav)})
            with patch("lecturedub_zh.recognize.speech.model", side_effect=AssertionError):
                asr(job)
                self.assertEqual(read_srt(job.en, 3000), grouped)
                state = read(job.cache / "asr.json")
                self.assertEqual(state["submitted"], [q.json() for q in source])
                self.assertEqual(state["imported"], [q.json() for q in grouped])
                job.cfg.update(english=None, chinese=[Cue(0, 3000, "读代码，然后运行它。").json()])
                self.assertTrue(asr(job)["cached"])
                self.assertEqual(read_srt(job.en, 3000), grouped)
                job.cfg.update(english=tracks["english"], chinese=[q.json() for q in pair])
                asr(job)
                job.cfg.update(english=None, chinese=None)
                self.assertTrue(asr(job)["cached"])
                self.assertEqual(read_srt(job.en, 3000), source)
                self.assertEqual(path.read_text(), srt(source))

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

    def test_new_segmentation_must_not_rebase_an_existing_manuscript(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="video", output=tmp, run=tmp, media={"duration": 5000}))
            job.asr_wav.write_bytes(b"original PCM bytes")
            write(job.cache / "separate.json", dict(speech16=record(job.asr_wav)))
            previous = [Cue(0, 1600, "Use"), Cue(1600, 4400, "three samples.")]
            write(job.asr, dict(key="other", original=[c.json() for c in previous], backend="cpu"))
            edited = [previous[0], Cue(1600, 4400, "3 samples.")]
            job.en.write_text(srt(edited), encoding="utf8")
            words = [dict(text="Use three samples.", start=0, end=4305)]
            with patch("lecturedub_zh.recognize._recognize", return_value=(words, 0)):
                asr(job)
                self.assertEqual(read_srt(job.en, 5000), edited)
                self.assertEqual(read(job.asr)["original"], [c.json() for c in previous])
                job.en.unlink()
                asr(job)
                self.assertEqual(read_srt(job.en, 5000), [Cue(0, 4400, "Use three samples.")])
                self.assertEqual(
                    read(job.asr)["original"], [Cue(0, 4400, "Use three samples.").json()]
                )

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
                patch("lecturedub_zh.translate.Translator", side_effect=AssertionError),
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


class AcousticWindows(unittest.TestCase):
    def test_activity_only_when_decoded_speech_advances_within_the_window(self):
        from types import SimpleNamespace as Obj
        from lecturedub_zh.recognize import RATE, _words

        def segments():
            for end, calls in [(1, 1), (1, 1), (4, 2), (7, 3), (8, 3)]:
                yield Obj(text="a", words=[Obj(word=" a", start=end - 1, end=end)])
                # The last two ends both clamp to the 15 s window boundary.
                self.assertEqual(activity.call_count, calls)
            yield Obj(text="", words=[])

        with patch("lecturedub_zh.recognize.activity") as activity:
            words = _words(segments(), 10 * RATE, 15 * RATE)
            self.assertEqual(activity.call_count, 3)
        self.assertEqual([w["end"] for w in words], [11000, 11000, 14000, 15000, 15000])

    def test_cover_every_sample_and_respect_long_and_short_inputs(self):
        import numpy as np
        from lecturedub_zh.recognize import _windows, RATE

        for size in [1, RATE, 29 * RATE + 15981, 30 * RATE, 75 * RATE + 37, 361 * RATE + 1]:
            x = np.zeros(size, "float32")
            spans = list(_windows(x))
            self.assertEqual((spans[0][0], spans[-1][1]), (0, len(x)))
            self.assertTrue(all(b == c for (_, b), (c, _) in zip(spans, spans[1:])))
            self.assertTrue(all(0 < b - a <= 30 * RATE for a, b in spans))
        raw = np.full(RATE * 75, 0.08, "float32")
        raw[RATE * 23 : RATE * 24] = 0
        cuts = list(_windows(raw))
        self.assertTrue(23 < cuts[0][1] / RATE < 24)

    def test_unspoken_edges_or_repetitions_cannot_pass(self):
        import numpy as np
        from types import SimpleNamespace as Obj
        from lecturedub_zh.recognize import _uncertain, RATE

        window = np.zeros(6 * RATE, dtype="float32")
        window[RATE : 5 * RATE] = 0.2
        seg = Obj(
            seek=2040,
            text="Hello, Python.",
            words=[Obj(start=21.4, end=25.4)],
            avg_logprob=-0.1,
            no_speech_prob=0.01,
            compression_ratio=1.0,
            tokens=[1, 2],
        )
        self.assertFalse(_uncertain(seg, window))
        for issue in [
            dict(avg_logprob=float("nan")),
            dict(no_speech_prob=0.61),
            dict(avg_logprob=-1.1),
            dict(compression_ratio=3.6),
            dict(tokens=[1] * 445),
            dict(words=[]),
            dict(words=[Obj(start=22.5, end=25.4)]),
            dict(words=[Obj(start=21.4, end=24.4)]),
            dict(words=[Obj(start=21.4, end=26.4)]),
            dict(words=[Obj(start=21.4, end=26.54)]),
        ]:
            self.assertTrue(_uncertain(Obj(**{**vars(seg), **issue}), window))

    def test_boundary_follows_the_acoustic_word_even_after_a_long_pause(self):
        import numpy as np
        from lecturedub_zh.recognize import _owned_words, RATE

        # One real repetition, followed by a word that Whisper spans over a pause.
        frame = np.zeros(2 * RATE, dtype="float32")
        frame[1600:4800] = 0.1
        frame[17440:19520] = 0.1
        frame[10600] = 1
        words = [
            dict(text="very", start=5100, end=5300),
            dict(text="very", start=5300, end=6220),
        ]

        def both():
            left = list(_owned_words(words, frame, 5 * RATE, 5000, 6000))
            right = list(_owned_words(words, frame, 5 * RATE, 6000, 7000))
            return left, right

        a, b = both()
        self.assertEqual(a, words[:1])
        self.assertEqual(b, [dict(text="very", start=6000, end=6220)])
        self.assertEqual(words[-1]["start"], 5300)
        frame[7200:14400] = 0.2
        a, b = both()
        self.assertEqual((len(a), len(b)), (2, 0))
        self.assertEqual(a[-1]["end"], 6000)
        frame[:] = 0
        self.assertEqual(both(), (a, b))

    def test_rescan_owns_only_its_interval_and_keeps_the_rest_in_order(self):
        import numpy as np
        from unittest.mock import Mock
        from types import SimpleNamespace as Obj
        from lecturedub_zh.recognize import _batch, RATE

        pcm = np.zeros(48 * RATE, dtype="float32")
        pcm[26 * RATE : 27 * RATE] = 0.1
        pipeline = Mock()
        window = [
            Obj(seek=0, text="No, no, no.", words=[], no_speech_prob=0.9),
            Obj(
                seek=2400,
                text="Second.",
                words=[Obj(word=" Second.", start=26, end=27)],
                no_speech_prob=0.01,
                avg_logprob=-0.1,
                compression_ratio=1,
                tokens=[2],
            ),
        ]
        pipeline.transcribe.return_value = (iter(window), None)
        decoded = [
            dict(start=22500, end=23500, text="First."),
            dict(start=26000, end=27000, text="Second."),
        ]
        with (
            patch.dict(
                "sys.modules",
                {"faster_whisper": Obj(BatchedInferencePipeline=lambda model: pipeline)},
            ),
            patch("lecturedub_zh.recognize._decode", return_value=decoded) as recovery,
        ):
            words, rescans = _batch(object(), pcm, [(0, 24 * RATE), (24 * RATE, 48 * RATE)], pcm)
        self.assertEqual(words, decoded)
        self.assertEqual(rescans, [[0, 24000]])
        self.assertEqual(recovery.call_args.args[-2:], (0, 28 * RATE))
        self.assertTrue(pipeline.transcribe.call_args.kwargs["word_timestamps"])
        self.assertTrue(pipeline.transcribe.call_args.kwargs["without_timestamps"])


class SpeechCoverage(unittest.TestCase):
    @staticmethod
    def utterance():
        return [
            dict(text=text, start=t * 200, end=(t + 1) * 200)
            for t, text in enumerate("Now we take the derivative and then divide by two.".split())
        ]

    def test_internal_voice_requires_sustained_energy(self):
        import numpy as np
        from lecturedub_zh.recognize import _gaps

        words = self.utterance()
        del words[3:8]
        signal = np.full(32000, 0.2, dtype="float32")
        signal[9600:25600] = 0.01
        signal[12000:12200] = 0.6
        self.assertFalse(list(_gaps(signal, words)))
        signal[9600:25600] = 0.1
        self.assertEqual([(i, bounds) for i, bounds, *_ in _gaps(signal, words)], [(2, [])])

    def test_collapsed_prefix_needs_a_timed_verbatim_suffix_and_both_anchors(self):
        from lecturedub_zh.recognize import _collapsed, _repair_run

        before = self.utterance()
        guesses = [dict(start=600, end=601, text=v) for v in ("SPEAKER", "2", "take")]
        raw = before[:2] + guesses + before[3:]
        self.assertEqual(list(_collapsed(raw)), [(2, 5)])
        self.assertFalse(list(_collapsed(before[:2] + guesses[:1] + before[3:])))
        self.assertFalse(list(_collapsed([dict(start=i, end=i + 1) for i in range(3)])))

        for alternative in (
            before[:2],  # decoder stopped at the preceding sentence
            before[1:],
            [*before[:2], dict(before[2], text="give"), *before[3:]],
            [*before[:2], dict(before[2], end=401), *before[3:]],
            [*before[:3], dict(before[3], text="its"), *before[4:]],
            before[:2] + guesses + before[3:],
            before[:3] + before[:3] + before[3:],
        ):
            words = list(raw)
            self.assertIsNone(_repair_run(words, 2, 5, alternative, 2000))
            self.assertEqual(words, raw)
        words = list(raw)
        self.assertEqual(_repair_run(words, 2, 5, before, 2000), 2)
        self.assertEqual(words, before)

        # Repeated tokens with real timing must stay repeated.
        repeated = [dict(w, text="zero") for w in before]
        raw = repeated[:2] + [dict(start=800, end=801, text="zero")] * 2 + repeated[4:]
        self.assertIsNone(_repair_run(list(raw), 2, 4, repeated, 2000))  # ambiguous anchors
        repeated = before[:2] + repeated[2:4] + before[4:]
        raw = before[:2] + raw[2:4] + before[4:]
        self.assertEqual(_repair_run(raw, 2, 4, repeated, 2000), 0)
        self.assertEqual(raw, repeated)

    def test_cut_does_not_license_a_new_completion_or_drop_the_last_timed_word(self):
        from lecturedub_zh.recognize import _collapsed, _repair_run

        clean = self.utterance()
        head = [*clean, dict(text="not", start=2000, end=2100)]
        last = dict(text="same", start=2100, end=2160)
        run = [dict(text="same", start=2160, end=2161)] * 3
        other = [*head, dict(last, text="unrelated"), dict(run[0], text="text")]
        raw = head + [last] + run
        words = list(raw)
        self.assertIsNone(_repair_run(words, 12, 15, other, 2500))
        self.assertEqual(words, raw)
        self.assertIsNone(_repair_run(words, 12, 15, other[:-3], 2180))
        self.assertEqual(words, raw)
        fixes = [_repair_run(words, i, j, other, 2180) for i, j in _collapsed(words)]
        self.assertEqual(fixes, [4])
        self.assertEqual(words, head)
        words = list(raw)
        self.assertEqual(_repair_run(words, 12, 15, head + [last], 2180), 3)
        self.assertEqual(words, head + [last])
        words = head + run
        self.assertEqual(_repair_run(words, 11, 14, other, 2180), 3)
        self.assertEqual(words, head)

    def test_repair_preserves_words_and_requires_time_anchors_and_speech(self):
        import numpy as np
        from lecturedub_zh.recognize import _insert_words

        complete = self.utterance()
        partial = complete[:3] + complete[7:]
        active = np.ones(200, dtype=bool)
        restored = partial.copy()
        self.assertEqual(_insert_words(restored, 2, complete, active, 0), 4)
        self.assertEqual(restored, complete)
        for bad in (
            complete[:2] + complete[3:],  # loses an existing word
            complete[1:],  # no complete left anchor
            complete + complete[-2:],  # ambiguous right anchor
            complete[:5] + complete[4:],  # overlapping timing
            [dict(w, end=w["end"] + 390) for w in complete],
            [dict(w, text="different") for w in complete],
        ):
            self.assertFalse(_insert_words(partial, 2, bad, active, 0))
        for original, replacement in (("−5", "5"), ("2.4", "24"), ("C++", "C")):
            baseline = [*partial[:2], dict(partial[2], text=original), *partial[3:]]
            alternative = [*complete[:2], dict(complete[2], text=replacement), *complete[3:]]
            self.assertFalse(_insert_words(baseline, 2, alternative, active, 0))
        active[80:100] = False
        self.assertFalse(_insert_words(partial, 2, complete, active, 0))
        self.assertEqual(partial, complete[:3] + complete[7:])

    def test_uncovered_speech_next_to_split_rechecks_only_the_truncated_side(self):
        from types import SimpleNamespace as Obj
        from unittest.mock import Mock

        import numpy as np
        from lecturedub_zh.recognize import RATE, _recover_gap

        complete = self.utterance()
        original = complete[:3] + complete[7:]
        data = np.linspace(-0.2, 0.2, 2 * RATE, dtype="float32")
        active = np.ones(200, dtype=bool)

        def part(rows, side):
            words = [
                Obj(word=w["text"], start=w["start"] / 1000 - side, end=w["end"] / 1000 - side)
                for w in rows
            ]
            return Obj(
                text=" ".join(w.word for w in words),
                words=words,
                tokens=[3],
                avg_logprob=-0.12,
                no_speech_prob=0.01,
                compression_ratio=1,
            )

        def repair(left, right, model):
            words = original.copy()
            with patch(
                "lecturedub_zh.recognize._unprompted",
                side_effect=[{0: [part(left, 0)]}, {0: [part(right, 1)]}],
            ):
                added = _recover_gap(model, data, words, 2, [0, RATE, 2 * RATE], active, 0)
            return added, words

        model = Mock()
        self.assertEqual(repair(complete[:5], complete[5:], model), (4, complete))
        model.transcribe.assert_not_called()
        for side in (0, 1):
            half = complete[side * 5 : side * 5 + 5]
            inputs = (complete[:5], complete[7:]) if side else (complete[:3], complete[5:])
            model.reset_mock()
            model.transcribe.return_value = (iter([part(half, side)]), None)
            self.assertEqual(repair(*inputs, model), (4, complete))
            self.assertEqual(model.transcribe.call_count, 1)
            request = model.transcribe.call_args
            self.assertFalse(request.kwargs["condition_on_previous_text"])
            np.testing.assert_array_equal(request.args[0], data[side * RATE : (side + 1) * RATE])
            suspect = part(half, side)
            suspect.no_speech_prob = 0.84
            model.transcribe.return_value = (iter([suspect]), None)
            self.assertEqual(repair(*inputs, model), (0, original))
            # Retry is still required to match both anchors and retain every old word.
            half[0] = dict(half[0], text="Unrelated")
            half[-1] = dict(half[-1], text="Unrelated")
            model.transcribe.return_value = (iter([part(half, side)]), None)
            self.assertEqual(repair(*inputs, model), (0, original))

    def test_gap_review_survives_cache_hit_and_never_moves_to_an_edit(self):
        from lecturedub_zh.review import _source_timing

        gaps = [dict(interval_ms=[600, 1400], split_ms=1000, added=4)]
        runs = [dict(interval_ms=[1000, 2100], at_ms=1600, removed=2, collapsed=3)]

        def decode(job, raw, stats):
            stats["speech_gaps"] = gaps
            stats["word_checks"] = runs
            return self.utterance(), 1

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="src", output=tmp, run=tmp, media=dict(duration=2200)))
            job.asr_wav.write_bytes(b"source")
            write(job.cache / "separate.json", dict(speech16=record(job.asr_wav)))
            with patch("lecturedub_zh.recognize._recognize", side_effect=decode):
                asr(job)
            stat = asr(job)
            self.assertEqual(stat["speech_gaps"], gaps)
            self.assertEqual(stat["word_checks"], runs)
            write(job.run / "asr.json", stat)
            report = dict(
                lines=[
                    dict(index=1, start=0, notes=[]),
                    dict(index=2, start=1500, notes=[]),
                ]
            )
            _source_timing(job, report)
            self.assertEqual(report["review"], [1, 2])
            self.assertIn("补回 4 词", report["lines"][0]["notes"][0])
            self.assertIn("移除 2 个", report["lines"][1]["notes"][0])
            job.en.write_text(srt([Cue(0, 2200, "Manual correction.")]))
            self.assertFalse(asr(job)["speech_gaps"])
            self.assertFalse(asr(job)["word_checks"])
            self.assertIn("Manual", job.en.read_text())


class SubtitleTiming(unittest.TestCase):
    def test_unique_verbatim_match_required(self):
        from lecturedub_zh.recognize import _matched_times

        cues = [Cue(200, 700, "Open the file."), Cue(900, 2200, "Now press Enter.")]
        words = [
            dict(text=t, start=200 + i * 300, end=435 + i * 300)
            for i, t in enumerate("Open the file now press Enter".split())
        ]
        matched = _matched_times(cues, words, 0, 4000)
        self.assertEqual([q.text for q in matched], [q.text for q in cues])
        self.assertEqual(matched[1].start, 1060)
        self.assertIsNone(_matched_times(cues, words[:4] + words[5:], 0, 4000))
        self.assertIsNone(_matched_times(cues, words + words, 0, 4000))
        self.assertIsNone(_matched_times(cues, words, 900, 4000))
        wrong = [dict(x) for x in words]
        wrong[0]["text"] = "Delete"
        self.assertIsNone(_matched_times(cues, wrong, 0, 4000))

    def test_expanded_tail_repairs_once_and_local_edits_win(self):
        import numpy as np
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmp:
            supplied = [Cue(100, 6000, "Open the file."), Cue(6000, 8900, "Now press Enter.")]
            job = Job(
                dict(
                    input="example",
                    run=tmp,
                    output=tmp,
                    media=dict(duration=9000),
                    english=[q.json() for q in supplied],
                    chinese=None,
                )
            )
            x = np.zeros(9 * 16000, "float32")
            x[3200:31000] = 0.15
            sf.write(job.asr_wav, x, 16000)
            write(job.cache / "separate.json", {"speech16": record(job.asr_wav)})
            words = [
                dict(text=t, start=200 + i * 300, end=435 + i * 300)
                for i, t in enumerate("Open the file now press Enter".split())
            ]
            with (
                patch("lecturedub_zh.recognize._decode", return_value=words) as recover,
                patch("lecturedub_zh.recognize.speech.model") as loaded,
            ):
                stats = asr(job)
                self.assertEqual(stats["timing"][1]["before_ms"], [6000, 8900])
                self.assertEqual(stats["timing"][1]["after_ms"], [1060, 2030])
                updated = read_srt(job.en, job.duration)
                self.assertEqual([q.text for q in updated], [q.text for q in supplied])
                self.assertEqual(updated[1].start, 1060)
                self.assertTrue(asr(job)["cached"])
                self.assertEqual(job.cfg["english"], [q.json() for q in supplied])
                manual = [updated[0], Cue(1190, 2200, "Then press Enter.")]
                job.en.write_text(srt(manual))
                self.assertEqual(asr(job)["timing"], [])
                self.assertEqual(read_srt(job.en, job.duration), manual)
                recover.assert_called_once()
                loaded.assert_called_once()

    def test_good_track_or_all_silence_never_needs_an_asr_model(self):
        import numpy as np
        import soundfile as sf

        for signal in (0.0, 0.075):
            with tempfile.TemporaryDirectory() as tmp:
                supplied = [Cue(100, 2300, "We have the correct text.")]
                job = Job(
                    dict(
                        input="test",
                        run=tmp,
                        output=tmp,
                        media=dict(duration=3000),
                        english=[c.json() for c in supplied],
                    )
                )
                sf.write(job.asr_wav, np.full(48000, signal, dtype="float32"), 16000)
                write(job.cache / "separate.json", {"speech16": record(job.asr_wav)})
                with patch("lecturedub_zh.recognize.speech.model", side_effect=AssertionError):
                    result = asr(job)
                self.assertEqual(read_srt(job.en, job.duration), supplied)
                self.assertEqual(bool(result["timing"]), not signal)
                if not signal:
                    self.assertIsNone(result["timing"][0]["after_ms"])


class ReferenceSource(unittest.TestCase):
    def test_clear_windows_sample_the_track_once_and_preserve_acoustic_rank(self):
        import numpy as np
        from lecturedub_zh.reference import _representative, _windows

        candidates = [(1, i * 3000, i * 3000 + 6500, "text") for i in range(120)]
        best = (4, 8200, 14700, "winner")
        panel = _windows(candidates + [best])
        self.assertEqual(panel[0], best)
        self.assertEqual(len(panel), 11)
        timed = sorted((a, b) for _, a, b, _ in panel)
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(timed, timed[1:])))
        self.assertGreater(timed[-1][1], 330000)

        def select(*angles):
            theta = np.radians(angles)
            return _representative(np.column_stack((np.cos(theta), np.sin(theta))))

        self.assertEqual(select(6, 3, 0, 7, 9), 0)
        self.assertEqual(select(90, 90, 2, 3, 4, 1, 0), 2)
        self.assertEqual(select(90, 90, 0, 0, 90, 0), 0)  # no dominant group

    def test_preview_reuses_a_bound_selection_without_losing_the_last_wav(self):
        import numpy as np
        from lecturedub_zh.reference import reference

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(
                dict(
                    input="src",
                    output=tmp,
                    run=tmp,
                    media=dict(duration=8000),
                    reference=None,
                    stop_after="translate",
                )
            )
            job.voice.write_bytes(b"source")
            job.reference.write_bytes(b"previous audio")
            tag = job.cache / "reference.json"
            existing = record(job.reference)
            write(tag, dict(file=existing, key="prior"))
            write(job.cache / "separate.json", dict(voice=record(job.voice)))
            original = [Cue(0, 6000, "Original question.").json()]
            write(job.asr, dict(original=original))
            with patch(
                "lecturedub_zh.reference._pick",
                return_value=(
                    200,
                    6200,
                    "Original question.",
                    dict(speaker_windows=9, reselected=True),
                ),
            ) as pick:
                first = reference(job)
                self.assertFalse(first["cached"])
                self.assertTrue(reference(job)["cached"])
                self.assertEqual(pick.call_count, 1)
                self.assertEqual(read(tag)["file"], existing)
                self.assertEqual(job.reference.read_bytes(), b"previous audio")
                job.en.write_text("A local correction.")
                self.assertTrue(reference(job)["cached"])
                damaged = read(tag)
                damaged["proposal"]["window"]["start"] += 100
                write(tag, damaged)
                self.assertFalse(reference(job)["cached"])
                self.assertEqual(pick.call_count, 2)
                job.cfg["stop_after"] = None
                with patch(
                    "lecturedub_zh.reference.reference_samples", return_value=np.ones(96000)
                ) as cut:
                    final = reference(job)
                self.assertFalse(final["cached"])
                cut.assert_called_once_with(job.voice, 200, 6200)
                self.assertEqual(final["reference"]["speaker_windows"], 9)
                self.assertNotIn("proposal", read(tag))
                self.assertTrue(reference(job)["cached"])
                self.assertEqual(pick.call_count, 2)

    def test_replaced_reference_cannot_poison_the_voice_cache(self):
        from lecturedub_zh.reference import reference
        from lecturedub_zh.common import Job, DubError
        import numpy as np

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(
                dict(
                    input="video",
                    output=tmp,
                    run=tmp,
                    media=dict(duration=4000),
                    reference=str(Path(tmp) / "ref.wav"),
                )
            )
            src = Path(job.cfg["reference"])
            src.write_bytes(b"first")

            def decode(*_):
                src.write_bytes(b"other")
                return np.ones(16000, dtype="float32")

            with (
                patch("lecturedub_zh.reference.reference_samples", side_effect=decode),
                self.assertRaises(DubError) as failure,
            ):
                reference(job)
            self.assertEqual(failure.exception.kind, "conflict")
            self.assertFalse(job.reference.exists())
            self.assertFalse((job.cache / "reference.json").exists())
