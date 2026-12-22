import json
import re
import tempfile
import unittest
from pathlib import Path

from lecturedub_zh.common import ROOT, Job, write
from lecturedub_zh.review import make_page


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
            make_page(job)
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
