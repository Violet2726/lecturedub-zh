import tempfile
import unittest
from unittest.mock import patch
from lecturedub_zh.common import ROOT, Job
from lecturedub_zh import quality


class AutoAssessmentReuse(unittest.TestCase):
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

            def metadata(job, item):
                return dict(audio={"sha256": item["key"], "bytes": 1000}, limit=False, ms=900)

            def listen(_, p, text):
                return dict(transcript=text, units=4, edits=0, error=0.0, suspect=False)

            with (
                patch.object(quality, "metadata", side_effect=metadata),
                patch.object(quality.speech, "model", return_value=object()),
                patch.object(quality, "_listen", side_effect=listen) as heard,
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
