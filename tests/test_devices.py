"""The controller must never load a model or create a CUDA context."""

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
import signal
from lecturedub_zh.cli import choose_device
from lecturedub_zh.speech_backend import set_env, run_device


class ResourcePolicy(unittest.TestCase):
    def setUp(self):
        self.job = SimpleNamespace(cfg={"speech_device": "auto", "mt_device": "auto"})

    @patch("sys.platform", "linux")
    def test_worker_budget_respects_ancestor_quota_and_affinity(self):
        from lecturedub_zh.common import _cpu_threads

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            membership = root / "membership"
            (root / "slice/job").mkdir(parents=True)

            def threads(cpus=5):
                return _cpu_threads(cpus, root, membership)

            self.assertEqual(threads(), 2)
            membership.write_text("0::/\n")
            limit = root / "cpu.max"
            for unlimited in ("max 100000", "0 0", "unparseable"):
                limit.write_text(unlimited)
                self.assertEqual(threads(), 2)
            limit.write_text("400000 100000")
            self.assertEqual(threads(), 4)
            self.assertEqual(threads(2), 2)
            membership.write_text("0::/slice/job\n")
            (root / "slice/cpu.max").write_text("250000 100000")
            (root / "slice/job/cpu.max").write_text("500000 100000")
            self.assertEqual(threads(), 2)
            (root / "slice/job/cpu.max").write_text("50000 100000")
            self.assertEqual(threads(), 1)
            with patch("sys.platform", "win32"):
                self.assertEqual(threads(), 2)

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

    def test_cuda_install_preserves_native_workers(self):
        for stage in ("tts", "retry", "separate"):
            self.assertEqual(choose_device(stage, self.job), ("cuda", False))
        self.job.cfg["no_separate"] = True
        self.assertEqual(choose_device("separate", self.job), (None, False))

    @patch("lecturedub_zh.cli.present", return_value=True)
    def test_cpu_install_does_not_probe_or_retry_cuda(self, present):
        from lecturedub_zh.common import DubError

        self.job.cfg["engine_device"] = "cpu"
        for stage in ("separate", "asr", "translate", "tts", "check", "retry", "recheck"):
            self.assertEqual(choose_device(stage, self.job), ("cpu", False))
        present.assert_not_called()
        self.job.cfg["speech_device"] = "cuda"
        with self.assertRaises(DubError) as error:
            choose_device("check", self.job)
        self.assertEqual(error.exception.kind, "device")
        self.job.cfg.update(no_separate=True, english=[{}], chinese=[{}])
        for stage in ("separate", "asr", "translate"):
            self.assertEqual(choose_device(stage, self.job), (None, False))

    def test_imported_tracks_do_not_report_gpu_inference(self):
        self.job.cfg.update(english=[{}], chinese=[{}])
        for stage in ("asr", "translate"):
            self.assertEqual(choose_device(stage, self.job), (None, False))

    def test_cpu_runtime_never_initializes_nvml(self):
        from lecturedub_zh.gpu import Gpu

        with patch("ctypes.CDLL") as load:
            gpu = Gpu("cpu")
            self.assertEqual(gpu.name, "CPU")
            self.assertIsNone(gpu.free())
            self.assertIsNone(gpu.used())
            gpu.close()
            load.assert_not_called()

    @unittest.skipIf(os.name == "nt", "Linux 安装版本")
    def test_linux_backend_follows_the_installed_torch_build(self):
        from lecturedub_zh.gpu import engine_device

        for version, expected in (("2.8.0+cpu", "cpu"), ("2.8.0+cu128", "cuda")):
            with patch("importlib.metadata.version", return_value=version):
                self.assertEqual(engine_device(), expected)

    def test_cpu_runtime_verifies_plugins_before_loading(self):
        from lecturedub_zh.common import DubError
        from lecturedub_zh import voxcpm

        with (
            patch.object(voxcpm, "library_path"),
            patch("lecturedub_zh.offline.tree_hash", return_value="invalid"),
            patch("ctypes.CDLL") as load,
        ):
            with self.assertRaises(DubError) as caught:
                voxcpm.load_runtime("cpu")
            self.assertEqual(caught.exception.kind, "dependency")
            load.assert_not_called()

    def test_voxcpm_cpu_requires_actual_cpu_and_releases_mismatched_session(self):
        import numpy as np
        from lecturedub_zh.common import DubError
        from lecturedub_zh.voxcpm import VoxCPM

        lib = Mock()

        def check(model, task, mode, backend, opts, session):
            self.assertEqual(backend._obj.backend, b"cpu")
            self.assertGreater(backend._obj.threads, 0)
            lib.audiocpp_options_set.assert_any_call(opts, b"voxcpm2.audiovae_tile_frames", b"192")

        def wrong_backend(session, backend, device, name, description):
            backend._obj.value = b"cuda"

        lib.audiocpp_session_create.side_effect = check
        lib.audiocpp_session_backend.side_effect = wrong_backend
        with (
            patch("soundfile.read", return_value=(np.ones(16000, dtype=np.float32), 16000)),
            patch("lecturedub_zh.voxcpm._library", return_value=lib),
            self.assertRaises(DubError) as error,
            VoxCPM("reference.wav", "cpu"),
        ):
            self.fail("a different backend must not be used")
        self.assertEqual(error.exception.kind, "device")
        lib.audiocpp_session_free.assert_called_once()
        lib.audiocpp_model_free.assert_called_once()
        lib.audiocpp_registry_free.assert_called_once()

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
        lib.audiocpp_options_set.assert_any_call(
            lib.audiocpp_options_create.return_value,
            b"voxcpm2.audiovae_encoder_sample_capacity",
            b"17920",
        )
        lib.audiocpp_options_set.assert_any_call(
            lib.audiocpp_options_create.return_value, b"voxcpm2.audiovae_tile_frames", b"48"
        )
        lib.audiocpp_result_free.assert_called_once()
        lib.audiocpp_request_free.assert_called_once()
        lib.audiocpp_session_free.assert_called_once()

    def test_failed_nvml_probe_balances_every_successful_initialization(self):
        from lecturedub_zh.gpu import Gpu

        for handle_failure in (0, 1):
            lib = Mock()
            lib.nvmlInit_v2.return_value = 0
            lib.nvmlDeviceGetHandleByIndex_v2.return_value = handle_failure
            lib.nvmlDeviceGetName.side_effect = AttributeError("missing optional symbol")
            with patch("lecturedub_zh.gpu.ct.CDLL", return_value=lib):
                gpu = Gpu()
                self.assertIsNone(gpu.used())
                gpu.close()
                gpu.close()
            lib.nvmlShutdown.assert_called_once_with()

    def test_incomplete_cuda_load_releases_the_private_search_directory(self):
        from lecturedub_zh import gpu, mt_backend
        from lecturedub_zh.common import DubError

        for module, call, failure in (
            (gpu, gpu.load_cuda, DubError),
            (mt_backend, mt_backend.load_windows_backends, OSError),
        ):
            directory = Mock()
            with (
                self.subTest(module=module.__name__),
                patch.object(module.os, "name", "nt"),
                patch.object(module.os, "add_dll_directory", return_value=directory, create=True),
                patch.object(module.ct, "CDLL", side_effect=OSError("not loaded")),
                self.assertRaises(failure),
            ):
                call()
            directory.close.assert_called_once_with()

    def test_library_isolation(self):
        env = {"LD_LIBRARY_PATH": "local-libs"}
        set_env(env, "cpu")
        self.assertEqual(env["LD_LIBRARY_PATH"], "local-libs")
        set_env(env, "cuda")
        self.assertNotIn("mt-libs", env["LD_LIBRARY_PATH"])
        self.assertTrue(env["LD_LIBRARY_PATH"].endswith("local-libs"))


