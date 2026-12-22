"""Offline routing tests. No CUDA context or big models needed."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from localdub.cli import choose_device
from localdub.common import ROOT, write
from localdub import speech_backend


class ResourcePolicy(unittest.TestCase):
    def setUp(self):
        (ROOT / "work/tmp").mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=ROOT / "work/tmp")
        self.addCleanup(self.directory.cleanup)
        self.job = SimpleNamespace(
            cfg={"speech_device": "auto", "mt_device": "auto"}, run=Path(self.directory.name)
        )
        write(self.job.run / "plan.json", [{}] * 61)
        write(self.job.run / "retry-lines.json", [{}] * 6)

    @patch("localdub.cli.present", return_value=True)
    @patch("localdub.speech_backend.present", return_value=True)
    def test_hybrid(self, *_):
        for stage in ("asr", "translate", "check"):
            self.assertEqual(choose_device(stage, self.job), ("cuda", True))
        self.assertEqual(choose_device("recheck", self.job), ("cpu", False))
        self.job.cfg.update(speech_device="cuda", mt_device="cpu")
        self.assertEqual(choose_device("recheck", self.job), ("cuda", False))
        self.assertEqual(choose_device("translate", self.job), ("cpu", False))

    @patch("localdub.cli.present", return_value=False)
    @patch("localdub.speech_backend.present", return_value=False)
    def test_no_optional_libraries(self, *_):
        for stage in ("asr", "translate", "check", "recheck"):
            self.assertEqual(choose_device(stage, self.job), ("cpu", False))

    def test_library_isolation(self):
        env = {"LD_LIBRARY_PATH": "local-libs"}
        speech_backend.set_env(env, "cpu")
        self.assertEqual(env["LD_LIBRARY_PATH"], "local-libs")
        speech_backend.set_env(env, "cuda")
        self.assertIn("asr-gpu", env["LD_LIBRARY_PATH"])
        self.assertNotIn("mt-libs", env["LD_LIBRARY_PATH"])
        self.assertTrue(env["LD_LIBRARY_PATH"].endswith("local-libs"))
