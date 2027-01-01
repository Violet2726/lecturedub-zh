import tempfile
import unittest
from unittest.mock import patch
from lecturedub_zh.common import ROOT, Job
from lecturedub_zh import quality


class AutoAssessmentReuse(unittest.TestCase):
    def test_selection_uses_the_same_pause_budget_as_the_final_fit(self):
        import numpy as np
        import soundfile as sf

        from lecturedub_zh import render
        from lecturedub_zh.common import SR, record, write
        from lecturedub_zh.synthesize import load_take, wav

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="test", output=tmp, run=tmp, media={"duration": 6000}))
            job.cache_dir("tts")
            item = dict(index=1, key="first", spoken="继续。", take=0, start=100, end=3100)
            path = wav(job, item)
            meta = dict(key="first", spoken=item["spoken"], take=0, ms=5000, limit=False)
            continuous = np.sin(np.arange(5 * SR) * (2 * np.pi * 161 / SR)) * 0.2
            paused = continuous.copy()
            paused[2 * SR : 3 * SR] = 0
            for samples, bad in [(continuous, True), (paused, False)]:
                sf.write(path, samples, SR)
                meta["audio"] = record(path)
                write(path.with_suffix(".json"), meta)
                _, pcm = load_take(job, item)
                timing = render.projected_timing(item, pcm, 3900)
                self.assertEqual(timing["budget_ms"], 3280)
                row = dict(
                    item,
                    raw_ms=meta["ms"],
                    qc=dict(
                        recording=meta["audio"]["sha256"],
                        limit=False,
                        suspect=False,
                        error=0,
                        timing=timing,
                    ),
                )
                _, fitted, _ = render._line(job, row, 3900)
                self.assertEqual(timing["prepared_ms"], meta["ms"] - fitted["pause_removed_ms"])
                self.assertEqual(quality._bad(row), bad)
                self.assertAlmostEqual(quality._timing(row)[0], fitted["speed"], delta=0.04)
                row["qc"]["suspect"] = True
                self.assertTrue(quality._bad(row))
                self.assertEqual(render.projected_timing(item, pcm, 3100)["budget_ms"], 3000)

    def test_paced_retry_cannot_win_on_silence_removed_in_the_final_fit(self):
        import numpy as np
        import soundfile as sf

        from lecturedub_zh.common import SR, record, write
        from lecturedub_zh.synthesize import wav

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="test", output=tmp, run=tmp, media={"duration": 7000}))
            job.cache_dir("tts")
            item = dict(
                key="retry",
                take=1,
                index=1,
                start=0,
                end=7000,
                spoken="二加三加四。",
                delivery="二……加三……加四。",
            )
            path = wav(job, item)
            samples = np.sin(np.arange(5 * SR) * (2 * np.pi * 161 / SR)) * 0.2
            samples[: SR // 20] = samples[-SR // 20 :] = 0
            samples[2 * SR : 3 * SR] = 0
            sf.write(path, samples, SR)
            write(path.with_suffix(".json"), dict(item, ms=5000, audio=record(path), limit=False))
            with (
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(quality, "transcribe", return_value=item["spoken"]),
            ):
                quality._assess(job, [item], timeline=[item])
            first = dict(item, raw_ms=4600, qc=dict(limit=False, suspect=False, error=0))
            self.assertEqual(item["qc"]["timing"]["prepared_ms"], 4360)
            self.assertLess(quality._rank(first), quality._rank(item))

    def test_long_gap_and_natural_short_pause(self):
        first = dict(
            start=1000, end=7900, raw_ms=3900, qc=dict(limit=False, suspect=False, error=0)
        )
        better = {**first, "raw_ms": 6000}
        self.assertTrue(quality._bad(first))
        self.assertFalse(quality._bad(better))
        self.assertLess(quality._rank(better), quality._rank(first))
        self.assertFalse(quality._bad({**first, "end": 2400, "raw_ms": 700}))
        lost_word = {**better, "qc": {**better["qc"], "suspect": True}}
        self.assertLess(quality._rank(first), quality._rank(lost_word))

    def test_reuse_after_device_fallback(self):
        """After a fallback to CPU, only a new recording needs to be transcribed."""
        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as tmp:
            job = Job(
                dict(
                    input="test",
                    output=tmp,
                    run=tmp,
                    media={"duration": 60000},
                    speech_device="auto",
                )
            )
            rows = [dict(index=i + 1, spoken=f"第{i + 1}句", key=str(i)) for i in range(60)]

            def load_take(job, item):
                return dict(audio={"sha256": item["key"], "bytes": 1000}, limit=False, ms=900), None

            import numpy as np

            def listen(_, audio):
                return f"第{int(audio[0]) + 1}句"

            with (
                patch.object(quality, "load_take", side_effect=load_take),
                patch.object(quality.speech, "use_sensevoice", return_value=False),
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(
                    quality, "_wave", side_effect=lambda take: np.array([int(take[0].stem)])
                ),
                patch.object(quality, "transcribe", side_effect=listen) as heard,
                patch.object(quality, "progress"),
                patch.object(quality.speech, "device", return_value="cpu") as backend,
            ):
                self.assertEqual(quality._assess(job, rows[:59]), 59)
                old = [x["qc"] for x in rows[:59]]
                backend.return_value = "cuda"
                self.assertEqual(quality._assess(job, rows), 1)
                self.assertEqual([x["qc"] for x in rows[:59]], old)
                self.assertEqual(heard.call_count, 60)
                backend.return_value = "cpu"
                self.assertEqual(quality._assess(job, rows), 0)
                job.cfg["speech_device"] = "cpu"
                self.assertEqual(quality._assess(job, rows), 1)


class StableVoice(unittest.TestCase):
    def test_short_retake_needs_voiced_evidence_to_win_on_pitch(self):
        import numpy as np
        import soundfile as sf

        from lecturedub_zh.common import record, write

        def tone(hz):
            return 0.15 * np.sin(2 * np.pi * hz * np.arange(16000) / 16000)

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="test", output=tmp, run=tmp, media={"duration": 3000}))
            job.cache.mkdir(exist_ok=True)
            sf.write(job.reference, tone(160), 16000)
            write(job.cache / "reference.json", {"file": record(job.reference)})
            item = dict(index=1, start=0, end=1000, spoken="好的。", key="first", take=0)
            write(job.run / "plan.json", [item])

            recording = iter(["first", "unvoiced", "voiced"])

            def load_take(job, row):
                return dict(
                    audio={"sha256": next(recording), "bytes": 32044}, limit=False, ms=1000
                ), bytes(48000 * 2)

            with (
                patch.object(quality, "load_take", side_effect=load_take),
                patch.object(quality.speech, "use_sensevoice", return_value=False),
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(quality.speech, "device", return_value="cpu"),
                patch.object(quality, "transcribe", return_value=item["spoken"]),
                patch.object(quality, "progress"),
                patch.object(quality, "_wave", side_effect=[tone(95), tone(0), tone(157)]),
            ):
                self.assertEqual(quality.check(job)["retry_count"], 1)
                result = quality.recheck(job)
                self.assertEqual(result["replaced"], [])
                self.assertEqual(result["review"], [1])
                # A new recording with enough voiced material can win the tie.
                result = quality.recheck(job)
                self.assertEqual(result["replaced"], [1])
                self.assertEqual(result["review"], [])

    def test_pause_retry_preserves_the_script_and_edited_readings(self):
        from lecturedub_zh.common import DubError, digest, write
        from lecturedub_zh.subtitles import Cue, srt
        from lecturedub_zh.synthesize import make_plan

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="video", output=tmp, run=tmp, media=dict(duration=7200)))
            write(job.cache / "reference.json", {"file": {"sha256": "voice"}})
            cue = Cue(0, 6100, "所以 −a + 3b = 7。")
            job.zh.write_text(srt([cue]), encoding="utf-8")
            plan = make_plan(job)[0]
            first = dict(plan, raw_ms=2800, qc=dict(limit=False, suspect=False, edits=0))
            paced = quality._alternate(first)
            self.assertEqual(paced["delivery"], "所以负 a……加三乘以 b……等于七。")
            self.assertEqual(paced["spoken"], first["spoken"])
            self.assertEqual(paced["take"], 1)
            self.assertNotIn("delivery", first)
            write(job.run / "selected.json", [first])
            write(job.run / "retry-lines.json", [dict(paced, delivery="另一句。")])
            with self.assertRaisesRegex(DubError, "不一致"):
                quality.recheck(job)

            write(job.path / "spoken.json", [dict(**cue.json(), spoken=first["spoken"])])
            edited = make_plan(job)[0]
            self.assertEqual(edited["key"], first["key"])
            for change in (
                edited,
                dict(end=3700),
                dict(qc=dict(limit=True)),
                dict(qc=dict(limit=False, suspect=True, edits=1)),
                dict(qc=dict(limit=False, suspect=False, edits=1)),
            ):
                repeat = quality._alternate({**first, **change})
                self.assertNotIn("delivery", repeat)
                self.assertEqual(repeat["key"], digest(first["key"], "reread"))
                self.assertNotEqual(paced["key"], repeat["key"])

    def test_sum_retry_preserves_products_and_signed_factors(self):
        from lecturedub_zh.language import spoken

        for formula, delivery in [
            ("2 × 3 + 4 × (−5) − 6 × 7", "二乘以三……加四乘以负五……减六乘以七。"),
            ("−a + 2b + 3c", "负 a……加二乘以 b……加三乘以 c。"),
        ]:
            item = dict(
                key="take",
                start=0,
                end=6800,
                raw_ms=2600,
                text=formula,
                spoken=spoken(formula),
                qc=dict(limit=False, suspect=False, edits=0),
            )
            alt = quality._alternate(item)
            self.assertEqual(alt["delivery"], delivery)
            self.assertEqual(
                delivery.replace("……", "").replace(" ", ""), alt["spoken"].replace(" ", "")
            )
            self.assertNotIn("delivery", quality._alternate({**item, "end": 3000}))

    def test_pauses_only_inside_one_flat_expression(self):
        from lecturedub_zh.language import spoken

        for text in (
            "x = a / b + c。",
            "x = a - (b + c)。",
            "a - (b + c) + d。",
            "2 × (−3 + 1) + 4。",
            "∫a+b+c dx",
            "∑a+b+c",
            "|x−y−z|",
            "3 + 4 × 5 + 7，另一项是 16 Hz。",
            "a + b + c + d + e。",
            "x + y = 2，x - y = 4。",
            "算完再加上总数，减去重复项。",
            "好。" * 45 + "a + b = c。",
        ):
            item = dict(
                key="take",
                start=0,
                end=7300,
                raw_ms=2200,
                text=text,
                spoken=spoken(text),
                qc=dict(limit=False, suspect=False, edits=0),
            )
            with self.subTest(text=text):
                self.assertNotIn("delivery", quality._alternate(item))

    def test_same_voice_on_retry(self):
        from lecturedub_zh.common import read, write

        (ROOT / "work/tmp").mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as tmp:
            job = Job(dict(input="test", output=tmp, run=tmp, media={"duration": 3700}))
            row = dict(
                start=0,
                end=3600,
                index=1,
                text="读得清楚吗？",
                spoken="读得清楚吗？",
                take=0,
                key="from-fixed-prompt",
                qc=dict(suspect=True, limit=False),
                raw_ms=3200,
            )
            write(job.run / "plan.json", [row])
            with patch.object(quality, "_assess", return_value=0):
                quality.check(job)
            alt = read(job.run / "retry-lines.json")[0]
            self.assertEqual(
                set(k for k in alt.keys() | row.keys() if alt.get(k) != row.get(k)), {"take", "key"}
            )

    def test_retry_uses_acoustic_difference_as_a_tiebreaker(self):
        from lecturedub_zh.reference import median_pitch
        import numpy as np

        for hz in [90, 125, 180, 220, 305]:
            wave = np.sin(2 * np.pi * hz * np.arange(24000) / 24000)
            self.assertLess(abs(hz - median_pitch(wave, 24000)), 2)
        self.assertIsNone(median_pitch(np.zeros(24000), 24000))
        a = dict(
            start=0,
            end=3000,
            raw_ms=2900,
            qc=dict(suspect=False, limit=False, error=0.0, pitch_deviation_st=7.2),
        )
        b = dict(a, qc=dict(a["qc"], pitch_deviation_st=1.8))
        self.assertTrue(quality._bad(a))
        self.assertFalse(quality._bad(b))
        self.assertLess(quality._rank(b), quality._rank(a))
        b["qc"]["suspect"] = True
        self.assertGreater(quality._rank(b), quality._rank(a))

    def test_missing_or_mismatched_synthesis_evidence_requeues_only_that_line(self):
        import numpy as np
        import soundfile as sf
        from lecturedub_zh.common import record, write, SR
        from lecturedub_zh.synthesize import _run, wav

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="video", output=tmp, run=tmp, media=dict(duration=3000)))
            job.cache_dir("tts")
            rows = [dict(index=n, key=f"item-{n}", spoken=f"第{n}句", take=0) for n in (1, 2)]
            job.reference.write_bytes(b"reference")
            write(job.cache / "reference.json", dict(file=record(job.reference)))
            original = []
            for row in rows:
                path = wav(job, row)
                sf.write(path, 0.10 * np.sin(np.arange(SR) * 0.1), SR)
                info = dict(**row, ms=1000, limit=False, audio=record(path))
                write(path.with_suffix(".json"), info)
                original.append(info)
            first = wav(job, rows[0]).with_suffix(".json")
            with (
                patch("lecturedub_zh.synthesize.VoxCPM"),
                patch("lecturedub_zh.synthesize._generate"),
            ):
                self.assertTrue(_run(job, rows)["cached"])
                for damaged in (
                    {k: v for k, v in original[0].items() if k != "limit"},
                    dict(original[0], spoken="另一句"),
                    dict(original[0], delivery="意外的停顿。"),
                    dict(original[0], take=1),
                    dict(original[0], ms=123456),
                ):
                    with self.subTest(fields=damaged.keys()):
                        write(first, damaged)
                        self.assertEqual(_run(job, rows)["generated_lines"], [1])

    def test_pending_recording_replaced_during_model_load_cannot_seed_a_wrong_cache(self):
        import numpy as np
        import soundfile as sf
        from lecturedub_zh.common import DubError, SR, record, write
        from lecturedub_zh.synthesize import wav

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="video", output=tmp, run=tmp, media=dict(duration=2500)))
            job.cache_dir("tts")
            item = dict(key="first", spoken="第一句", index=1, take=0, start=0, end=1200)
            path = wav(job, item)

            def tone(hz):
                sf.write(path, 0.15 * np.sin(np.arange(SR) * 2 * np.pi * hz / SR), SR)

            tone(210)
            good = path.read_bytes()
            write(
                path.with_suffix(".json"),
                dict(
                    key="first", spoken="第一句", take=0, ms=1000, limit=False, audio=record(path)
                ),
            )

            def load_model():
                tone(370)
                self.assertEqual(len(good), path.stat().st_size)
                return object()

            with (
                patch.object(quality.speech, "use_sensevoice", return_value=False),
                patch.object(quality.speech, "model", side_effect=load_model),
                patch.object(quality, "transcribe", return_value="其他内容") as hear,
                self.assertRaises(DubError) as failure,
            ):
                quality._assess(job, [item])
            self.assertEqual(failure.exception.kind, "cache")
            hear.assert_not_called()
            self.assertEqual(list(job.cache_dir("listen").iterdir()), [])
            path.write_bytes(good)
            with (
                patch.object(quality.speech, "use_sensevoice", return_value=False),
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(quality, "transcribe", return_value="第一句") as listen,
            ):
                self.assertEqual(quality._assess(job, [item]), 1)
                self.assertEqual(quality._assess(job, [item]), 0)
                listen.assert_called_once()
                self.assertEqual(item["qc"]["transcript"], "第一句")

    def test_alignment_must_use_exactly_the_take_that_was_assessed(self):
        import numpy as np
        import soundfile as sf
        from lecturedub_zh.common import DubError, SR, record, write
        from lecturedub_zh.render import _line
        from lecturedub_zh.synthesize import wav

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="video", output=tmp, run=tmp, media=dict(duration=2500)))
            job.cache_dir("tts")
            item = dict(key="voice", index=1, spoken="第一句", take=0, start=0, end=1200)
            path = wav(job, item)

            def record_tone(hz):
                sf.write(path, 0.15 * np.sin(np.arange(SR) * 2 * np.pi * hz / SR), SR)
                info = dict(
                    key=item["key"],
                    spoken=item["spoken"],
                    take=0,
                    ms=1000,
                    limit=False,
                    audio=record(path),
                )
                write(path.with_suffix(".json"), info)
                return info

            old = record_tone(210)
            with (
                patch.object(quality.speech, "use_sensevoice", return_value=False),
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(quality, "transcribe", return_value="第一句"),
            ):
                quality._assess(job, [item])
            _line(job, item, 2500)
            new = record_tone(370)
            with self.assertRaises(DubError):
                _line(job, item, 2500)
            write(path.with_suffix(".json"), old)
            with self.assertRaises(DubError):
                quality._assess(job, [item])
            write(path.with_suffix(".json"), dict(new, spoken="别的讲稿"))
            with self.assertRaises(DubError):
                _line(job, {k: v for k, v in item.items() if k != "qc"}, 2500)

    def test_safe_retry_and_finite_audio(self):
        import numpy as np
        from lecturedub_zh.synthesize import _speak, trim, SR
        from lecturedub_zh.common import DubError
        from unittest.mock import Mock

        model = Mock()
        wave = np.sin(2 * np.pi * 160 * np.arange(2 * SR) / SR).astype("float32") * 0.2
        model.speak.side_effect = [np.zeros(SR), wave]
        y, limited = _speak(model, "这是一条测试语音。", 42)
        self.assertFalse(limited)
        self.assertGreater(len(y), SR)
        self.assertEqual([item.args[1] for item in model.speak.call_args_list], [42, 43])
        with self.assertRaises(DubError):
            trim(np.full(SR, float("nan")))

    def test_signalled_pauses_only_extend_the_slow_reading_check(self):
        import numpy as np
        from lecturedub_zh.synthesize import _speak, SR
        from unittest.mock import Mock

        model = Mock()
        model.speak.return_value = np.tile(
            np.sin(2 * np.pi * 160 * np.arange(SR // 10) / SR).astype("float32") * 0.2, 48
        )
        text = "二乘以 x……加 y……等于零。"
        _, limited = _speak(model, text, 42, pauses=2)
        self.assertFalse(limited)
        self.assertEqual(model.speak.call_count, 1)
        _speak(model, text, 42)
        self.assertEqual([c.args[1] for c in model.speak.call_args_list], [42, 42, 43])


class BatchAssessment(unittest.TestCase):
    def test_loud_cut_survives_cache_replay_even_when_whisper_completes_the_word(self):
        import numpy as np
        import soundfile as sf
        from lecturedub_zh.common import SR, record, write
        from lecturedub_zh.synthesize import load_take, wav

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="video", output=tmp, run=tmp, media=dict(duration=2000)))
            job.cache_dir("tts")
            item = dict(index=1, start=0, end=1500, key="cut", spoken="读到这里。", take=0)
            path = wav(job, item)
            x = np.sin(np.arange(SR) * (2 * np.pi * 200 / SR)) * 0.5

            def save():
                write(
                    path.with_suffix(".json"),
                    dict(**item, ms=1000, limit=False, audio=record(path)),
                )

            x[: SR // 20] = 0
            sf.write(path, x, SR)
            save()
            with (
                patch.object(quality.speech, "use_sensevoice", return_value=True),
                patch.object(quality.speech, "sensevoice") as ctc,
                patch.object(quality.speech, "model"),
                patch.object(quality, "transcribe", return_value=item["spoken"]) as full,
            ):
                self.assertEqual(quality._assess(job, [item]), 1)
                self.assertEqual(quality._assess(job, [item]), 0)
                full.assert_called_once()
                ctc.assert_not_called()
            self.assertEqual(item["qc"]["edits"], 0)
            self.assertTrue(item["qc"]["suspect"])
            self.assertTrue(quality._bad(item))
            self.assertIn("截断", item["qc"]["critical"][-1])
            x[-SR // 20 :] = 0
            sf.write(path, x, SR)
            save()
            self.assertFalse(load_take(job, item)[0]["abrupt"])
            # Even a matching file digest cannot prove that PCM agrees with
            # the duration declared in a truncated WAV header.
            path.write_bytes(path.read_bytes()[:-400])
            save()
            self.assertIsNone(load_take(job, item))

    def test_recheck_uses_verified_bytes_after_the_second_model_load(self):
        import numpy as np
        import soundfile as sf
        from lecturedub_zh.common import DubError, SR, record
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "take.wav"
            signal = np.arange(3 * SR, dtype=np.float32) / SR
            sf.write(path, 0.2 * np.sin(2 * np.pi * 200 * signal), SR)
            pending = {"key": ((path, record(path)), "检查录音。", True)}

            def load():
                sf.write(path, 0.2 * np.sin(2 * np.pi * 330 * signal), SR)
                return object()

            with (
                patch.object(quality.speech, "model", side_effect=load),
                patch.object(quality.speech, "sensevoice"),
                patch.object(quality, "_ctc", return_value="内容不符"),
                patch.object(quality, "transcribe") as full,
                self.assertRaises(DubError) as failure,
            ):
                list(
                    quality._recognize(
                        pending, dict(ctc=0, full_window=0, load_seconds=0), ctc=True
                    )
                )
            self.assertEqual(failure.exception.kind, "cache")
            full.assert_not_called()

    def test_cpu_quick_pass_requires_acoustic_evidence_at_both_ends(self):
        import numpy as np
        from unittest.mock import Mock
        from types import SimpleNamespace

        model = Mock()
        wave = np.zeros(32000, np.float32)
        stream = model.create_stream.return_value
        result = stream.result = SimpleNamespace(
            lang="<|zh|>",
            event="<|Speech|>",
            text="两个词",
            tokens=["两", "个", "词"],
            timestamps=[0.12, 0.6, 1.6],
        )
        self.assertEqual(quality._ctc(model, wave), "两个词")
        self.assertEqual(
            len(stream.accept_waveform.call_args.args[1]), len(wave) + sum(quality.PADDING)
        )
        for update in (
            {"lang": "<|en|>"},
            {"event": "<|BGM|>"},
            {"timestamps": []},
            {"timestamps": [0.2]},
            {"timestamps": [1.02, 1.2, 1.6]},
            {"timestamps": [0.12, 0.24, 0.6]},
            {"timestamps": [0.12, 1, float("nan")]},
            {"timestamps": [0.12, float("nan"), 1.6]},
            {"timestamps": [0.12, 2, 1.6]},
        ):
            with self.subTest(update=update):
                stream.result = SimpleNamespace(**(vars(result) | update))
                self.assertIsNone(quality._ctc(model, wave))

    def test_cpu_ctc_does_not_load_whisper_on_a_clean_run_or_reuse_a_different_model(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(
                dict(
                    input="none",
                    output=tmp,
                    run=tmp,
                    media=dict(duration=4000),
                    speech_device="cpu",
                )
            )
            row = dict(index=1, spoken="一个向量。", key="take")
            info = dict(audio={"sha256": "voice", "bytes": 120}, limit=False, ms=3000)
            stats = {}
            with (
                patch.object(quality, "load_take", return_value=(info, None)),
                patch.object(quality.speech, "device", return_value="cpu"),
                patch.object(quality.speech, "use_sensevoice", return_value=True) as route,
                patch.object(quality.speech, "model") as whisper,
                patch.object(quality.speech, "sensevoice") as sense,
                patch.object(quality, "_wave", return_value=np.zeros(48000, dtype="float32")),
                patch.object(quality, "_ctc", return_value="一个向量") as ctc,
                patch.object(quality, "transcribe", return_value="一个向量"),
                patch.object(quality, "_short_transcripts", return_value=["一个向量"]),
            ):
                self.assertEqual(quality._assess(job, [row], stats), 1)
                self.assertEqual((stats["ctc"], stats["full_window"]), (1, 0))
                self.assertEqual(row["qc"]["recognizer"], "SenseVoiceSmall")
                initial = row["qc"].copy()
                self.assertEqual(quality._assess(job, [row]), 0)
                self.assertEqual(initial, row["qc"])
                whisper.assert_not_called()
                sense.assert_called_once()
                ctc.assert_called_once()
                route.return_value = False
                self.assertEqual(quality._assess(job, [row]), 1)
                self.assertEqual(row["qc"]["recognizer"], "Whisper large-v2")
                whisper.assert_called_once()
                route.return_value = True
                with patch.object(quality, "_symbolic", return_value=True):
                    self.assertEqual(quality._assess(job, [row]), 1)
                self.assertEqual(row["qc"]["short_frames"], 0)
                self.assertEqual(quality._assess(job, [row]), 0)
                sense.assert_called_once()

    def test_ctc_tone_disagreement_and_mathematical_cues_use_full_decoding(self):
        import numpy as np

        audio = np.zeros(40000, np.float32)
        rows = [(0, "所有东西都活起来了。"), (1, "负 x 等于五。"), (2, "这只是示例。")]
        stats = {"ctc": 0, "full_window": 0, "batched": 0, "load_seconds": 0}
        pending = {i: (i, text, quality._ctc_candidate(text, 2500)) for i, text in rows}
        with (
            patch.object(quality.speech, "model"),
            patch.object(quality.speech, "sensevoice"),
            patch.object(quality, "_wave", return_value=audio),
            patch.object(quality, "_ctc", side_effect=["所有东西都火起来了", None]) as fast,
            patch.object(quality, "transcribe", side_effect=[s for _, s in rows]) as full,
        ):
            out = dict(quality._recognize(pending, stats, ctc=True))
        self.assertEqual(fast.call_count, 2)
        self.assertEqual(full.call_count, 3)
        self.assertTrue(all(r["short_frames"] == 0 for r in out.values()))

    def test_full_window_on_one_edit_uncertain_and_long_recordings(self):
        import numpy as np

        batch = [
            ("first", "一。"),
            ("missing", "测试。"),
            ("short", "你好。"),
            ("long", "这是很长的录音。"),
        ]
        audio = [np.zeros(48000, dtype=np.float32) for _ in range(3)] + [
            np.zeros(16000 * 20, dtype=np.float32)
        ]
        stats = {"batched": 0, "full_window": 0}
        with (
            patch.object(quality, "_wave", side_effect=audio),
            patch.object(
                quality, "_short_transcripts", return_value=["一。", None, "你早。"]
            ) as fast,
            patch.object(
                quality, "transcribe", side_effect=["测试。", "你早。", batch[3][1]]
            ) as full,
        ):
            values = list(quality._listen_batch(object(), batch, stats))
        self.assertEqual(stats, {"batched": 3, "full_window": 3})
        self.assertEqual(len(fast.call_args.args[1]), 3)
        self.assertEqual(full.call_count, 3)
        self.assertIs(full.call_args.args[1], audio[-1])
        self.assertEqual(values[2]["edits"], 1)
        self.assertEqual(values[2]["transcript"], "你早。")
        self.assertEqual(values[3]["edits"], 0)

    def test_single_miss_uses_the_same_decision_as_a_larger_batch(self):
        import numpy as np

        batch = [("one", "计算机。"), ("two", "要对照。")]
        one, two = np.zeros(48000, "float32"), np.zeros(42000, "float32")
        stats = {"batched": 0, "full_window": 0}
        with (
            patch.object(quality, "_wave", side_effect=[one, two, one]),
            patch.object(
                quality, "_short_transcripts", side_effect=[["计算机", "要对照"], ["计算机"]]
            ),
            patch.object(quality, "transcribe", return_value="计数机") as full,
        ):
            both = list(quality._listen_batch(object(), batch, stats))
            single = list(quality._listen_batch(object(), batch[:1], stats))
        self.assertEqual(single[0], both[0])
        self.assertEqual(single[0]["edits"], 0)
        self.assertEqual(single[0]["short_frames"], quality.SHORT_FRAMES)
        full.assert_not_called()
        self.assertEqual(stats, {"batched": 3, "full_window": 0})

    def test_changed_scoring_cannot_accept_a_cached_short_mismatch_on_cpu(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="none", output=tmp, run=tmp, media=dict(duration=4000)))
            row = dict(index=1, spoken="计算机。", key="sample")
            info = dict(audio={"sha256": "wav", "bytes": 122}, limit=False, ms=3000)
            with (
                patch.object(quality, "load_take", return_value=(info, None)),
                patch.object(quality.speech, "device", return_value="cpu"),
                patch.object(quality.speech, "use_sensevoice", return_value=False),
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(quality, "_wave", return_value=np.zeros(48000, dtype="float32")),
                patch.object(quality, "_short_transcripts", return_value=["计数机"]) as short,
                patch.object(quality, "transcribe", return_value="计算机") as full,
            ):
                loose = quality.compare("计算机。", "计算机") | {"transcript": "计数机"}
                with patch.object(quality, "compare", return_value=loose):
                    self.assertEqual(quality._assess(job, [row]), 1)
                self.assertEqual(row["qc"]["short_frames"], quality.SHORT_FRAMES)
                self.assertEqual(quality._assess(job, [row]), 1)
                self.assertEqual(row["qc"]["short_frames"], 0)
                self.assertEqual(row["qc"]["transcript"], "计算机")
                self.assertEqual(quality._assess(job, [row]), 0)
                self.assertEqual(short.call_count, 2)
                full.assert_called_once()

    def test_short_or_symbolic_passages_get_full_context(self):
        import numpy as np

        rows = [
            ("short", "下一步。"),
            ("signed", "负 x 的平方。"),
            ("base", "以二为底，八的对数。"),
        ]
        audio = [np.zeros(n, dtype=np.float32) for n in (23000, 60000, 82000)]
        stats = {"batched": 0, "full_window": 0}
        with (
            patch.object(quality, "_wave", side_effect=audio),
            patch.object(quality, "_short_transcripts", side_effect=AssertionError),
            patch.object(quality, "transcribe", side_effect=[row[1] for row in rows]) as full,
        ):
            values = list(quality._listen_batch(object(), rows, stats))
        self.assertTrue(all(x["edits"] == 0 for x in values))
        self.assertEqual(full.call_count, len(rows))
        self.assertEqual(stats["full_window"], len(rows))

    def test_full_window_requirement_cannot_reuse_a_short_pass(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="none", output=tmp, run=tmp, media=dict(duration=4000)))
            row = dict(index=1, spoken="取二的平方根。", key="asset")
            info = dict(audio={"sha256": "a", "bytes": 122}, limit=False, ms=3000)
            with (
                patch.object(quality, "load_take", return_value=(info, None)),
                patch.object(quality.speech, "device", return_value="cuda"),
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(quality, "_batch_size", return_value=1),
                patch.object(quality, "_wave", return_value=np.zeros(48000, dtype="float32")),
                patch.object(quality, "_short_transcripts", return_value=["取二的平方根"]) as short,
                patch.object(quality, "transcribe", return_value="取二") as full,
            ):
                with patch.object(quality, "_operators", return_value=[]):
                    self.assertEqual(quality._assess(job, [row]), 1)
                self.assertEqual(quality._assess(job, [row]), 1)
                self.assertEqual(quality._assess(job, [row]), 0)
                short.assert_called_once()
                full.assert_called_once()
                self.assertTrue(row["qc"]["suspect"])

    def test_one_asset_one_check_and_bad_json_repaired(self):
        from pathlib import Path
        from lecturedub_zh.common import read, write

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="none", output=tmp, run=tmp, media=dict(duration=7000)))
            item = dict(index=1, spoken="测试。", key="shared")
            rows = [item, dict(item, index=2)]
            info = dict(audio={"sha256": "audio", "bytes": 122}, limit=False, ms=500)
            import numpy as np

            with (
                patch.object(quality, "load_take", return_value=(info, None)),
                patch.object(quality.speech, "use_sensevoice", return_value=False),
                patch.object(quality.speech, "model", return_value=object()) as model,
                patch.object(quality, "_wave", return_value=np.zeros(8000)),
                patch.object(quality, "transcribe", return_value="测试") as listen,
            ):
                self.assertEqual(quality._assess(job, rows), 1)
                self.assertEqual(quality._assess(job, rows), 0)
                listen.assert_called_once()
                self.assertEqual(rows[0]["qc"], rows[1]["qc"])
                # Stored transcriptions remain useful after a scoring change.
                # The current rules must run on a hit, once per distinct audio.
                with patch.object(quality, "compare", wraps=quality.compare) as score:
                    self.assertEqual(quality._assess(job, rows), 0)
                    score.assert_called_once_with("测试。", "测试")
                    listen.assert_called_once()
                path = next((Path(tmp) / ".cache/listen").glob("*.json"))
                data = read(path)
                data["result"]["edits"] = 19
                write(path, data)
                self.assertEqual(quality._assess(job, rows), 1)
                self.assertEqual(rows[1]["qc"]["edits"], 0)
                self.assertEqual(model.call_count, 2)

    def test_retry_cannot_replace_an_unrelated_recording(self):
        from lecturedub_zh.common import DubError, write

        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="none", output=tmp, run=tmp, media=dict(duration=7000)))
            row = dict(index=1, key="base", text="本句。", start=0, end=2000, spoken="本句。")
            write(job.run / "selected.json", [row])
            for alt in (dict(row, key="wrong"), dict(row, index=2), dict(row, index=0)):
                write(job.run / "retry-lines.json", [alt])
                with self.assertRaises(DubError):
                    quality.recheck(job)
