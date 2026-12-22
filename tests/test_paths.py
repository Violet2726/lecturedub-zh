import shutil
from pathlib import Path
import unittest
from unittest.mock import patch
from lecturedub_zh.paths import local_path, explorer_path


class LocalPaths(unittest.TestCase):
    def test_native(self):
        self.assertIsNone(local_path(None))
        p = Path("中文 & spaces/file.mp4")
        self.assertEqual(local_path(p), p)

    @patch("lecturedub_zh.paths.shutil.which", return_value="/usr/bin/wslpath")
    @patch("lecturedub_zh.paths.command", return_value="/mnt/c/Videos/A & B.mp4\n".encode())
    def test_windows(self, call, _):
        value = r"C:\Videos\A & B.mp4"
        self.assertEqual(local_path(value), Path("/mnt/c/Videos/A & B.mp4"))
        call.assert_called_once_with(["wslpath", "-u", value])

    @unittest.skipUnless(shutil.which("wslpath"), "only in WSL")
    def test_wsl(self):
        from lecturedub_zh.common import ROOT

        self.assertTrue(local_path(r"C:\Windows").is_dir())
        self.assertIn(ROOT.name, explorer_path(ROOT))
