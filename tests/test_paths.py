import os
import shutil
from pathlib import Path
import unittest
from unittest.mock import patch
from lecturedub_zh.paths import local_path, explorer_path


class LocalPaths(unittest.TestCase):
    def test_remote_inputs_are_rejected_without_probing_them(self):
        from lecturedub_zh.common import DubError

        for path in (
            r"\\host\share\movie.mp4",
            "//host/share/video",
            "https://example.invalid/a.mp4",
        ):
            with self.subTest(path=path), self.assertRaises(DubError):
                local_path(path)

    def test_tasks_and_exports_stay_outside_managed_storage(self):
        from lecturedub_zh import paths
        from lecturedub_zh.common import DubError
        import tempfile

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            runtime = root / "Runtime"
            runtime.mkdir()
            code = root / "app/engine"
            code.mkdir(parents=True)
            alias = root / "alias"
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(runtime), str(alias))
            else:
                alias.symlink_to(runtime, target_is_directory=True)
            with patch.object(paths, "ROOT", runtime), patch.object(paths, "CODE", code):
                for path in (alias / "packages/output", runtime / "work", code.parent / "nested"):
                    with self.subTest(path=path), self.assertRaises(DubError):
                        paths.destination(path)
                self.assertEqual(paths.destination(root / "Jobs/output"), root / "Jobs/output")

    def test_native(self):
        self.assertIsNone(local_path(None))
        p = Path("中文 & spaces/file.mp4")
        self.assertEqual(local_path(p), p)

    @patch("lecturedub_zh.paths.shutil.which", return_value="/usr/bin/wslpath")
    @patch("lecturedub_zh.paths.command", return_value="/mnt/c/Videos/A & B.mp4\n".encode())
    def test_windows(self, call, _):
        value = r"C:\Videos\A & B.mp4"
        if os.name == "nt":
            self.assertEqual(local_path(value), Path(value))
            call.assert_not_called()
        with patch("lecturedub_zh.paths.os") as host:
            host.name = "posix"
            self.assertEqual(local_path(value), Path("/mnt/c/Videos/A & B.mp4"))
        call.assert_called_once_with(["wslpath", "-u", value])

    @unittest.skipUnless(shutil.which("wslpath"), "only in WSL")
    def test_wsl(self):
        from lecturedub_zh.common import ROOT

        self.assertTrue(local_path(r"C:\Windows").is_dir())
        self.assertIn(ROOT.name, explorer_path(ROOT))
