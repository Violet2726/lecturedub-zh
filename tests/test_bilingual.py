"""Caption layout and display-only edits without speech models."""

import unittest
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from lecturedub_zh.captions import (
    Layout,
    Page,
    apply_layout,
    ass,
    paired,
    _avoid_text,
    _blank_strips,
    _board_marks,
    _screen_text,
    _text_bands,
)
from lecturedub_zh.cli import parser
from lecturedub_zh.common import DubError
from lecturedub_zh.subtitles import Cue


class Bilingual(unittest.TestCase):
    def test_default_and_opt_out(self):
        self.assertEqual(parser().parse_args(["sample.mp4"]).subtitles, "bilingual")
        self.assertEqual(
            parser().parse_args(["sample.mp4", "--subtitles", "existing"]).subtitles, "existing"
        )

    def test_chinese_timeline_is_authoritative(self):
        lines = list(paired([Cue(200, 2100, "开始。")], [Cue(0, 2200, "Let's begin.")]))
        self.assertEqual(lines, [Page(200, 2100, "开始。", "Let's begin.", 1)])

    def test_equal_counts_can_hide_a_merge_and_a_split(self):
        en = [Cue(0, 1000, "One."), Cue(1000, 2000, "Two."), Cue(2000, 4000, "Three.")]
        zh = [Cue(0, 2000, "一二"), Cue(2000, 3000, "第"), Cue(3000, 4000, "三")]
        self.assertEqual([p.en for p in paired(zh, en)], ["One. Two.", "Three.", "Three."])
        self.assertFalse(list(paired([Cue(4000, 5000, "补充")], en[:1]))[0].en)

    def test_merged_and_split_cues(self):
        en = [Cue(0, 2000, "One."), Cue(2000, 4300, "Two.")]
        merged = list(paired([Cue(0, 4300, "一。二。")], en))
        self.assertEqual(merged[0].en, "One. Two.")
        split = [
            Cue(0, 900, "一。"),
            Cue(900, 2000, "一。"),
            Cue(2000, 4300, "二。"),
            Cue(4300, 4500, "完。"),
        ]
        self.assertEqual([c.en for c in paired(split, en)], ["One.", "One.", "Two.", ""])

    def test_split_is_contiguous_and_preserves_text(self):
        layout = Layout(16 / 9)
        p = Page(
            110,
            8110,
            "现在打开文件 hello.py，输入第一行代码，然后保存文件，再在终端里运行这段程序。",
            "Now open the file hello.py, type the very first line of code, then save your file and run the program in the terminal.",
            1,
        )
        pages = layout.split(p)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(x.duration >= 1250 for x in pages))
        self.assertEqual(pages[0].start, p.start)
        self.assertEqual(pages[-1].end, p.end)
        for lft, rgt in zip(pages, pages[1:]):
            self.assertEqual(lft.end, rgt.start)
        self.assertEqual("".join(x.zh for x in pages), p.zh)
        self.assertEqual(" ".join(x.en for x in pages), p.en)
        self.assertTrue(any("hello.py" in x.zh and "hello.py" in x.en for x in pages))
        for x in pages:
            self.assertFalse(x.zh.startswith(("。", "，")))
        self.assertEqual(ass(layout, pages)[1], 2)

    def test_caption_anchors_require_the_full_matching_source(self):
        layout = Layout(16 / 9)
        # A caption carries one start even when its text contains several words.
        en = [
            Cue(
                0,
                8000,
                "Read this line and check that both values match before you send either result to the other computer.",
            )
        ]
        zh = [Cue(0, 8000, "请读这一行，确认两个数值相等，然后再把结果发送给另一台计算机。")]
        za, zb = "请读这一行，确认两个数值相等，", "然后再把结果发送给另一台计算机。"
        ea, eb = en[0].text.split(" before ")
        eb = "before " + eb
        anchors = [dict(text=ea, start=0), dict(text=eb, start=4570)]
        with patch.object(
            layout,
            "_choose_split",
            side_effect=lambda p: (0, 0.5, za, zb, ea, eb) if p.en == en[0].text else None,
        ):
            self.assertEqual(layout.pages(zh, en, anchors)[0].end, 4570)
            # Retain the same number of words, but change the second half.
            anchors[1]["text"] = eb.replace("send", "save")
            self.assertEqual(layout.pages(zh, en, anchors)[0].end, 4000)
            anchors[1].update(text=eb, start=7000)
            self.assertEqual(layout.pages(zh, en, anchors)[0].end, 4000)
            self.assertEqual(layout.pages(zh, en, [dict(text=en[0].text, start=0)])[0].end, 4000)

    def test_position_rules_use_cue_number(self):
        pages = [
            Page(i * 2000, (i + 1) * 2000, "中国", "China", n) for i, n in enumerate([1, 2, 2, 3])
        ]
        rules = [{"first": 2, "last": 2, "lift_pct": 9.4}]
        adjusted = apply_layout(pages, rules)
        self.assertEqual([p.lift_pct for p in adjusted], [0, 9.4, 9.4, 0])
        script, _ = ass(Layout(16 / 9), adjusted)
        self.assertEqual(script.count(r"\pos(640,618)"), 2)
        self.assertEqual(script.count(r"\pos(640,686)"), 2)
        for invalid in [
            None,
            {},
            [{}],
            rules * 2,
            [dict(rules[0], first=True)],
            [dict(rules[0], last=4)],
            [dict(rules[0], lift_pct=-1)],
            [dict(rules[0], lift_pct=float("nan"))],
            [dict(rules[0], lift_pct=22)],
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(DubError):
                apply_layout(pages, invalid)

    def test_literal_ass_and_centisecond_rollover(self):
        p = Page(59999, 62101, "你好", r"File {\an8}a\nb", 1)
        script, n = ass(Layout(16 / 9), [p])
        self.assertEqual(n, 2)
        self.assertIn("0:01:00.00,0:01:02.10", script)
        self.assertNotIn(r"{\an8}", script)
        self.assertIn("｛＼an8｝a＼nb", script)

    def test_detect_screen_text_on_light_and_dark_panels(self):
        import numpy as np

        image = np.full((216, 768), 238, dtype=np.uint8)
        self.assertEqual(_text_bands(image), [])
        for x in range(140, 560, 8):
            image[177:188, x : x + 5] = 20
            image[179:186, x + 2 : x + 4] = 238
        for frame in (image, 255 - image):
            regions = _text_bands(frame)
            self.assertTrue(
                any(x0 < 180 and x1 > 530 and y0 < 178 and y1 > 186 for x0, y0, x1, y1 in regions)
            )

    def test_sparse_board_strokes_need_a_group_on_a_dark_background(self):
        import numpy as np

        # A large patch of bright clothing has edges but no thin strokes.
        image = np.full((216, 768), 45, dtype=np.uint8)
        image[38:, :190] = 240
        self.assertFalse(_board_marks(image))
        for x in (270, 360, 450):
            for y in range(30):
                image[121 + y, x + y : x + y + 3] = 211
            if x < 450:
                self.assertFalse(_board_marks(image))
        self.assertEqual(_text_bands(image), [])
        boxes = _board_marks(image)
        self.assertEqual(len(boxes), 3)
        self.assertTrue(all(a >= 270 and y <= 121 and b >= 150 for a, y, _, b in boxes))
        self.assertFalse(_board_marks(255 - image))

    def test_unavoidable_overlap_uses_real_font_sizes_and_bottom_clearance(self):
        layout = Layout(4 / 3, 360)
        page = Page(
            0,
            4000,
            "把右边这三个数写成一个列向量。",
            "Write the three numbers on the right as a column.",
            1,
        )
        # Fit the English line to 35 rather than 37 script units
        # regardless of the local font. A further 12% would be too small.
        layout.width = layout.en.width(page.en) * 35
        boxes = [[x, 6, x + 51, 156] for x in range(130, 600, 85)]
        moved = _avoid_text([page], layout, [boxes] * 4)[0]
        self.assertLess(moved.lift_pct, 0)
        self.assertTrue(0.88 < moved.scale < 1)
        self.assertGreater(1 + moved.lift_pct / 100 - layout.bottom / layout.h, 0.03)
        for lang, floor in (("zh", 18), ("en", 16)):
            _, size = layout.lines(getattr(page, lang), lang)
            self.assertGreaterEqual(size * moved.scale / layout.pixel, floor)
        self.assertEqual(apply_layout([moved], [dict(first=1, last=1, lift_pct=0)]), [page])
        self.assertEqual(_avoid_text([page], layout, [boxes] * 3), [page])

    def test_video_scan_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = SimpleNamespace(cache=Path(tmp), cfg={"sha256": "video"}, duration=2300)
            bands = [[[[12, 110, 75, 132]], [[15, 111]]], [[], []]]
            with patch("lecturedub_zh.captions._scan", side_effect=[None, bands]) as scan:
                self.assertEqual(_screen_text(job), bands)
                self.assertEqual(_screen_text(job), bands)
                self.assertEqual(scan.call_count, 2)
            from lecturedub_zh.common import read, write

            path = job.cache / "screen.json"
            write(path, {**read(path), "frames": [["damaged"]]})
            with patch("lecturedub_zh.captions._scan", return_value=bands) as rebuild:
                self.assertEqual(_screen_text(job), bands)
                rebuild.assert_called_once()

    def test_position_stays_stable_and_manual_choice_wins(self):
        layout = Layout(16 / 9)
        pages = [
            Page(
                i * 1000, (i + 1) * 1000, "右括号没闭合。", "Missing a closing parenthesis.", i + 1
            )
            for i in range(4)
        ]
        bands = [[], [[80, 175, 645, 201]], [[105, 179, 565, 190]], []]
        moved = _avoid_text(pages, layout, bands)
        self.assertEqual(moved[0], pages[0])
        self.assertEqual(moved[3], pages[3])
        self.assertTrue(0 < moved[1].lift_pct <= 12)
        self.assertEqual(moved[1].lift_pct, moved[2].lift_pct)
        self.assertEqual([p.start for p in pages], [p.start for p in moved])
        changed = apply_layout(moved, [{"first": 2, "last": 2, "lift_pct": 0}])
        self.assertEqual(changed[1], pages[1])
        self.assertEqual(changed[2], moved[2])

    def test_dense_slide_beside_presenter_wraps_both_tracks_in_one_column(self):
        layout = Layout(2.35, 1080)
        pages = [
            Page(
                3000 * i,
                3000 * i + 3000,
                "比较之后，我们可以排除一半的元素。",
                "Compare the values to eliminate half of the elements.",
                i // 2 + 1,
            )
            for i in range(4)
        ]
        panel = [[330, top, 740, top + 17] for top in range(40, 175, 20)]
        for side in (-1, 1):
            boxes = panel if side < 0 else [[768 - b, y, 768 - a, z] for a, y, b, z in panel]
            moved = _avoid_text(pages, layout, [boxes] * 12)
            self.assertGreater(moved[0].offset * side, 160)
            self.assertEqual(len({p.offset for p in moved}), 1)
            self.assertEqual([(p.zh, p.en) for p in moved], [(p.zh, p.en) for p in pages])
            script, lines = ass(layout, moved)
            self.assertTrue(3 <= lines <= 5)
            for row in script.splitlines():
                if row.startswith("Dialogue:"):
                    self.assertIn(
                        r"\pos(" + str(round(layout.w * (0.5 + moved[0].offset / 768))), row
                    )
            override = apply_layout(moved, [dict(first=1, last=1, lift_pct=0)])
            self.assertEqual(override, pages[:2] + moved[2:])

        # A single obstructed frame within the group rules out that column.
        busy = panel + [[46, 155, 214, 188]]
        for frames in ([panel] * 5, [panel] * 5 + [busy], [panel] * 5 + [[]]):
            self.assertEqual(_avoid_text(pages[:2], layout, frames), pages[:2])

    def test_slide_uses_one_empty_band_for_all_parts_of_a_cue(self):
        import numpy as np

        layout = Layout(16 / 9)
        pages = [Page(i * 2000, i * 2000 + 2000, "先赋值。", "Set the value.", 1) for i in range(2)]
        # Two columns of code separated by a diagram. The small glyph
        # detector sees only the labels, leaving an apparent gap.
        grid = [[[72, 12, 135, 48], [630, 146, 713, 193]]] * 4
        self.assertEqual(_avoid_text(pages, layout, grid), pages)
        image = np.zeros((432, 768), dtype=np.uint8)
        image[100:225, 90:-90] = 239
        image[265:415, 90:-90] = 200
        image[265:415, 129:713:8] = 18
        strips = _blank_strips(image)
        moved = _avoid_text(pages, layout, grid, [strips] * 4)
        self.assertGreater(moved[0].lift_pct, 20)
        self.assertEqual(moved[0].lift_pct, moved[1].lift_pct)
        self.assertEqual([p.scale for p in moved], [1, 1])
        self.assertEqual(apply_layout(moved, [dict(first=1, last=1, lift_pct=0)]), pages)
        # One busy frame, or a truncated scan, rules out the high position
        # even if only the second half of the utterance is affected.
        image[:230, 112:128] = 143
        busy = _blank_strips(image)
        for evidence in ([strips] * 3 + [busy], [strips] * 3):
            self.assertEqual(_avoid_text(pages, layout, grid, evidence), pages)
        legend = [[[12, 40, 102, 102], [12, 138, 100, 173]]] * 4
        self.assertEqual(_avoid_text(pages, layout, legend, [strips] * 4), pages)

    def test_sustained_legend_and_fleeting_clutter_have_different_costs(self):
        layout = Layout(16 / 9)
        legend = [[100, 142, 670, 205]]
        dense = [[0, 0, 768, 216]]

        def page(i, a, b):
            return Page(a * 1000, b * 1000, "这里要保留底部的图例。", "Keep the legend visible.", i)

        pages = [page(1, 0, 1), page(2, 1, 5), page(3, 5, 9), page(4, 9, 13), page(5, 13, 14)]
        moved = _avoid_text(pages, layout, [[]] + [legend] * 12 + [[]])
        self.assertEqual([p.index for p in moved], [p.index for p in pages])
        self.assertEqual(moved[0], pages[0])
        self.assertEqual(moved[-1], pages[-1])
        self.assertTrue(12 < moved[1].lift_pct <= 20)
        self.assertEqual(len({p.lift_pct for p in moved[1:4]}), 1)
        self.assertEqual(_avoid_text(pages, layout, [dense] * 14), pages)
        brief = [page(1, 0, 1), page(2, 1, 2), page(3, 2, 3)]
        self.assertEqual(_avoid_text(brief, layout, [[], legend, []]), brief)
        # A manual position overrides the selected cue only.
        fixed = apply_layout(moved, [{"first": 3, "last": 3, "lift_pct": 0}])
        self.assertEqual(fixed, moved[:2] + [pages[2]] + moved[3:])

    def test_chinese_breaks_prefer_words_but_can_fit_a_narrow_column(self):
        from lecturedub_zh.captions import _options

        font = Layout(4 / 3, 480).zh
        # The midpoint lies inside 计算结果. The same preference applies
        # to timed page breaks and within-page line breaks.
        text = "取计算结果作为输入"
        for balanced in (False, True):
            options = _options(text, font, True, ideal=0.4, balanced=balanced)
            _, _, left, right = options[0]
            self.assertEqual(left + right, text)
            self.assertTrue("计算结果" in left or "计算结果" in right)
            self.assertTrue(any(a.endswith("结") and b.startswith("果") for _, _, a, b in options))
        self.assertEqual(_options("向量", font, True, balanced=False)[0][2:], ("向", "量"))

    def test_no_page_breaks_inside_common_math_notation(self):
        from lecturedub_zh.captions import _options

        font = Layout(16 / 9).zh
        for token in (
            "O(n log n)",
            "O(log(n))",
            "x^2000",
            "1 / 3",
            "4.2e-8",
            "e^(2πi/5)",
            "P(A | B)",
            "a_{i+1} ≤ b_i",
            "log_2(n + 1)",
            "/tmp/case-1/run.py",
            "--max-steps=100",
        ):
            text = "我们再来看看" + token + "这一项是怎么计算的。"
            cuts = _options(text, font, True)
            self.assertTrue(cuts)
            self.assertTrue(all(token in a or token in b for _, _, a, b in cuts), token)

    def test_worded_formulas_keep_their_source_spelling_and_boundaries(self):
        from lecturedub_zh.captions import _options

        font = Layout(16 / 9).en
        for phrase in (
            "O of n squared",
            "e to the negative x squared",
            "log base 2 of p sub i",
            "f of x squared",  # Ambiguous scope still has one display span.
            "P of A given B",
        ):
            text = f"Now let us compare {phrase} with the other expression."
            for balanced in (True, False):
                options = _options(text, font, False, balanced=balanced)
                self.assertTrue(options)
                for _, _, left, right in options:
                    self.assertTrue(phrase in left or phrase in right, (left, right))
                    self.assertEqual(left + " " + right, text)

    def test_portrait_fit(self):
        layout = Layout(9 / 16)
        self.assertEqual((layout.w, layout.h), (720, 1280))
        text = "An unusually long identifier " + "abcdef" * 16
        parts, size = layout.lines(text, "en")
        self.assertGreater(len(parts), 1)
        self.assertIn("abcdef" * 16, parts)
        with self.assertRaisesRegex(DubError, "可读宽度"):
            layout.lines("identifier" * 120, "en")
        self.assertTrue(all(layout.en.width(part) * size <= layout.width + 0.1 for part in parts))
        self.assertEqual("".join(parts).replace(" ", ""), text.replace(" ", ""))
        self.assertGreater(ass(layout, [Page(250, 2700, "很长的变量名", text, 1)])[1], 2)