class FailureReporting(unittest.TestCase):
    def test_fallback_only_for_device_faults(self):
        import errno
        from lecturedub_zh.common import CommandError, DubError, failure_kind

        for exc, expected in (
            (OSError(errno.ENOSPC, "full"), "disk_full"),
            (OSError(errno.EDQUOT, "full"), "disk_full"),
            (PermissionError("denied"), "permission"),
            (FileNotFoundError("gone"), "io"),
            (MemoryError(), "memory"),
            (CommandError("ffmpeg: No space left on device"), "disk_full"),
            (CommandError("bad stream"), "media"),
            (RuntimeError("CUDA error: out of memory"), "gpu_memory"),
            (RuntimeError("cuBLAS failed: CUBLAS_STATUS_ALLOC_FAILED"), "gpu_memory"),
            (RuntimeError("CUDA driver not available"), "device"),
            (DubError("bad captions"), "input"),
            (DubError("checksum", kind="cache"), "cache"),
            (TypeError("program bug"), "internal"),
        ):
            with self.subTest(exc=exc):
                self.assertEqual(failure_kind(exc), expected)
        for code in (2, 3, 127, -getattr(signal, "SIGKILL", 9), -signal.SIGSEGV, 0xC0000005):
            worker = Mock(return_value=code)
            self.assertEqual(run_device("cuda", True, worker), code)
            worker.assert_called_once_with("cuda")

    def test_reject_changed_source_and_both_editable_inputs(self):
        import tempfile
        from pathlib import Path
        from lecturedub_zh.common import DubError, Job, file_identity, sha, write

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "input.mp4"
            source.write_bytes(b"video")
            job = Job(
                dict(
                    input=str(source),
                    source_stat=file_identity(source),
                    sha256=sha(source),
                    output=folder,
                    run=folder,
                    media={"duration": 5000},
                )
            )
            job.en.write_text("English.")
            job.zh.write_text("中文。")
            write(job.run / "asr.json", dict(english_sha256=sha(job.en)))
            write(job.run / "translate.json", dict(chinese_sha256=sha(job.zh)))
            job.ensure_current()
            for p in (job.en, job.zh, source):
                original = p.read_bytes()
                p.write_bytes(b"x" * len(original))
                with self.subTest(path=p.name):
                    with self.assertRaises(DubError) as raised:
                        job.ensure_current(publish=True)
                    self.assertEqual(raised.exception.kind, "conflict")
                    self.assertEqual(p.read_bytes(), b"x" * len(original))
                    if p == source:
                        with (
                            patch(
                                "lecturedub_zh.common.file_identity",
                                return_value=job.cfg["source_stat"],
                            ),
                            self.assertRaises(DubError),
                        ):
                            job.ensure_current(publish=True)
                p.write_bytes(original)
