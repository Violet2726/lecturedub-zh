"""Exercise the folder entry with synthetic unencrypted local tracks only."""

import tempfile
import unittest
from pathlib import Path

from lecturedub_zh.common import ROOT, DubError, ff, record, source_info
from lecturedub_zh.inputs import import_pair, track_files, track_input


class LocalPair(unittest.TestCase):
    def setUp(self):
        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        temporary = tempfile.TemporaryDirectory(dir=ROOT / "work/tmp", prefix="track 中文 & ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / "local"
        self.folder.mkdir()

    def test_track_count_and_header(self):
        with self.assertRaises(DubError):
            track_files(self.folder)
        bad = self.folder / "fake.m4s"
        bad.write_bytes(b"not a media file")
        with self.assertRaises(DubError):
            track_input(bad)
        (self.folder / "second.m4s").touch()
        (self.folder / "third.m4s").touch()
        with self.assertRaises(DubError):
            track_files(self.folder)

    def test_video_audio_and_recovery(self):
        sub = self.folder / "sub"
        sub.mkdir()
        video = sub / "one.m4s"
        audio = sub / "two.m4s"
        ff(
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=25:duration=2",
            "-c:v",
            "libx264",
            "-threads:v",
            2,
            "-f",
            "mp4",
            video,
        )
        ff("-f", "lavfi", "-i", "sine=frequency=250:duration=2", "-c:a", "aac", "-f", "mp4", audio)
        video.write_bytes(b"000000000" + video.read_bytes())
        original = record(video), record(audio)
        (sub / ".ignored").write_text("must not be read")
        target = self.root / "cache"
        dest = import_pair(self.folder, target)
        self.assertEqual(source_info(dest)["duration"], 2000)
        t = dest.stat().st_mtime_ns
        self.assertEqual(import_pair(sub, target), dest)
        self.assertEqual(t, dest.stat().st_mtime_ns)
        dest.write_bytes(b"broken")
        self.assertEqual(source_info(import_pair(self.folder, target))["codec"], "h264")
        self.assertEqual((record(video), record(audio)), original)
        ff("-f", "lavfi", "-i", "sine=frequency=250:duration=5", "-c:a", "aac", "-f", "mp4", audio)
        with self.assertRaisesRegex(DubError, "时长差"):
            import_pair(sub, target)
