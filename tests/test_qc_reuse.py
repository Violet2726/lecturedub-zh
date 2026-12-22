import tempfile
import unittest
from unittest.mock import patch
from localdub.common import ROOT, Job
from localdub import quality


class AutoAssessmentReuse(unittest.TestCase):
    def test_changing_batch_size(self):
        """The 59th->60th line changes execution backend, but only one recording is new."""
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
                patch.object(quality, "_recognizer", return_value=object()),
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
