"""Numerical and programming cases where a single token changes the lesson."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from lecturedub_zh.common import DubError, Job, write
from lecturedub_zh.language import parse_glossary, reading_notes, spoken
from lecturedub_zh.quality import compare
from lecturedub_zh.subtitles import Cue, srt
from lecturedub_zh.synthesize import make_plan
from lecturedub_zh.translate import (
    _context,
    _fraction_hints,
    _infer,
    _masked,
    _source_text,
    terminology_notes,
    terms_for,
    warnings,
)


class Science(unittest.TestCase):
    def test_listening_recognizes_grid_sizes_but_still_checks_both_axes(self):
        script = "这里使用三乘四矩阵。"
        for transcript in ("这里使用3x4矩阵。", "这里使用3 × 4矩阵。"):
            score = compare(script, transcript)
            self.assertEqual(score["transcript"], transcript)
            self.assertEqual(score["edits"], 0)
            self.assertFalse(score["suspect"])
        for wrong in ("4x3", "3x5", "3除4", "3x"):
            self.assertTrue(compare(script, f"这里使用{wrong}矩阵。")["suspect"])

    def test_ranges_share_the_unit_without_becoming_subtraction(self):
        for src, zh, reading in [
            ("2-3 km", "2-3 公里", "二到三千米。"),
            ("10–20 ms", "十至二十毫秒", "十到二十毫秒。"),
            ("−5–−2 °C", "负五到负二摄氏度", "负五到负二摄氏度。"),
            ("10-20%", "百分之十到百分之二十", "百分之十到百分之二十。"),
            ("12–15 MB/s", "每秒12到15兆字节", "十二到十五兆字节每秒。"),
            ("100~200 mW", "100 到 200 毫瓦", "一百到二百毫瓦。"),
        ]:
            with self.subTest(source=src):
                self.assertEqual(spoken(src), reading)
                self.assertEqual(warnings(src, zh), [])
                self.assertEqual(_infer(None, src, {}, None, 3).notes, [])
        self.assertIn("数值区间的两端需核对", warnings("80–90 kg", "90 公斤"))
        self.assertIn("数值区间的两端需核对", warnings("80–90 kg", "81 到 90 公斤"))
        self.assertIn("减", spoken("2−3 kg"))
        self.assertIn("减", spoken("3-2 kg"))
        self.assertIn("减", spoken("x = 2-3 kg"))
        self.assertNotIn("到", spoken("输入 `2-3 km`"))
        self.assertNotIn("到", spoken("/tmp/2-3 kg"))
        self.assertIn("数值与单位需核对", warnings("18 mW", "18 兆瓦"))
        self.assertIn("数值与单位需核对", warnings("18 kW", "18 千瓦时"))
        self.assertEqual(spoken("3 GiB/s"), "三 G i B 每秒。")

    def test_parenthetical_measurements_and_compound_units(self):
        for src, good, wrong in [
            ("The payload is 40 kg.", "载荷为四十公斤。", "载荷为四公斤。"),
            ("About 28 kilometers.", "约 28 公里。", "约 28 公斤。"),
            (
                "At top speed (30 km/h).",
                "最高速时（每小时三十公里）。",
                "最高速时（每秒三十公里）。",
            ),
            ("At 2 m/s².", "加速度为2米每平方秒。", "加速度为2米每秒。"),
            ("At 2 m/s.", "速度为 2 米每秒。", "速度为 2 m/s^2。"),
            ("Use 12 megabits per second.", "使用 12 Mb/s。", "使用 12 MB/s。"),
            ("At 10MB/s.", "每秒十兆字节。", "速率是十兆比特每秒。"),
            ("The reading is -2 °C.", "温度是零下2摄氏度。", "温度是2摄氏度。"),
        ]:
            with self.subTest(src=src):
                self.assertEqual(warnings(src, good), [])
                self.assertIn("数值与单位需核对", warnings(src, wrong))
        for token, reading in [
            ("10Mbps", "十兆比特每秒。"),
            ("10 MB/s", "十兆字节每秒。"),
            ("9.8 m/s^2", "九点八米每二次方秒。"),
            ("9.8 m/s²", "九点八米每二次方秒。"),
            ("距离（约 2 公里）。", "距离，约二公里。"),
        ]:
            self.assertEqual(spoken(token), reading)
        self.assertNotIn("左括号", spoken("时速 (40 km/h)。"))
        self.assertIn("左括号", spoken("1/(4 kg)"))
        self.assertIn("左括号", spoken("(4 kg)^2"))
        self.assertIn("斜杠", spoken("打开 `MB/s`。"))

    def test_big_o_and_logarithms(self):
        self.assertEqual(spoken("O(n²)"), "大 O，n 的平方。")
        self.assertEqual(spoken("O(n log n)"), "大 O，n 乘以 n 的对数。")
        self.assertIn("以二为底，八的对数", spoken("log₂(8) = 3"))
        self.assertNotIn("十为底", spoken("log n"))
        self.assertIn("根号二", spoken("√2"))
        self.assertIn("派", spoken("π"))
        self.assertIn("下标", spoken("a_i = 2"))

    def test_unicode_fractions_are_one_operand_not_two_numbers(self):
        from lecturedub_zh.notation import linear_fractions, technical_spans

        self.assertEqual(linear_fractions("1 2/3；2½；5 1⁄2"), "1 2/3；2又1/2；5又1/2")
        for notation, words in (
            ("¼", "四分之一"),
            ("⅚", "六分之五"),
            ("1⁄2", "二分之一"),
            ("¹⁄₈", "八分之一"),
            ("2½", "二又二分之一"),
            ("5 3⁄8", "五又八分之三"),
            ("−½", "负二分之一"),
            ("⅔²", "三分之二的平方"),
            ("(3⁄4)^2", "四分之三的平方"),
        ):
            with self.subTest(notation=notation):
                self.assertEqual(spoken(notation), words + "。")
                (span,) = technical_spans("取" + notation + "。")
                self.assertEqual(
                    (span.start, span.end, span.text), (1, 1 + len(notation), notation)
                )
        self.assertEqual(spoken("⅛ + ⅜ = ½"), "八分之一加八分之三等于二分之一。")
        self.assertEqual(_source_text("Run `x²` and `¼`."), "Run `x²` and `¼`.")

    def test_check_glyph_fractions_without_hiding_wrong_denominators(self):
        text = "这个比例更接近二分之一。"
        for glyph in ("½", "1⁄2", "¹⁄₂"):
            answer = "这个比例更接近" + glyph + "。"
            self.assertEqual(compare(text, answer)["edits"], 0)
            self.assertEqual(compare(text, answer)["transcript"], answer)
            self.assertFalse(compare(text, answer)["suspect"])
        for glyph in ("¼", "2⁄1", "1⁄20", "2½", "−½"):
            self.assertTrue(compare(text, "这个比例更接近" + glyph + "。")["suspect"])
        self.assertIn("分子分母需核对", warnings("Take ¼ of it.", "取它的 1/5。"))
        self.assertNotIn("分子分母需核对", warnings("Take 1/4 of it.", "取它的 ¼。"))
        self.assertNotIn("分子分母需核对", warnings("Take ¼ of it.", "取它的四分之一。"))
        self.assertNotIn("分子分母需核对", warnings("Use `¼`.", "用 `¼`。"))

    def test_fraction_parts_cannot_supply_missing_whole_values_or_units(self):
        self.assertIn("数字需核对", warnings("Keep 2½", "保留二分之一。"))
        self.assertIn("数字需核对", warnings("Keep 2 and 1/2.", "保留 1/2。"))
        self.assertIn("数字需核对", warnings("Keep 2 and 1/2.", "保留二分之一。"))
        self.assertEqual(warnings("Keep 2½", "保留二又二分之一。"), [])
        self.assertEqual(warnings("That length is 1 half.", "该长度为 1/2。"), [])
        self.assertEqual(warnings("Keep 3 halves.", "保留三分之二。").count("分子分母需核对"), 1)
        self.assertNotIn("数字需核对", warnings("Keep 3 halves.", "保留 3/2。"))
        self.assertEqual(warnings("Use 2½ kg.", "用 2½ kg。"), [])
        self.assertEqual(warnings("Use 2 1⁄2 kg.", "用二又二分之一千克。"), [])
        self.assertIn("数值与单位需核对", warnings("Use ½ kg.", "用二又二分之一千克。"))
        self.assertEqual(warnings("Use 2000 m/s.", "用两千米每秒。"), [])
        self.assertEqual(spoken("1/4 kg"), "四分之一千克。")
        self.assertIn("一除以左括号", spoken("1/(4 kg)"))
        for symbol in ("1⁄4", "¼", "1/4"):
            with self.subTest(symbol=symbol):
                source = f"Use {symbol} kg."
                self.assertEqual(warnings(source, "用四分之一千克。"), [])
                self.assertIn("数值与单位需核对", warnings(source, "用四分之一米。"))
                self.assertIn("分子分母需核对", warnings(source, "用四分之三千克。"))

    def test_variables_and_relations(self):
        for symbol, expected in [
            ("!=", "不等于"),
            ("≥", "大于等于"),
            ("<=", "小于等于"),
            ("==", "等于"),
        ]:
            self.assertIn(expected, spoken(f"x {symbol} 2"))
        self.assertEqual(spoken("x² + 2x + 1 = 0"), "x 的平方加二乘以 x 加一等于零。")
        self.assertIn("二的四百次方", spoken("2^400"))
        self.assertIn("负百分之零点二五", spoken("-0.25%"))
        self.assertEqual(spoken("1/2 + 1/3 = 5/6"), "二分之一加三分之一等于六分之五。")
        self.assertEqual(spoken("(1/2)^k"), "二分之一的 k 次方。")
        self.assertEqual(spoken("(2/3)^2"), "三分之二的平方。")
        self.assertEqual(spoken("2/3^2"), "二除以三的平方。")
        self.assertIn("二乘以派乘以 i 除以五", spoken("e^(2πi/5)"))
        self.assertTrue(reading_notes("∑_{i=1}^n", spoken("∑_{i=1}^n")))

    def test_fractions_are_ordered(self):
        text = "One half plus one third equals five sixths."
        self.assertEqual(_source_text(text), "1/2 plus 1/3 equals 5/6.")
        engine = Mock()
        result = _infer(engine, text, {}, None, 4)
        engine.generate.assert_not_called()
        self.assertEqual(result.text, "1/2 + 1/3 等于 5/6。")
        self.assertEqual(spoken(result.text), "二分之一加三分之一等于六分之五。")
        self.assertIn("分子分母需核对", warnings(text, "二分之一加三分之一等于五分之六。"))
        self.assertNotIn("分子分母需核对", warnings(text, result.text))
        self.assertEqual(_source_text("A second later."), "A second later.")

    def test_ordinal_adjectives_are_not_fractions(self):
        self.assertEqual(_fraction_hints("A fifth root of unity."), {})
        self.assertEqual(_fraction_hints("Choose a third option."), {})
        self.assertEqual(_fraction_hints("A third of the entries."), {"1/3": "三分之一"})
        self.assertEqual(_source_text("e to the power two pi i divided by 5."), "e^(2πi/5).")
        self.assertIn(
            "指数范围需核对", warnings("e to the power two pi i divided by 5.", "e 的平方。")
        )

    def test_context_is_bounded(self):
        rows = [
            Cue(0, 1000, "We need a tool."),
            Cue(1000, 2000, "It is useful."),
            Cue(5000, 7000, "There are others."),
        ]
        self.assertEqual(_context(rows, 1), rows[:1])
        self.assertEqual(_context(rows, 2), [])
        self.assertEqual(_context(rows, 0), [])

    def test_homophones_and_spoken_equivalence(self):
        self.assertTrue(reading_notes("都是复数。", "都是复数。", "都是负数。"))
        self.assertFalse(reading_notes("都是复数。", "都是复数。", "都是复数。"))
        self.assertFalse(compare("百分之零点二五。", "0.25%。")["suspect"])
        self.assertFalse(compare("C plus plus。", "C++。")["suspect"])
        self.assertFalse(compare("x 的平方。", "x²。")["suspect"])

    def test_marker_spelling_needs_audible_evidence(self):
        result = compare("这里改变的是步幅。", "这里改变的是不服。")
        self.assertFalse(result["suspect"])
        self.assertEqual(result["transcript"], "这里改变的是不服。")
        self.assertFalse(compare("这一步无需排序。", "这一步无须排序。")["suspect"])
        # Identical toneless syllables are insufficient. A transcription can
        # also preserve the suspect word but drop a different syllable.
        for script, heard in [
            ("这是第二个未知数。", "这是第二个位置数。"),
            ("每次移动一个步幅。", "每次移动个不服。"),
        ]:
            self.assertIn("回听否定词有差异", compare(script, heard)["critical"])
        self.assertIn("回听单位有差异", compare("十毫秒", "十毫妙")["critical"])

    def test_negation_must_stay_aligned_with_its_clause(self):
        script = "在这个例子里，我们不交换左侧的元素，交换右侧的元素。"
        changed = "在这个例子里，我们交换左侧的元素，不交换右侧的元素。"
        result = compare(script, changed)
        self.assertLess(result["error"], 0.095)
        self.assertIn("回听否定词有差异", result["critical"])
        nearby = script.replace("我们", "我们就")
        self.assertFalse(compare(script, nearby)["suspect"])
        self.assertFalse(compare(script, script.replace("的元素", "元素"))["suspect"])
        self.assertIn("回听否定词有差异", compare("不用移动。", "没用移动。")["critical"])

    def test_scientific_notation_and_operator_scope(self):
        self.assertEqual(spoken("-2²"), "二的平方的相反数。")
        self.assertEqual(spoken("(−2)²"), "负二的平方。")
        self.assertEqual(spoken("y - 3²"), "y 减三的平方。")
        self.assertEqual(spoken("3.6×10⁻⁵"), "三点六乘以十的负五次方。")
        self.assertEqual(spoken("1e-04"), "一乘以十的负四次方。")
        self.assertEqual(spoken("2^(-1)"), "二的负一次方。")
        self.assertEqual(spoken("x_i²"), "x 下标 i 的平方。")
        self.assertEqual(spoken("a₁²"), "a 下标一的平方。")
        self.assertEqual(spoken("1/(n+1)"), "一除以左括号，n 加一，右括号。")
        self.assertEqual(spoken("x = √2"), "x 等于根号二。")
        self.assertEqual(spoken("x→∞"), "x 趋于无穷大。")
        self.assertEqual(spoken("O(n log(n))"), "大 O，n 乘以 n 的对数。")
        self.assertEqual(spoken("O(n!)"), "大 O，n 的阶乘。")
        self.assertIn("阶乘", spoken("3! = 6"))
        self.assertEqual(spoken("x ∈ ℝ"), "x 属于实数集。")
        self.assertEqual(spoken("θ = 30°"), "西塔等于三十度。")
        self.assertTrue(reading_notes("x ≤ f(g(x))", "x ≤ f，g，x。"))

    def test_composition_probability_and_operator_scope(self):
        cases = {
            "P(A|B) = P(A∩B)/P(B)": "在 B 条件下，A 的概率等于 A 交 B 的概率除以 B 的概率。",
            "f(g(x))": "f 左括号，g x，右括号。",
            "e^(-x²)": "e 的幂，指数是 x 的平方的相反数。",
            "log_2(n + 1)": "以二为底，左括号，n 加一，右括号的对数。",
            "3! / 2!": "三的阶乘除以二的阶乘。",
            "x-3": "x 减三。",
            "x - (-2)": "x 减负二。",
            "1/2-1/3=1/6": "二分之一减三分之一等于六分之一。",
            "(x+1)(x-1)": "左括号，x 加一，右括号乘以左括号，x 减一，右括号。",
            "0 < x ≤ 1": "零小于 x 小于等于一。",
        }
        for written, expected in cases.items():
            self.assertEqual(spoken(written), expected, written)
        self.assertNotEqual(spoken("e^(-x²)"), spoken("e×(-x)²"))
        self.assertNotEqual(spoken("P(A|B)"), spoken("P(B|A)"))

    def test_file_option_and_unit_boundaries(self):
        self.assertEqual(spoken(r"C:\work\run.py"), "C 冒号反斜杠 work 反斜杠 run 点 P Y。")
        self.assertIn("双短横线 seed 四十二", spoken("train.py --seed 42"))
        self.assertIn("下划线", spoken("batch_size"))
        self.assertIn("三 D", spoken("3D 图像"))
        self.assertNotIn("负", spoken("GPT-3 模型"))
        self.assertEqual(spoken("5% + 3% = 8%"), "百分之五加百分之三等于百分之八。")
        self.assertEqual(spoken("python3 -m pip"), "python 三短横线 m pip。")
        self.assertEqual(spoken("50 ms"), "五十毫秒。")
        self.assertEqual(spoken("10s"), "十秒。")
        self.assertEqual(spoken("3.2 m/s"), "三点二米每秒。")
        self.assertIn("正一", spoken("与 -1 和 +1 相关。"))
        self.assertTrue(reading_notes("5s", spoken("5s")))

    def test_numbers_in_context(self):
        self.assertEqual(spoken("共 10,000 次。"), "共一万次。")
        self.assertEqual(spoken("100010001"), "一亿零一万零一。")
        self.assertIn("零零四二", spoken("编号 0042。"))
        self.assertEqual(spoken("2026 年"), "二零二六年。")
        self.assertIn("U T F 八", spoken("UTF-8编码"))
        self.assertIn("C plus plus 十七", spoken("C++17"))
        self.assertNotIn("阶乘", spoken("今天是星期 5!"))

    def test_calendar_uses_the_same_reading_for_speech_and_verification(self):
        for written, expected in (
            ("从 1675 到 1715 年。", "从一六七五到一七一五年。"),
            ("1453年 - 1789年", "一四五三年到一七八九年。"),
            ("1870–1914 年", "一八七零到一九一四年。"),
            ("持续了 2000 年", "持续了两千年。"),
            ("1500 年前", "一千五百年前。"),
            ("在 2018 年前", "在二零一八年前。"),
            ("1710-03-07", "一七一零年三月七日。"),
            ("1710 年 03 月 07 日", "一七一零年三月七日。"),
            ("二〇二四年十月三十一号", "二零二四年十月三十一号。"),
        ):
            self.assertEqual(spoken(written), expected, written)
            self.assertFalse(compare(expected, written)["suspect"], written)
        self.assertEqual(warnings("The date was 2024-05-09.", "日期是 2024 年 5 月 9 日。"), [])
        self.assertIn(
            "日期需核对", warnings("The date was 2024-05-09.", "日期是 2024 年 9 月 5 日。")
        )
        self.assertIn("减", spoken("x = 2025-01-02"))
        self.assertIn("减", spoken("2025-01-02=2022"))
        self.assertIn("短横线", spoken("/tmp/2025-01-02.csv"))
        self.assertNotIn("年", spoken("`2024-01-19`"))

    def test_date_fields_and_other_quantities_are_independent(self):
        src = "The meeting spans 28 March to 4 April 2024."
        self.assertEqual(warnings(src, "会议从 2024 年 3 月 28 日持续到 4 月 4 日。"), [])
        self.assertIn("日期需核对", warnings(src, "会议从 2024 年 4 月 28 日持续到 3 月 4 日。"))
        self.assertEqual(warnings("On 5th May 1943.", "一九四三年五月五日。"), [])
        for date in ("2012年4月5日", "二零一二年四月五号", "2012年四月五日"):
            en = "On April 5, 2012 we saw 5 birds."
            self.assertIn("数字需核对", warnings(en, date + "我们看到了鸟。"))
            self.assertEqual(warnings(en, date + "我们看到了五只鸟。"), [])
        quoted = "Dated 30 April 1900"
        self.assertNotIn("日期需核对", warnings(quoted, quoted + "（日期为一九〇〇年四月三十日）"))
        self.assertIn("日期需核对", warnings(quoted, quoted + "（日期为1900年5月30日）"))
        self.assertEqual(terms_for("We may 3D print this.", {}), {})
        self.assertNotIn("March 5", terms_for("`March 5`", {}))
        self.assertEqual(terms_for("Run --since 2020-10-21", {})["2020-10-21"], "2020-10-21")

    def test_named_dates_reach_the_chinese_track_without_explanations(self):
        for src in (
            "10 October 2011",
            "October 10th, 2011",
            "10th of October 2011",
            "October 10,2011",
        ):
            model = Mock()
            terms = terms_for(src, {})
            self.assertEqual(terms, {})
            date = "2011 年 10 月 10 日"
            self.assertEqual(_masked(f"We met on {src}."), ("We met on <x0/>.", [date]))
            line = _infer(model, src, terms, None, 3)
            model.generate.assert_not_called()
            self.assertEqual(line.text, date + "。")
            self.assertEqual(list(line.notes), [])
            self.assertEqual(spoken(line.text), "二零一一年十月十日。")

    def test_numeric_conditions_do_not_sound_like_multiples_of_ten(self):
        for text, reading in (
            ("当 x = 3 时，结果为 −9。", "当 x 等于三的时候，结果为负九。"),
            ("当 y < 2 时，停止。", "当 y 小于二的时候，停止。"),
            ("当阈值为四时，继续。", "当阈值为四的时候，继续。"),
            ("当你从二变到三时，继续。", "当你从二变到三的时候，继续。"),
        ):
            with self.subTest(text=text):
                self.assertEqual(spoken(text), reading)
        for unchanged in (
            "下午三时，会议开始。",
            "当时钟指向三时，开始。",
            "当上限为30时，返回。",
            "当量为三时间单位。",
            "当 x = 0.3 时，停止。",
            "当 x = 3 时刻。",
            "`当上限为3时，`",
        ):
            self.assertNotIn("的时候", spoken(unchanged))

        custom = {"当上限为四时": "上限取四"}
        self.assertEqual(spoken("当上限为四时，继续。", custom), "上限取四，继续。")
        original = "当 x 等于三时，继续。"
        heard = "当x等于3时，继续。"
        self.assertEqual(compare(original, heard)["edits"], 0)
        self.assertGreater(compare(spoken(original), heard)["edits"], 0)
        self.assertIn("回听数字有差异", compare(spoken(original), "当x等于30，继续。")["critical"])

    def test_critical_math_word_changes_overrule_a_low_edit_rate(self):
        for expected, heard in (
            ("x 小于三", "x 大于三"),
            ("系数为负一", "系数为一"),
            ("x 加一", "x 减一"),
            ("y 的平方", "y 的立方"),
            ("取根号二", "取二"),
            ("取三的平方根", "取三的平方"),
            ("指数是 x 平方与 y 平方之和", "指数是 x 平方与 y 平方之差"),
            ("指数是负左括号，x 加 y，右括号", "指数是左括号，x 加 y，右括号"),
            ("指数是 x 平方加 y 平方，整体取负", "指数是 x 平方加 y 平方，整体取正"),
            ("取二者之积的相反数", "取二者之积的相同数"),
            ("取二者之积", "取二者之商"),
        ):
            prefix = "完成这些计算以后我们就可以知道，在这个具体的例子里，"
            result = compare(prefix + expected, prefix + heard)
            self.assertLess(result["error"], 0.095)
            self.assertTrue(result["suspect"])
            self.assertIn("回听数学运算有差异", result["critical"])
        self.assertIn("回听数学运算有差异", compare("取二的平方根", "取二")["critical"])
        self.assertIn("回听数学运算有差异", compare("取二者之积的相反数", "取二者之积")["critical"])
        self.assertIn(
            "回听数学运算有差异", compare("乘以该得分的一。", "称以该得分的1。")["critical"]
        )
        self.assertFalse(compare("取负一。", "取-1。")["critical"])
        self.assertFalse(
            compare("设 t 等于负左括号，x 减 y，右括号。", "设T等于副左括号,X-Y右括号。")[
                "critical"
            ]
        )
        self.assertFalse(compare("x 小于等于三", "x <= 3")["critical"])
        self.assertFalse(compare("复数域", "负数域")["critical"])
        self.assertFalse(
            compare("负左括号，x 加 y，右括号", "副左括号，x 加 y，右括号")["critical"]
        )

    def test_written_powers_do_not_manufacture_spoken_differences(self):
        source = "这里以 e 为底，指数是 x 平方加 y 平方，整体取负。"
        symbolic = "这里以e为底,指数是x²加y²,整体取负。"
        result = compare(source, symbolic)
        self.assertEqual(result["transcript"], symbolic)
        self.assertEqual((result["edits"], result["units"], result["error"]), (2, 20, 0.1))
        self.assertFalse(result["suspect"])
        for heard in ("x²减y²", "x³加y²", "x²加z²", "x²加y", "x²加y²的相反数"):
            with self.subTest(heard=heard):
                self.assertTrue(compare(source, symbolic.replace("x²加y²", heard))["suspect"])
        self.assertTrue(compare(source, symbolic.replace("取负", "取正"))["suspect"])
        self.assertTrue(compare(source, symbolic.replace("指数是", ""))["suspect"])
        # There is no evidence here that ASR expanded a written symbol.
        self.assertTrue(
            compare(source, symbolic.replace("x²加y²", "x 的平方加 y 的平方"))["suspect"]
        )

    def test_sign_instruction_is_separate_from_the_next_word(self):
        source = "为了先给出一个简单的例子，我们在这里选取正态分布。"
        self.assertFalse(compare(source, source.replace("选取", "选择"))["critical"])
        self.assertFalse(compare("x 平方大于三。", "X平方大余三。")["critical"])

    def test_transcribed_equivalents_retain_numeric_and_operator_contrasts(self):
        prefix = "现在我们按照这个公式进行计算，并保留完整的结果，"
        for left, same, changed in [
            ("x 减去二。", "x-2。", "x+2。"),
            ("五乘五。", "5×5。", "5÷5。"),
            ("x 加上 y。", "x+y。", "x-y。"),
            ("标识符 seed 四十二。", "标识符seed42。", "标识符seed24。"),
            ("版本 WAN 二点一。", "版本WAN2.1。", "版本WAN2.3。"),
            ("采样率为十六千赫兹。", "采样率为16000Hz。", "采样率为1600Hz。"),
        ]:
            with self.subTest(expected=left):
                good = compare(prefix + left, prefix + same)
                self.assertEqual(good["transcript"], prefix + same)
                self.assertEqual(good["critical"], [])
                self.assertTrue(compare(prefix + left, prefix + changed)["critical"])
        self.assertIn("回听数字有差异", compare("当 x 等于三时", "当x等于30")["critical"])
        self.assertIn("回听数字有差异", compare("版本 A 零四二", "版本A42")["critical"])
        self.assertIn("回听数学运算有差异", compare("四除以二", "四除二")["critical"])
        for changed in ("250秒", "250微秒", "250毫升"):
            self.assertTrue(compare(prefix + "二百五十毫秒", prefix + changed)["suspect"])
        self.assertFalse(compare(prefix + "二百五十毫秒", prefix + "250ms")["suspect"])
        self.assertFalse(compare("一吉字节", "一级字节")["suspect"])

    def test_math_symbol_even_when_edit_rate_is_low(self):
        expected = "写成自然常数 e 的幂，指数是二乘以派乘以 i 除以五。"
        result = compare(expected, "写成自然常数eµ，指数是2×π×i÷5。")
        self.assertTrue(result["suspect"])
        self.assertIn("回听未确认幂运算的读音", result["critical"])
        self.assertFalse(compare("这是二的幂。", "这是二的幂。")["critical"])

    def test_code_and_channel_terms(self):
        line = "用 C++ 和 C# 处理 file.py。"
        value = spoken(line)
        self.assertIn("C sharp", value)
        self.assertIn("C plus plus", value)
        self.assertIn("file 点 P Y", value)
        terms, reading = parse_glossary(
            {
                "CLI": {"keep": True, "spoken": "C L I"},
                "cache miss": {"translation": "缓存未命中", "spoken": "没有命中缓存"},
            }
        )
        self.assertEqual(
            terms_for("CLI cache miss", terms), {"CLI": "CLI", "cache miss": "缓存未命中"}
        )
        self.assertEqual(spoken("CLI 缓存未命中。", reading), "C L I 没有命中缓存。")
        self.assertEqual(spoken("CLIENT", reading), "CLIENT。")
        self.assertTrue(terminology_notes("Use the CLI.", "使用终端。", terms))
        for bad in [
            None,
            {"test": "测试"},
            {"a": {"keep": True, "translation": "译"}},
            {"x": {"keep": 1}},
            {"A": {"keep": True}, "a": {"keep": True}},
            {"X": {"keep": True, "unknown": "no"}},
        ]:
            with self.assertRaises(DubError):
                parse_glossary(bad)

    def test_speech_and_translation_checks(self):
        self.assertIn("变量需核对", warnings("When n is zero.", "当 m 为零时。"))
        self.assertIn("比较符号需核对", warnings("If x <= 2", "如果 x 大于二"))
        self.assertIn("数字需核对", warnings("Increase from 8 to 16.", "从八增至十五。"))
        self.assertNotIn("数字需核对", warnings("Increase from 8 to 16.", "从八增至十六。"))
        self.assertIn(
            "回听否定词有差异",
            compare("这两个复杂的表达式并不等价。", "这两个复杂的表达式并等价。")["critical"],
        )
        self.assertIn("回听英文或变量有差异", compare("变量 n", "变量 m")["critical"])
        self.assertIn("回听数字有差异", compare("四百次方", "四十次方")["critical"])
        self.assertFalse(compare("第十二项", "第12项")["suspect"])

    def test_edit_reading_without_changing_captions(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cfg = dict(input="src", output=folder, run=folder, media={"duration": 6000})
            job = Job(cfg)
            write(job.cache / "reference.json", {"file": {"sha256": "fixed"}})
            original = srt([Cue(0, 2500, "使用 CLI。"), Cue(3000, 6000, "复杂度 O(n²)。")])
            job.zh.write_text(original)
            before = make_plan(job)
            cfg["readings"] = {"CLI": "C L I"}
            after = make_plan(job)
            self.assertNotEqual(before[0]["key"], after[0]["key"])
            self.assertEqual(before[1]["key"], after[1]["key"])
            self.assertIn("n 的平方", after[1]["spoken"])
            self.assertEqual(job.zh.read_text(), original)
