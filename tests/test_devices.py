"""The controller must never load a model or create a CUDA context."""

from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
import signal
from lecturedub_zh.cli import choose_device
from lecturedub_zh.speech_backend import set_env, run_device


class ResourcePolicy(unittest.TestCase):
    def setUp(self):
        self.job = SimpleNamespace(cfg={"speech_device": "auto", "mt_device": "auto"})

    @patch("lecturedub_zh.cli.present", return_value=True)
    def test_gpu_preferred(self, _):
        for stage in ("asr", "translate", "check", "recheck"):
            self.assertEqual(choose_device(stage, self.job), ("cuda", True))
        self.job.cfg.update(speech_device="cuda", mt_device="cpu")
        self.assertEqual(choose_device("recheck", self.job), ("cuda", False))
        self.assertEqual(choose_device("translate", self.job), ("cpu", False))

    @patch("lecturedub_zh.cli.present", return_value=False)
    def test_without_optional_translation_library(self, _):
        self.assertEqual(choose_device("translate", self.job), ("cpu", False))
        self.assertEqual(choose_device("asr", self.job), ("cuda", True))

    def test_cuda_only_workers_never_retry_on_cpu(self):
        for stage in ("tts", "retry", "separate"):
            self.assertEqual(choose_device(stage, self.job), ("cuda", False))
        self.job.cfg["no_separate"] = True
        self.assertEqual(choose_device("separate", self.job), (None, False))

    def test_imported_tracks_do_not_report_gpu_inference(self):
        self.job.cfg.update(english=[{}], chinese=[{}])
        for stage in ("asr", "translate"):
            self.assertEqual(choose_device(stage, self.job), (None, False))

    def test_transient_abort_retries_gpu_before_cpu(self):
        for codes, auto, devices, status in [
            ([-signal.SIGABRT, 0], True, ["cuda", "cuda"], 0),
            ([-signal.SIGABRT, 1, 0], True, ["cuda", "cuda", "cpu"], 0),
            ([-signal.SIGABRT, 1], False, ["cuda", "cuda"], 1),
            ([2], True, ["cuda"], 2),
            ([-signal.SIGINT], True, ["cuda"], 130),
            ([130], True, ["cuda"], 130),
        ]:
            with self.subTest(codes=codes):
                invoked = []

                def op(d):
                    invoked.append(d)
                    return codes[len(invoked) - 1]

                self.assertEqual(run_device("cuda", auto, op), status)
                self.assertEqual(invoked, devices)

    def test_interrupt_during_native_audio_is_observed_and_handler_restored(self):
        import numpy as np
        from lecturedub_zh.voxcpm import VoxCPM

        lib = Mock()

        def cuda(session, backend, device, name, description):
            backend._obj.value = b"cuda"
            device._obj.value = 0

        lib.audiocpp_session_backend.side_effect = cuda
        lib.audiocpp_session_run.side_effect = lambda *_: signal.raise_signal(signal.SIGINT)
        previous = signal.getsignal(signal.SIGINT)
        with (
            patch("soundfile.read", return_value=(np.ones(16000, dtype=np.float32), 16000)),
            patch("lecturedub_zh.voxcpm._library", return_value=lib),
            self.assertRaises(KeyboardInterrupt),
            VoxCPM("reference.wav") as voice,
        ):
            voice.speak("测试。", 42, 60)
        self.assertIs(signal.getsignal(signal.SIGINT), previous)
        lib.audiocpp_result_free.assert_called_once()
        lib.audiocpp_request_free.assert_called_once()
        lib.audiocpp_session_free.assert_called_once()

    def test_library_isolation(self):
        env = {"LD_LIBRARY_PATH": "local-libs"}
        set_env(env, "cpu")
        self.assertEqual(env["LD_LIBRARY_PATH"], "local-libs")
        set_env(env, "cuda")
        self.assertNotIn("mt-libs", env["LD_LIBRARY_PATH"])
        self.assertTrue(env["LD_LIBRARY_PATH"].endswith("local-libs"))
