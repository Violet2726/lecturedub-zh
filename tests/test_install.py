"""Installation checks use a tiny synthetic file and no network."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import assets


class Installer(unittest.TestCase):
    def test_lock_integrity(self):
        paths = set()
        for item in assets.ASSETS:
            path = Path(item["path"])
            self.assertFalse(path.is_absolute())
            self.assertNotIn("..", path.parts)
            self.assertNotIn(path, paths)
            paths.add(path)
            self.assertGreater(item["size"], 0)
            self.assertRegex(item["sha256"], "^[a-f0-9]{64}$")
            for key in ("url", "mirror"):
                if key in item:
                    self.assertTrue(item[key].startswith("https://"))
        self.assertIn(Path("vendor/ffmpeg.tar.xz"), paths)

    def test_verify_never_downloads_and_rejects_corruption(self):
        temp = assets.ROOT / "work/tmp"
        temp.mkdir(exist_ok=True, parents=True)
        with (
            tempfile.TemporaryDirectory(dir=temp) as folder,
            patch.object(assets.subprocess, "run") as external,
        ):
            path = Path(folder) / "mock.dat"
            info = dict(
                path=str(path.relative_to(assets.ROOT)),
                size=3,
                sha256=hashlib.sha256(b"abc").hexdigest(),
            )
            with self.assertRaises(RuntimeError):
                assets.fetch(info, verify=True)
            path.write_bytes(b"abc")
            self.assertEqual(path, assets.fetch(info, verify=True))
            path.write_bytes(b"xyz")
            with self.assertRaises(RuntimeError):
                assets.fetch(info, verify=True)
            external.assert_not_called()
