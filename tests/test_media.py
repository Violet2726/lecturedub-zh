"""Deterministic tests with generated tones. No model weights or network required."""

import os
import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from lecturedub_zh import render
from lecturedub_zh.common import (
    ROOT,
    DubError,
    Job,
    SR,
    ff,
    probe,
    read,
    record,
    source_info,
    write,
)
from lecturedub_zh.render import align, fit, mux, shorten_pauses
from lecturedub_zh.review import publish_review
from lecturedub_zh.separate import extract, separate
from lecturedub_zh.subtitles import Cue, srt
from lecturedub_zh.synthesize import make_plan, wav, available
from scripts.verify import check_frames, mix_sync, verify, video_hash


class Media(unittest.TestCase):
    def test_backing_suppresses_faint_common_bleed_and_preserves_stereo(self):
        from lecturedub_zh.separate import RATE, _backing

        t = np.arange(RATE) / RATE
        voice = (np.sin(t * 251 * 2 * np.pi) * 12000).astype("int16")
        bleed = voice // 128
        side = (np.cos(t * 533 * 2 * np.pi) * 2400).astype("int16")
        bed = np.column_stack((bleed + side, bleed - side))
        clean = _backing(np.column_stack((voice, bed)))
        self.assertLess(np.linalg.norm(clean.mean(1)), 0.4 * np.linalg.norm(bleed))
        np.testing.assert_array_equal(clean[:, 0] - clean[:, 1], 2 * side)
        silent = np.zeros_like(voice)
        np.testing.assert_array_equal(_backing(np.column_stack((silent, bed))), bed)
        # A coincident foreground harmonic is not enough to erase
        # a strong part of the backing, even in a mono recording.
        strong = np.column_stack((voice, voice, voice))
        self.assertLess(
            np.linalg.norm(_backing(strong)[:, 0] - voice), 0.02 * np.linalg.norm(voice)
        )

    def test_stem_assembly_matches_uninterrupted_mask_at_internal_boundaries(self):
        from lecturedub_zh.separate import RATE, _FFT, _backing, _join

        rng = np.random.default_rng(30)
        stem_data = rng.integers(-8192, 8192, (256 * _FFT + 17, 3), dtype="int16")
        stem_data[:, 1:] //= 64
        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="video", output=tmp, run=tmp, media=dict(duration=12000)))
            stem = job.cache / "tracks.flac"
            sf.write(stem, stem_data, RATE)
            _join(job, {stem: record(stem)})
            dry, _ = sf.read(job.voice, dtype="int16")
            bed, rate = sf.read(job.music, dtype="int16")
            self.assertEqual(rate, RATE)
            np.testing.assert_array_equal(dry, stem_data[:, 0])
            np.testing.assert_allclose(bed, _backing(stem_data), atol=1)

    def test_relocated_stem_with_its_own_checksum_is_not_a_valid_block(self):
        from unittest.mock import MagicMock
        from lecturedub_zh import separate as separation

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(separation, "BLOCK", 1000),
            patch.object(separation, "PAD", 50),
            patch.dict("sys.modules", {"torch": MagicMock(), "demucs.hf": MagicMock()}),
            patch.object(separation, "checked_model"),
            patch.object(separation, "cuda_stats", return_value={}),
            patch.object(separation, "_split", side_effect=lambda _, x, device: (x[:, 0], x)),
        ):
            job = Job(dict(input="video", output=tmp, run=tmp, media=dict(duration=50)))
            audio = job.cache / "source.flac"
            sf.write(audio, np.repeat([0.1, -0.2], 2000).reshape(-1, 2), separation.RATE)
            parts, generated, _ = separation._blocks(job, audio, "source")
            self.assertEqual(generated, 2)
            original = [record(p) for p in parts]
            self.assertNotEqual(*original)
            for ext in (".flac", ".json"):
                first, second = (p.with_suffix(ext) for p in parts)
                second.write_bytes(first.read_bytes())
            with self.assertRaises(DubError) as rejected:
                separation._join(job, parts)
            self.assertEqual(rejected.exception.kind, "cache")
            self.assertFalse(job.voice.exists())
            self.assertFalse(job.music.exists())
            self.assertEqual(separation._blocks(job, audio, "source")[1], 1)
            self.assertEqual([record(p) for p in parts], original)
            self.assertEqual(separation._blocks(job, audio, "source")[1], 0)

    def test_excess_pause(self):
        t = np.arange(SR, dtype="float32") / SR
        first = 0.15 * np.cos(2 * np.pi * 240 * t)
        last = 0.12 * np.cos(2 * np.pi * 380 * t)
        track = np.concatenate([first, np.zeros(SR * 5, dtype="float32"), last])
        y = shorten_pauses(track, SR * 3)
        self.assertAlmostEqual(len(y) / SR, 2.36, places=2)
        np.testing.assert_array_equal(first, y[:SR])
        np.testing.assert_array_equal(last, y[-SR:])
        self.assertTrue(np.all(y[SR:-SR] == 0))
        short = np.concatenate([first, np.zeros(SR // 4, dtype="float32"), last])
        np.testing.assert_array_equal(shorten_pauses(short, 3 * SR), short)
        quiet_speech = np.concatenate([first, first * 0.08, last])
        np.testing.assert_array_equal(shorten_pauses(quiet_speech, 2 * SR), quiet_speech)

    def test_lengthening_preserves_both_voiced_regions(self):
        from lecturedub_zh.render import _lengthen_pauses

        t = np.arange(SR, dtype="float32") / SR
        first = 0.15 * np.cos(2 * np.pi * 240 * t)
        last = 0.12 * np.cos(2 * np.pi * 380 * t)
        raw = np.concatenate([first, np.zeros(SR // 8, dtype="float32"), last])
        expanded = _lengthen_pauses(raw, 4 * SR)
        self.assertGreater(len(expanded), len(raw))
        self.assertLessEqual(len(expanded) - len(raw), int(0.11 * SR))
        np.testing.assert_array_equal(expanded[:SR], first)
        np.testing.assert_array_equal(expanded[-SR:], last)
        self.assertFalse(expanded[SR:-SR].any())
        np.testing.assert_array_equal(_lengthen_pauses(raw, 2 * SR), raw)
        soft = np.concatenate([first, 0.08 * first, last])
        np.testing.assert_array_equal(_lengthen_pauses(soft, 6 * SR), soft)
        silence = np.pad(first, (SR, SR))
        np.testing.assert_array_equal(_lengthen_pauses(silence, 5 * SR), silence)

    def test_retime_matches_ffmpeg_without_starting_one_process_per_cue(self):
        t = np.arange(SR + 517, dtype="float32") / SR
        signal = 0.26 * np.sin(2 * np.pi * t * (175 + 45 * t))
        signal[9000:15000] = 0
        for speed in (0.86, 1.17, 2.25):
            with self.subTest(speed=speed):
                factors = "atempo=1.5,atempo=1.5" if speed == 2.25 else f"atempo={speed}"
                raw = ff(
                    "-f",
                    "f32le",
                    "-ar",
                    SR,
                    "-ac",
                    1,
                    "-i",
                    "pipe:0",
                    "-af",
                    factors,
                    "-f",
                    "f32le",
                    "pipe:1",
                    data=np.pad(signal, (0, SR // 32)).astype("<f4").tobytes(),
                )
                with patch.object(render, "ff", side_effect=AssertionError("spawned FFmpeg")):
                    actual = render._retime(signal, speed)
                np.testing.assert_array_equal(actual, np.frombuffer(raw, dtype="<f4"))

    def test_pitch(self):
        for length in (1.0, 2.0, 3.8):
            x = np.sin(2 * np.pi * 260 * np.arange(int(length * SR)) / SR).astype("float32") * 0.20
            y, _ = fit(x, 2 * SR)
            self.assertLessEqual(len(y), SR * 2)
            peak = np.argmax(np.abs(np.fft.rfft(y))) * SR / len(y)
            self.assertLess(abs(peak - 260), 2.0)

    def test_transcode_non_mp4_stream(self):
        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as folder:
            root = Path(folder)
            source = root / "sample.mkv"
            ff(
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=480x270:rate=25:duration=2",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=200:duration=2",
                "-c:v",
                "mpeg2video",
                "-threads:v",
                2,
                "-c:a",
                "pcm_s16le",
                source,
            )
            settings = source_info(source)
            job = Job(
                dict(
                    input=str(source),
                    sha256=record(source)["sha256"],
                    output=folder,
                    run=folder,
                    media=settings,
                    subtitles="bilingual",
                    no_separate=True,
                    keep_original=False,
                    bg_db=-4,
                )
            )
            c = Cue(100, job.duration - 50, "转码测试。")
            job.zh.write_text(srt([c]))
            job.en.write_text(srt([Cue(c.start, c.end, "Encoding test.")]))
            write(job.run / "selected.json", [c.json()])
            write(job.cache / "separate.json", {"key": "test"})
            sf.write(
                job.cache / "mandarin.wav",
                np.sin(2 * np.pi * 380 * np.arange(job.duration * (SR // 1000)) / SR) * 0.1,
                SR,
            )
            result = mux(job)
            self.assertFalse(result["copied_video"])
            self.assertIn(result["backend"], ("nvdec+nvenc", "nvenc", "libx264"))
            self.assertEqual(result["media"]["codec"], "h264")
            ff("-i", job.mp4, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-")

    def test_small_subtitle_strokes_and_missing_ink(self):
        from lecturedub_zh.captions import NOTO, Layout, Page, ass, prepare_files
        from lecturedub_zh.common import DubError

        # Exercise the open-font CI configuration even on a WSL host with Segoe UI.
        fonts = {}
        dejavu = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
        if dejavu.is_file():
            fonts["LECTUREDUB_ZH_EN_FONT"] = str(dejavu)
        if NOTO.is_file():
            fonts["LECTUREDUB_ZH_ZH_FONT"] = str(NOTO)
        with patch.dict(os.environ, fonts):
            layout = Layout(16 / 9, 180)
        pages = [
            Page(i * 1000, i * 1000 + 1000, "第一条。", word, i + 1)
            for i, word in enumerate(("Test one.", "Test two.", "I", "x", "1", "i"))
        ]
        script, _ = ass(layout, pages)
        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as folder:
            root = Path(folder)
            movie = root / "small.mp4"
            prepare_files(root, layout, script)

            def render(content, bg):
                (root / "captions.ass").write_text(content, encoding="utf-8")
                ff(
                    "-f",
                    "lavfi",
                    "-i",
                    f"color=c={bg}:s=320x180:r=25:d={len(pages)}",
                    "-vf",
                    "ass=filename=captions.ass:fontsdir=fonts",
                    "-c:v",
                    "libx264",
                    "-threads:v",
                    2,
                    "-crf",
                    18,
                    movie,
                    cwd=root,
                )
                return check_frames(movie, pages, layout)

            visible = render(script, "0x808080")
            for lang in ("zh", "en"):
                self.assertEqual(visible[lang]["checked"], len(pages))
                self.assertGreaterEqual(visible[lang]["min_pixel_match"], 0.86)
            for tag, background in [(r"\1a&HFF&", "black"), (r"\bord0\shad0", "white")]:
                with self.subTest(tag=tag), self.assertRaisesRegex(DubError, "en .*实帧"):
                    render(script.replace(",EN,,0,0,0,,{", ",EN,,0,0,0,,{" + tag), background)

    def test_upper_caption_fits_anamorphic_picture(self):
        from lecturedub_zh.captions import Layout, Page, ass, prepare_files

        layout = Layout(16 / 9, 360)
        # A line spanning 80% of the display would be clipped if libass
        # assumed the encoded 4:3 pixel grid was the display aspect ratio.
        n = round(0.8 * layout.w / (layout.zh.width("表") * layout.cn_size))
        pages = [Page(0, 1000, "表" * n, "A table.", 1, lift_pct=60)]
        script, _ = ass(layout, pages)
        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as folder:
            root = Path(folder)
            movie = root / "wide.mp4"
            prepare_files(root, layout, script)
            ff(
                "-f",
                "lavfi",
                "-i",
                "color=c=gray:s=480x360:r=24:d=1",
                "-vf",
                "setsar=4/3,ass=filename=captions.ass:fontsdir=fonts",
                "-c:v",
                "libx264",
                "-threads:v",
                2,
                "-crf",
                18,
                movie,
                cwd=root,
            )
            self.assertEqual(probe(movie)["streams"][0]["sample_aspect_ratio"], "4:3")
            pixels = check_frames(movie, pages, layout)
            self.assertGreater(pixels["min_side_px"], 24)
            self.assertGreater(pixels["min_bottom_px"], 180)

    def test_ass_half_ticks_select_the_frames_that_actually_carry_the_ink(self):
        from lecturedub_zh.captions import Layout, Page, ass, prepare_files
        from scripts.verify import frame_numbers

        layout = Layout(16 / 9, 180)
        pages = [
            Page(start, start + 40, "试题。", word, i)
            for i, (start, word) in enumerate(((5, "Circle"), (45, "Square"), (125, "Word")), 1)
        ]
        self.assertEqual(frame_numbers(None, pages, range(0, 320, 40)), [1, 2, 4])
        # Drop the 120 ms frame. 85–125 rounds to [90,130) with no frame,
        # while the next page really is visible at 160 ms.
        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as tmp:
            root = Path(tmp)
            movie = root / "irregular.mp4"
            prepare_files(root, layout, ass(layout, pages)[0])
            ff(
                "-f",
                "lavfi",
                "-i",
                "color=c=gray:s=320x180:r=25:d=0.36",
                "-vf",
                "select='not(eq(n,3))',ass=filename=captions.ass:fontsdir=fonts",
                "-fps_mode",
                "passthrough",
                "-c:v",
                "libx264",
                "-crf",
                18,
                movie,
                cwd=root,
            )
            self.assertEqual(frame_numbers(movie, pages), [1, 2, 3])
            with self.assertRaisesRegex(DubError, "短于一个视频帧"):
                frame_numbers(movie, [Page(85, 125, "空。", "Empty.", 1)])
            pixels = check_frames(movie, pages, layout)
            for lang in ("zh", "en"):
                self.assertEqual(pixels[lang]["checked"], len(pages))

    def test_many_caption_anchors_do_not_exceed_the_filter_parser_depth(self):
        from scripts.verify import _selector

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "anchors.vf"
            ids = range(0, 660, 2)
            path.write_text("select='" + _selector(ids) + "'")
            result = ff(
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=16x16:r=30:d=22",
                "-/vf",
                path,
                "-fps_mode",
                "passthrough",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "pipe:1",
            )
            expected = ff(
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=16x16:r=30:d=22",
                "-vf",
                "select='not(mod(n,2))'",
                "-fps_mode",
                "passthrough",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "pipe:1",
            )
            self.assertEqual(len(result), 16 * 16 * len(ids))
            self.assertEqual(result, expected)

    def test_speaker_windows_retain_original_cue_ids_and_unrounded_statistics(self):
        from scripts.verify import _speaker_report

        rows = [
            dict(index=3, start=7600, end=9600, fitted_ms=2070),
            dict(index=6, start=19500, end=22000, fitted_ms=2450),
        ]
        scores = [(0.74996, 0.6, 0.4), (0.82006, 0.58, 0.3)]
        data = _speaker_report(rows, scores)
        self.assertEqual(data["segments"], 2)
        self.assertEqual(data["original_to_reference"]["p50"], 0.785)
        self.assertEqual(data["dubbed_to_reference"]["p50"], 0.59)
        self.assertEqual([r["index"] for r in data["lines"]], [3, 6])
        self.assertEqual(
            data["lines"][1],
            dict(
                index=6,
                start_ms=19500,
                original_ms=2500,
                fitted_ms=2450,
                original_to_reference=0.8201,
                dubbed_to_reference=0.58,
                paired=0.3,
            ),
        )
        with self.assertRaises(ValueError):
            _speaker_report(rows, scores[:1])

    def test_audio_windows_overlap_skip_and_run_past_the_final_frame(self):
        from lecturedub_zh.common import DubError
        from scripts.verify import audio_windows

        rate = 16000
        source = np.random.default_rng(6).normal(0, 0.1, (rate * 9, 2)).astype("float32")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "speech.wav"
            sf.write(path, source, rate, subtype="FLOAT")
            ranges = [(-20, 20), (-10, 100), (10, 200), (rate * 8, rate * 9 + 11)]
            levels = {}
            blocks = list(audio_windows(path, ranges, channels=2, levels=levels))
            expected = np.pad(source, ((20, 11), (0, 0)))
            for block, (start, end) in zip(blocks, ranges, strict=True):
                np.testing.assert_array_equal(block, expected[start + 20 : end + 20])
            self.assertAlmostEqual(levels["peak"], float(np.max(np.abs(source))))
            self.assertAlmostEqual(
                levels["dbfs"], 10 * np.log10(np.mean(source**2, dtype="float64")), 6
            )
            with self.assertRaisesRegex(DubError, "提前结束"):
                list(audio_windows(path, [(0, rate * 10)]))
            with self.assertRaisesRegex(DubError, "时间窗"):
                list(audio_windows(path, [(3000, 4500), (2500, 2700)]))

    def test_ebu_meter_keeps_peak_in_partial_tail_and_does_not_pad_loudness(self):
        from scripts.verify import programme_levels

        rate = 48000
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "speech.wav"
            body = 0.1 * np.sin(2 * np.pi * 1000 * np.arange(rate) / rate)
            sf.write(path, body, rate, subtype="FLOAT")
            steady = programme_levels(path)
            self.assertAlmostEqual(steady["integrated_lufs"], -23, delta=0.15)
            self.assertAlmostEqual(steady["true_peak_dbtp"], -20, delta=0.15)
            tail = np.zeros(rate // 10 - 1)
            tail[-1] = 0.95
            sf.write(path, np.r_[body, tail], rate, subtype="FLOAT")
            mixed = programme_levels(path)
            self.assertEqual(mixed["integrated_lufs"], steady["integrated_lufs"])
            self.assertAlmostEqual(mixed["true_peak_dbtp"], -0.45, delta=0.15)

    def test_long_asr_reads_blocks_and_checks_caches(self):
        from lecturedub_zh.recognize import _recognize
        from lecturedub_zh.common import read

        rate = 16000
        with tempfile.TemporaryDirectory() as tmp:
            job = Job(dict(input="none", run=tmp, output=tmp, media={"duration": 720000}))
            with sf.SoundFile(job.asr_wav, "w", rate, 1, subtype="PCM_16") as audio:
                audio.seek(720 * rate - 1)
                audio.write(np.zeros(1, dtype="float32"))
            original = sf.SoundFile.read
            sizes = []

            def tracked(handle, frames=-1, *args, **kwargs):
                self.assertTrue(0 < frames <= 340 * rate)
                sizes.append(frames)
                return original(handle, frames, *args, **kwargs)

            with (
                patch("soundfile.SoundFile.read", tracked),
                patch("lecturedub_zh.speech_backend.model", side_effect=AssertionError),
            ):
                self.assertEqual(_recognize(job, "recording"), ([], 3))
                self.assertEqual(sum(n > 30 * rate for n in sizes), 3)
                sizes.clear()
                self.assertEqual(_recognize(job, "recording"), ([], 0))
                self.assertEqual(sizes, [30 * rate] * 2)
                part = job.cache / "asr/0001.json"
                write(
                    part,
                    {**read(part), "words": [{"text": "bogus", "start": 310000, "end": 311000}]},
                )
                self.assertEqual(_recognize(job, "recording"), ([], 1))

    def test_video_origin_vfr_and_audio_offsets(self):
        from scripts.verify import check_timing

        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        for video, audio, base in ((0.32, 0, 0), (0, 0.24, 0), (0, 0, 2.8)):
            with (
                self.subTest(video=video, audio=audio, origin=base),
                tempfile.TemporaryDirectory(dir=ROOT / "work/tmp") as name,
            ):
                root = Path(name)
                src = root / "offset.mkv"
                ff(
                    "-itsoffset",
                    video,
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=s=480x270:r=25:d=4",
                    "-itsoffset",
                    audio,
                    "-f",
                    "lavfi",
                    "-i",
                    "aevalsrc='0.25*sin(2*PI*400*t)*between(t,1,1.1)':s=32000:d=4",
                    "-vf",
                    "select='not(mod(n,3))+between(n,30,70)',setsar=4/3",
                    "-c:v",
                    "libx264",
                    "-threads:v",
                    2,
                    "-fps_mode",
                    "passthrough",
                    "-c:a",
                    "pcm_s16le",
                    "-output_ts_offset",
                    base,
                    src,
                )
                info = source_info(src)
                self.assertEqual(info["duration"], 4000)
                self.assertEqual(info["offset"], round((audio - video) * 1000))
                self.assertAlmostEqual(info["aspect"], (480 / 270) * 4 / 3)
                job = Job(
                    dict(
                        input=str(src),
                        output=name,
                        run=name,
                        media=info,
                        sha256=record(src)["sha256"],
                        no_separate=True,
                        subtitles="existing",
                        keep_original=True,
                        bg_db=-4,
                    )
                )
                extract(job)
                sample, rate = sf.read(job.cache / "source.flac", dtype="float32")
                self.assertEqual(len(sample), 4 * rate)
                self.assertAlmostEqual(
                    np.flatnonzero(abs(sample[:, 0]) > 0.04)[0] / rate,
                    1 + audio - video,
                    delta=0.002,
                )
                cue = Cue(200, 3300, "画面同步。")
                job.zh.write_text(srt([cue]))
                job.en.write_text(srt([Cue(cue.start, cue.end, "In sync.")]))
                write(job.run / "selected.json", [cue.json()])
                write(job.cache / "separate.json", {"key": "test"})
                sf.write(job.cache / "mandarin.wav", np.sin(np.arange(4 * SR) * 0.04) * 0.2, SR)
                for mode in ("existing", "bilingual"):
                    job.cfg["subtitles"] = mode
                    result = mux(job)
                    self.assertEqual(result["media"]["stream_start_ms"], [0.0, 0.0, 0.0])
                    self.assertEqual(result["copied_video"], mode == "existing")
                    times, summary = check_timing(job)
                    self.assertEqual(summary["frames"], 61)
                    self.assertLessEqual(summary["max_abs_error_ms"], 1)
                    self.assertEqual(set(np.round(np.diff(times)).astype(int)), {40, 80, 120})
                    self.assertAlmostEqual(source_info(job.mp4)["aspect"], info["aspect"], places=4)
                # Already normalized timestamps must not receive the source
                # offset or its leading decode-time correction a second time.
                picture = video_hash(job.mp4)
                job.cfg["keep_original"] = False
                self.assertEqual(mux(job)["backend"], "remux")
                np.testing.assert_array_equal(check_timing(job)[0], times)
                job.cfg["keep_original"] = True
                result = mux(job)
                self.assertEqual(result["backend"], "remux")
                self.assertEqual(result["media"]["stream_start_ms"], [0.0, 0.0, 0.0])
                self.assertEqual(video_hash(job.mp4), picture)
                np.testing.assert_array_equal(check_timing(job)[0], times)

    def test_detect_real_mix_delay(self):
        rng = np.random.default_rng(45)
        source = np.zeros(4 * SR, dtype="float32")
        source[SR : 3 * SR] = rng.normal(0, 0.05, 2 * SR)
        delay = SR // 10
        late = np.pad(source[:-delay], (delay, 0))
        stereo = np.repeat(late, 2)
        result = mix_sync(source, stereo, [{"start": 1000, "speech_end": 3000}])
        self.assertAlmostEqual(result["offset_ms"]["p50"], 100.0, places=2)
        self.assertGreater(result["normalized_correlation"]["min"], 0.999)

    def test_mux_and_repair(self):
        (ROOT / "work" / "tmp").mkdir(exist_ok=True, parents=True)
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "work" / "tmp", prefix="中文 空格 ")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        src = root / "片 段.mp4"
        ff(
            "-f",
            "lavfi",
            "-i",
            "color=size=320x180:rate=25:duration=5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=270:duration=5",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            src,
        )
        job = Job(
            dict(
                input=str(src),
                sha256=record(src)["sha256"],
                output=str(root),
                run=str(root),
                media=source_info(src),
                subtitles="bilingual",
                no_separate=True,
                keep_original=True,
                bg_db=-6,
            )
        )
        self.assertFalse(extract(job)["cached"])
        self.assertTrue(extract(job)["cached"])
        self.assertFalse(separate(job)["cached"])
        self.assertTrue(separate(job)["cached"])
        write(job.cache / "reference.json", {"file": {"sha256": "test"}})
        job.cache_dir("tts")
        job.en.write_text(srt([Cue(200, 2200, "Test one."), Cue(2300, 4800, "Test two.")]))
        job.zh.write_text(srt([Cue(200, 2200, "第一条。"), Cue(2300, 4800, "第二条。")]))
        rows = make_plan(job)
        for i, row in enumerate(rows):
            p = wav(job, row)
            # A steady tone is periodic, so a shift by any whole number of
            # cycles is indistinguishable. Sweep both pitch and amplitude.
            sec = np.arange(3 * SR) / SR
            phase = 2 * np.pi * ((275 + 100 * i) * sec + 38 * sec**2)
            x = (np.sin(phase) * (0.18 + 0.06 * np.sin(11 * sec))).astype("float32")
            sf.write(p, x, SR)
            write(
                p.with_suffix(".json"),
                dict(
                    audio=record(p),
                    ms=3000,
                    key=row["key"],
                    spoken=row["spoken"],
                    take=row["take"],
                    limit=False,
                ),
            )
        write(job.run / "selected.json", rows)
        self.assertEqual(align(job)["generated"], 2)
        self.assertTrue(align(job)["cached"])
        timeline = job.cache / "mandarin.wav"
        original_audio = record(timeline)
        timeline.unlink()

        def damage_after_alignment(label, n, total):
            if n == total:
                clip = next((job.cache / "aligned").glob("*.wav"))
                with clip.open("r+b") as audio:
                    audio.seek(1000)
                    audio.write(b"changed audio")

        with (
            patch.object(render, "progress", damage_after_alignment),
            self.assertRaises(DubError) as rejected,
        ):
            align(job)
        self.assertEqual(rejected.exception.kind, "cache")
        self.assertFalse(timeline.exists())
        self.assertEqual(align(job)["generated"], 1)
        self.assertEqual(record(timeline), original_audio)
        aligned = next((job.cache / "aligned").glob("*.wav"))
        details = aligned.with_suffix(".json")
        info = read(details)
        info["speed"] = 9.0
        write(details, info)
        self.assertEqual(align(job)["generated"], 1)
        self.assertLess(read(details)["speed"], 4)
        aligned.write_bytes(b"broken")
        self.assertEqual(align(job)["generated"], 1)
        result = mux(job)
        self.assertFalse(result["cached"])
        self.assertEqual(result["max_lines"], 2)
        self.assertEqual(result["unpaired"], [])
        self.assertTrue(result["copied_original"])
        self.assertTrue(mux(job)["cached"])
        publish_review(job, "mux")
        checks = verify(job)
        self.assertTrue(checks["original_audio_identical"])
        self.assertFalse(checks["video_payload_identical"])
        self.assertEqual(checks["voiced_lines"], 2)
        for lang in ("zh", "en"):
            self.assertEqual(checks["captions"]["pixels"][lang]["checked"], 2)
        tracks = probe(job.mp4)["streams"]
        self.assertEqual([s["codec_type"] for s in tracks], ["video", "audio", "audio"])
        # A synthetic tone has no declared language. Explicit English sources
        # are checked separately against the actual selected and decoded track.
        self.assertEqual(probe(src)["streams"][1]["tags"]["language"], "und")
        self.assertEqual([s["tags"]["language"] for s in tracks[1:]], ["zho", "und"])
        self.assertEqual(tracks[0]["codec_name"], "h264")
        with sf.SoundFile(job.cache / "mandarin.wav") as prepared:
            self.assertEqual(len(prepared), 5 * SR)
        # A changed recording with identical on-screen captions needs no
        # video encoder. Verify both that the audio changed and that the
        # original recording was carried over from the source.
        video = video_hash(job.mp4)
        # A gain policy change must invalidate the mix alone, even when
        # this particular waveform never reaches the limiter.
        with patch.object(render, "LIMITER", "alimiter=limit=0.65:level=0:latency=1"):
            self.assertEqual(mux(job)["backend"], "remux")
            self.assertTrue(mux(job)["cached"])
            self.assertEqual(video_hash(job.mp4), video)
        self.assertEqual(mux(job)["backend"], "remux")
        self.assertEqual(video_hash(job.mp4), video)
        prior = record(job.mp4)
        voice = wav(job, rows[0])
        audio, sr = sf.read(voice, dtype="float32")
        sf.write(voice, -audio, sr)
        write(
            voice.with_suffix(".json"),
            dict(
                audio=record(voice),
                ms=3000,
                key=rows[0]["key"],
                spoken=rows[0]["spoken"],
                take=rows[0]["take"],
                limit=False,
            ),
        )
        self.assertEqual(align(job)["generated"], 1)
        self.assertEqual(mux(job)["backend"], "remux")
        self.assertEqual(video_hash(job.mp4), video)
        self.assertNotEqual(record(job.mp4), prior)
        publish_review(job, "mux")
        updated = verify(job)
        self.assertTrue(updated["original_audio_identical"])
        self.assertEqual(updated["decoded_mix_sync"]["abs_offset_ms"]["max"], 0)

        before = record(job.mp4)
        validate = render._validate
        layout_path = job.path / "subtitle-layout.json"

        def change_layout(path, task):
            write(layout_path, [{"first": 1, "last": 1, "lift_pct": 5}])
            return validate(path, task)

        job.cfg["keep_original"] = False
        with patch.object(render, "_validate", side_effect=change_layout):
            with self.assertRaisesRegex(DubError, "布局已变化"):
                mux(job)
        self.assertEqual(before, record(job.mp4))
        self.assertTrue(layout_path.is_file())
        moved = mux(job)
        self.assertNotEqual(moved["backend"], "remux")
        self.assertNotEqual(video_hash(job.mp4), video)
        layout_path.unlink()
        job.cfg["keep_original"] = True
        self.assertNotEqual(mux(job)["backend"], "remux")
        self.assertEqual(video_hash(job.mp4), video)
        zh_audio = record(job.cache / "mandarin.wav")
        job.en.write_text(job.en.read_text().replace("Test one.", "First sample."))

        with self.assertRaises(DubError):
            publish_review(job, "mux")
        self.assertTrue(align(job)["cached"])
        changed = mux(job)
        self.assertFalse(changed["cached"])
        self.assertNotEqual(changed["backend"], "remux")
        self.assertNotEqual(video_hash(job.mp4), video)
        self.assertEqual(zh_audio, record(job.cache / "mandarin.wav"))
        self.assertTrue(mux(job)["cached"])
        job.mp4.write_bytes(b"broken")
        repaired = mux(job)
        self.assertFalse(repaired["cached"])
        self.assertNotEqual(repaired["backend"], "remux")
        self.assertNotIn("remux", [r["backend"] for r in repaired["fallbacks"]])
        job.cfg["subtitles"] = "existing"
        self.assertFalse(mux(job)["cached"])
        self.assertTrue(mux(job)["cached"])
        publish_review(job, "mux")
        checks = verify(job)
        self.assertTrue(checks["video_payload_identical"])
        self.assertEqual(checks["subtitle_tracks"], 0)
        self.assertIsNone(checks["captions"])
        job.cfg["no_separate"] = False
        job.cfg["keep_original"] = False
        sf.write(job.music, np.zeros((44100 * 5, 2)), 44100)
        with self.assertRaisesRegex(DubError, "background.flac"):
            mux(job)
        write(job.cache / "separate.json", {"key": "synthetic", "background": record(job.music)})
        job.cfg["bg_db"] = -4
        self.assertFalse(mux(job)["cached"])
        ff("-i", job.mp4, "-map", "0:v", "-map", "0:a", "-f", "null", "-")
        self.assertTrue(available(job, rows[0]))
        wav(job, rows[0]).write_bytes(b"broken")
        self.assertFalse(available(job, rows[0]))


class MediaIntegrity(unittest.TestCase):
    def test_packet_scan_requires_a_complete_count_and_valid_clock_rows(self):
        from io import BytesIO
        from contextlib import nullcontext
        from lecturedub_zh.common import video_packets

        def packets(stdout):
            with patch("lecturedub_zh.common._stream", return_value=nullcontext(BytesIO(stdout))):
                return list(video_packets(Path("sample.ts")))

        row = b"packet,0.04,N/A,0.04,K__,MPEGTS Stream ID,224\r\n"
        discard = b"packet,-0.04,-0.08,0.04,_D_\n"
        for broken in (
            b"",
            row,
            row + b"stream,0,2\n",
            b"packet,0,1\nstream,0,1\n",
            row + b"stream,0,1\n" + row,
            row + b"stream,0,N/A\n",
        ):
            with self.subTest(stdout=broken), self.assertRaises(DubError):
                packets(broken)
        self.assertEqual(
            packets(discard + row + b"program,stream,0,2\nstream,0,2\n"), [(0.04, None, 0.04)]
        )

    def two_tones(self, first, second, default, *, ext="mp4", codec="aac"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        video = root / ("多音轨." + ext)
        ff(
            "-f",
            "lavfi",
            "-i",
            "color=s=320x180:r=25:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=f=310:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=f=790:d=2",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-c:a",
            codec,
            "-metadata:s:a:0",
            "language=" + first,
            "-metadata:s:a:1",
            "language=" + second,
            "-disposition:a:0",
            "default" if default == 0 else "0",
            "-disposition:a:1",
            "default" if default == 1 else "0",
            video,
        )
        return Job(
            dict(
                input=str(video),
                output=str(root),
                run=str(root),
                media=source_info(video),
                keep_original=True,
                no_separate=True,
                sha256=record(video)["sha256"],
            )
        )

    def frequency(self, file, stream="0:a:0"):
        pcm = np.frombuffer(
            ff("-i", file, "-map", stream, "-ac", 1, "-ar", 8000, "-t", 1, "-f", "f32le", "pipe:1"),
            dtype="<f4",
        )
        self.assertEqual(len(pcm), 8000)
        return int(np.abs(np.fft.rfft(pcm)).argmax())

    def test_changed_audio_between_producer_and_consumer_does_not_poison_the_cache(self):
        from lecturedub_zh.reference import reference
        from lecturedub_zh.recognize import asr

        def replace(track):
            previous = track.stat()
            if track.suffix == ".wav":
                data = bytearray(track.read_bytes())
                data[1024:3072] = bytes(b ^ 0x12 for b in data[1024:3072])
                track.write_bytes(data)
            else:
                samples, rate = sf.read(track)
                sf.write(track, samples * 0.6, rate, subtype="PCM_16")
            os.utime(track, ns=(previous.st_atime_ns, previous.st_mtime_ns))

        for changed in ("source.flac", "voice.wav", "speech16.wav"):
            with self.subTest(name=changed):
                job = self.two_tones("fra", "eng", 1)
                job.cfg.update(
                    reference=None, english=[Cue(20, 1950, "Listen to the signal.").json()]
                )
                extract(job)
                if changed != "source.flac":
                    separate(job)
                if changed == "voice.wav":
                    asr(job)
                path = job.cache / changed
                size = path.stat().st_size
                replace(path)
                if path.suffix == ".wav":
                    self.assertEqual(path.stat().st_size, size)
                consumer = {"source.flac": separate, "voice.wav": reference, "speech16.wav": asr}
                with self.assertRaises(DubError) as rejected:
                    consumer[changed](job)
                self.assertEqual(rejected.exception.kind, "cache")
                self.assertIn(changed, str(rejected.exception))
                self.assertFalse(job.reference.exists())

    def test_mux_binds_the_actual_background_and_reencoded_source(self):
        (ROOT / "work/tmp").mkdir(exist_ok=True, parents=True)
        for backing in (True, False):
            with self.subTest(background=backing):
                job = self.two_tones("fra", "eng", 1, ext="mkv", codec="flac")
                job.cfg.update(
                    no_separate=not backing,
                    keep_original=not backing,
                    subtitles="existing",
                    bg_db=0,
                )
                self.assertFalse(job.info["copy_audio"])
                extract(job)
                cue = Cue(100, 1750, "信号。")
                job.zh.write_text(srt([cue]))
                write(job.run / "selected.json", [cue.json()])
                sf.write(job.cache / "mandarin.wav", np.zeros(2 * SR), SR)
                source = job.cache / "source.flac"
                job.music.write_bytes(source.read_bytes())
                tag = job.cache / "separate.json"
                write(tag, {"key": "same separation", "background": record(job.music)})
                track = job.music if backing else source
                original = track.read_bytes()
                other = np.sin(2 * np.pi * 410 * np.arange(2 * 44100) / 44100) * 0.1
                sf.write(track, other, 44100)
                changed = track.read_bytes()
                with self.assertRaises(DubError) as rejected:
                    mux(job)
                self.assertEqual(rejected.exception.kind, "cache")
                self.assertFalse(job.mp4.exists())
                track.write_bytes(original)
                self.assertFalse(mux(job)["cached"])
                self.assertTrue(mux(job)["cached"])
                previous = record(job.mp4)
                track.write_bytes(changed)
                if backing:
                    write(tag, {"key": "same separation", "background": record(track)})
                else:
                    write(
                        job.cache / "extract.json",
                        {"key": "new extraction", "source": record(track)},
                    )
                self.assertFalse(mux(job)["cached"])
                self.assertNotEqual(record(job.mp4), previous)
                self.assertEqual(self.frequency(job.mp4, "0:a:0" if backing else "0:a:1"), 410)

    def test_audio_choice_and_metadata_across_real_containers(self):
        for first, second, default, expected, ext, codec in (
            ("fra", "eng", 1, 1, "mp4", "aac"),
            ("zho", "eng", 0, 1, "mp4", "aac"),
            ("eng", "eng", 1, 1, "mp4", "aac"),
            ("fra", "jpn", 1, 1, "mp4", "aac"),
            ("und", "und", 1, 1, "mp4", "aac"),
            ("zho", "fra", 0, 0, "mp4", "aac"),
            ("spa", "en-US", 0, 1, "mkv", "flac"),
            ("deu", "jpn", 0, 0, "mkv", "flac"),
        ):
            with self.subTest(languages=(first, second), default=default, container=ext):
                job = self.two_tones(first, second, default, ext=ext, codec=codec)
                self.assertEqual(job.info["audio"], expected + 1)
                extract(job)
                tone = (310, 790)[expected]
                self.assertEqual(self.frequency(job.cache / "source.flac"), tone)
                sf.write(job.cache / "mandarin.wav", np.zeros(2 * SR), SR)
                render._encode(job, job.mp4, "copy", job.path, False)
                self.assertEqual(self.frequency(job.mp4, "0:a:1"), tone)
                tracks = probe(job.mp4)["streams"]
                language = (first, second)[expected]
                if language == "en-US":
                    language = "eng"
                self.assertEqual(tracks[2]["tags"]["language"], language)
                self.assertEqual(job.info["audio_ordinal"], expected)
                self.assertEqual(job.info["audio_language"], language)
                media = render._validate(job.mp4, job)
                self.assertLessEqual(abs(media["original_ms"] - 2000), 70)
                self.assertLessEqual(abs(media["audio_ms"] - 2000), 70)
                tracks[2]["tags"]["language"] = "und" if language != "und" else "eng"
                with self.assertRaises(DubError):
                    render.validate_tracks(dict(streams=tracks), job)

    def test_operator_can_override_tied_and_mislabelled_originals(self):
        from lecturedub_zh import cli, studio

        for tags, ext, codec in ((("eng", "eng"), "mp4", "aac"), (("eng", "und"), "mkv", "flac")):
            with self.subTest(tags=tags):
                job = self.two_tones(*tags, 0, ext=ext, codec=codec)
                summary = studio.dispatch(dict(op="probe", input=str(job.source)))
                self.assertEqual(summary["audio_ordinal"], 0)
                self.assertEqual([s["language"] for s in summary["audio_tracks"]], list(tags))
                self.assertTrue(summary["audio_tracks"][0]["default"])
                self.assertFalse(summary["audio_tracks"][1]["default"])
                cfg = cli.finalize_config(
                    cli.parser().parse_args(
                        [
                            str(job.source),
                            "--audio-track",
                            "2",
                            "--keep-original",
                            "--no-separate",
                            "-o",
                            str(job.path / "override"),
                        ]
                    )
                )
                selected = Job(cfg)
                self.assertNotIn("audio_tracks", selected.info)
                self.assertEqual(selected.info["audio_ordinal"], 1)
                self.assertEqual(selected.info["audio_language"], tags[1])
                self.assertEqual(selected.info["audio"], 2)
                extract(selected)
                self.assertEqual(self.frequency(selected.cache / "source.flac"), 790)
                sf.write(selected.cache / "mandarin.wav", np.zeros(2 * SR), SR)
                render._encode(selected, selected.mp4, "copy", selected.path, False)
                self.assertEqual(self.frequency(selected.mp4, "0:a:1"), 790)
                render._validate(selected.mp4, selected)

    def test_explicit_audio_must_exist_and_recompute_selected_stream_clock(self):
        from lecturedub_zh.common import _source_info

        job = self.two_tones("eng", "eng", 0)
        meta = probe(job.source)
        second = meta["streams"][2]
        second.update(index=4, start_time="0.175")
        second["tags"]["title"] = "   Lecturer\n(backup)  "
        chosen = _source_info(job.source, meta, 2)
        self.assertEqual((chosen["audio"], chosen["audio_ordinal"], chosen["offset"]), (4, 1, 175))
        self.assertEqual(chosen["audio_tracks"][1]["title"], "Lecturer (backup)")
        self.assertFalse(chosen["copy_audio"])
        for which in (0, -1, 3, True, 2.0, "2"):
            with self.subTest(which=which), self.assertRaises(DubError) as caught:
                _source_info(job.source, meta, which)
            self.assertEqual(caught.exception.kind, "media")

    def test_identical_clocks_do_not_reuse_another_source_track(self):
        job = self.two_tones("eng", "eng", 0)
        self.assertFalse(extract(job)["cached"])
        self.assertEqual(self.frequency(job.cache / "source.flac"), 310)
        job.info["audio"] = 2
        self.assertFalse(extract(job)["cached"])
        self.assertEqual(self.frequency(job.cache / "source.flac"), 790)
        self.assertTrue(extract(job)["cached"])

    def test_main_track_beats_commentary_and_malformed_track_indexes_are_rejected(self):
        from lecturedub_zh.common import _source_info

        job = self.two_tones("eng", "eng", 0)
        meta = probe(job.source)
        meta["streams"][1]["disposition"]["comment"] = 1
        self.assertEqual(_source_info(job.source, meta)["audio"], 2)
        meta["streams"][2]["index"] = 1
        with self.assertRaises(DubError):
            _source_info(job.source, meta)

    def test_timeline_header_limit_is_checked_before_allocating_a_job(self):
        import io
        import struct
        import wave
        from lecturedub_zh import cli

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        source = root / "long.mp4"
        source.write_bytes(b"container")
        maximum = ((1 << 32) - 1 - 36) // (SR // 1000 * 2)

        def header(ms):
            # The wave writer emits the real RIFF header on its first write.
            # No multi-gigabyte fixture is needed to exercise the exact bound.
            with wave.open(io.BytesIO(), "wb") as writer:
                writer.setparams((1, 2, SR, ms * (SR // 1000), "NONE", "not compressed"))
                writer.writeframesraw(bytes(2))

        header(maximum)
        with self.assertRaises(struct.error):
            header(maximum + 1)

        def config(ms):
            args = cli.parser().parse_args([str(source), "-o", str(root / "job")])
            with patch.object(cli, "source_info", return_value=dict(duration=ms)):
                return cli.finalize_config(args)

        with self.assertRaisesRegex(DubError, "WAV"):
            config(maximum + 1)
        self.assertFalse((root / "job").exists())
        self.assertEqual(config(maximum)["media"]["duration"], maximum)

    def test_two_audio_tracks_are_independent(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "short-second-track.mp4"
        ff(
            "-f",
            "lavfi",
            "-i",
            "color=s=320x180:r=25:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=300:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=500:duration=1",
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-metadata:s:a:0",
            "language=zho",
            "-metadata:s:a:1",
            "language=eng",
            "-disposition:a:0",
            "default",
            "-disposition:a:1",
            "0",
            path,
        )
        info = source_info(path)
        self.assertEqual(info["duration"], 3000)
        job = Job(
            dict(
                input=str(path),
                output=str(path.parent),
                run=str(path.parent),
                media=info,
                keep_original=True,
            )
        )
        with self.assertRaisesRegex(DubError, "eng|英文") as blocked:
            render._validate(path, job)
        self.assertEqual(blocked.exception.kind, "media")

        meta = probe(path)
        english = meta["streams"][2]
        english["duration"] = "3.0"
        self.assertEqual(render.validate_tracks(meta, job)["original_ms"], 3000)
        for track in meta["streams"]:
            for value in ("N/A", None, "", "NaN", "-1"):
                with (
                    self.subTest(track=track["index"], value=value),
                    patch.dict(track, duration=value),
                    self.assertRaises(DubError),
                ):
                    render.validate_tracks(meta, job)
        with patch.dict(english, start_time="0.015"), self.assertRaises(DubError):
            render.validate_tracks(meta, job)

    def test_source_uses_packet_end_when_duration_unknown(self):
        video = dict(
            index=0,
            codec_type="video",
            width=1280,
            height=720,
            codec_name="h264",
            duration="N/A",
            start_time="1.5",
            avg_frame_rate="25/1",
        )
        audio = dict(
            index=1, codec_type="audio", codec_name="aac", duration="3.4", start_time="1.5"
        )
        meta = dict(streams=[video, audio], format=dict(duration="N/A", start_time="1.5"))
        with (
            patch("lecturedub_zh.common.probe", return_value=meta),
            patch(
                "lecturedub_zh.common.video_packets",
                return_value=[(1.5, None, 0.04), (4.96, None, 0)],
            ),
        ):
            result = source_info(Path("video.mkv"))
            self.assertEqual(result["duration"], 3500)
            self.assertFalse(result["copy_audio"])
            audio["duration"] = "3.5"
            self.assertTrue(source_info(Path("video.mkv"))["copy_audio"])

    def test_optional_probe_values_and_bad_required_fields(self):
        video = dict(
            index=0,
            codec_type="video",
            width=1280,
            height=720,
            codec_name="h264",
            duration="2.5",
            sample_aspect_ratio="N/A",
        )
        audio = dict(index=1, codec_type="audio", codec_name="aac")
        for field, track in (("nb_frames", video), ("duration", audio), ("start_time", video)):
            with (
                self.subTest(field=field),
                patch.dict(track, {field: "N/A"}),
                patch(
                    "lecturedub_zh.common.probe",
                    return_value=dict(streams=[video, audio], format={}),
                ),
            ):
                info = source_info(Path("video.mkv"))
                self.assertEqual(
                    (info["duration"], info["frames"], info["copy_audio"]), (2500, 0, False)
                )
        for change in (
            dict(width=-10),
            dict(height="NaN"),
            dict(sample_aspect_ratio="1:0"),
            dict(duration="inf"),
            dict(side_data_list=[{"rotation": "NaN"}]),
        ):
            with (
                self.subTest(change=change),
                patch(
                    "lecturedub_zh.common.probe",
                    return_value=dict(streams=[{**video, **change}, audio], format={}),
                ),
            ):
                with self.assertRaises(DubError) as failure:
                    source_info(Path("video.mkv"))
                self.assertEqual(failure.exception.kind, "media")


if __name__ == "__main__":
    unittest.main()
