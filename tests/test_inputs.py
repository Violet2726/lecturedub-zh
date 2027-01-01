"""Exercise the folder entry with synthetic unencrypted local tracks only."""

import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from lecturedub_zh.common import ROOT, DubError, ff, record, source_info
from lecturedub_zh.inputs import import_pair, track_files, track_input


class ReferenceInputs(unittest.TestCase):
    def test_short_lecture_srt_uses_its_own_clock_and_speaker_markup(self):
        from scripts import sample, verify

        captions = (
            b"1\r\n00:02:58,000 --> 00:02:59,000\r\nOutside\r\n\r\n"
            b"2\r\n00:03:00,000 --> 00:03:03,000\r\n>> SPEAKER: Shift x >> 1.\r\n\r\n"
            b"3\r\n00:03:03,500 --> 00:03:05,000\r\n>> Then compare.\r\n"
        )
        lecture = sample.LECTURES["binary"]._replace(checksum=sha256(captions).hexdigest())
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(sample, "DOWNLOADS", Path(directory)),
            patch.dict(sample.LECTURES, binary=lecture),
        ):
            (Path(directory) / "binary.srt").write_bytes(captions)
            self.assertEqual(
                verify.official_cues("binary"), [(300, "Shift x >> 1."), (3800, "Then compare.")]
            )
            self.assertEqual(sample.LECTURES["bayes"].captions("bayes").suffix, ".vtt")

    def test_verified_sparse_sample_and_reference_use_the_same_time_origin(self):
        from scripts import sample, verify

        data = b"index...........media"
        captions = (
            b"WEBVTT\n\n00:02:23.000 --> 00:02:24.000\nBefore\n\n"
            b"00:02:25.000 --> 00:02:26.000\nFirst\n\n"
            b"00:02:28.125 --> 00:02:31.000 align:middle line:90%\nSecond\n\n"
            b"00:03:33.000 --> 00:03:34.000\nAfter\n"
        )
        lecture = sample.LECTURES["linear"]._replace(
            total=len(data),
            regions=tuple((a, b, sha256(data[a:b]).hexdigest()) for a, b in [(0, 5), (16, 21)]),
            checksum=sha256(captions).hexdigest(),
        )

        def segment(a, b, part, target):
            self.assertIs(target, lecture)
            part.write_bytes(data[a:b])

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(sample, "DOWNLOADS", Path(directory)),
            patch.dict(sample.LECTURES, linear=lecture),
            patch.object(sample, "segment", side_effect=segment) as read,
        ):
            vtt = Path(directory) / "linear.vtt"
            vtt.write_bytes(captions)
            sample.download("linear")
            sample.download("linear")
            self.assertEqual(read.call_count, 2)
            self.assertEqual(verify.official_cues("linear"), [(0, "First"), (3015, "Second")])
            raw = Path(directory) / "linear-raw.mp4"
            self.assertEqual(raw.read_bytes(), b"index" + bytes(11) + b"media")
            raw.write_bytes(raw.read_bytes()[:-1])
            sample.download("linear")
            self.assertEqual(read.call_count, 3)
            vtt.write_bytes(captions + b"\n")
            with self.assertRaises(DubError):
                verify.official_cues("linear")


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

    def test_source_change_during_pairing_is_never_cached(self):
        from lecturedub_zh import inputs

        video, audio = self.folder / "0.m4s", self.folder / "1.m4s"
        video.write_bytes(b"video")
        audio.write_bytes(b"audio")
        cache = self.root / "cache"

        def merge(*args):
            args[-1].write_bytes(b"merged")
            video.write_bytes(b"new video")

        with (
            patch.object(
                inputs,
                "describe",
                side_effect=[("video", (str(video), 1, video)), ("audio", (str(audio), 1, audio))],
            ),
            patch.object(inputs, "ff", side_effect=merge),
            self.assertRaisesRegex(DubError, "变化"),
        ):
            import_pair(self.folder, cache)
        self.assertFalse(list(cache.iterdir()))
        self.assertEqual(video.read_bytes(), b"new video")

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
