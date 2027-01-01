"""Contrastive pairs: a one-token change can invalidate a lecture."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from lecturedub_zh.semantics import audit
from lecturedub_zh.translate import _infer, _source_text, _load, _masked, _restore, warnings
from lecturedub_zh.subtitles import Cue

from scripts.verify_translation import PAIRS


class SemanticChecks(unittest.TestCase):
    def test_unexplained_numeric_assignments_even_if_original_count_survives(self):
        src = "We use three labels for the state: pending, active and done."
        bad = "状态有三个标签，等待为0，运行是1，完成为2。"
        issue = next(e for e in audit(src, bad) if e["code"] == "assignments")
        self.assertEqual(issue["observed"], "0、1、2")
        self.assertEqual(issue["level"], "review")
        for source, text in [
            (src, "状态有三个标签，分别是等待、运行和完成。"),
            ("Cold is zero, hot is one.", "冷为零，热为1。"),
            ("The range is twenty to ninety.", "最小为20，最大为90。"),
            ("The speed vanishes and the height is 8.", "速度为零，高度为8。"),
            ("The totals are 2000 and 3000.", "总数分别为2,000，另一个为3,000。"),
            ("Keep the defaults.", "默认值是三维向量，另一个是二维向量。"),
        ]:
            self.assertNotIn("assignments", {e["code"] for e in audit(source, text)}, text)

    def test_check_operations_between_intact_operands(self):
        for en, zh in (
            ("Apply f of x with 3.", "这里算 f(x) 乘 3。"),
            ("Compare a_1 with a_2.", "求 a_1 减 a_2。"),
            ("We have x1 and x2.", "我们有 x1 + x2。"),
            ("I got 8 possible choices for r1.", "结果是 r1 除以八。"),
        ):
            self.assertIn("可能增加了运算", warnings(en, zh), en)
        for en, zh in (
            ("Apply f of x with 3.", "这里调用 f(x)，参数是 3。"),
            ("Consider x1 and x2.", "考虑 x1 和 x2。"),
            ("Use twice f(x), with a factor of 2.", "这里用 f(x) 乘以 2。"),
            ("Consider 3 and f(x), then 3f(x).", "考虑 3 和 f(x)，再看 3f(x)。"),
            ("Add 3 to f(x).", "求 f(x) 加三。"),
            ("Compute x1 minus x2.", "求 x1 减去 x2。"),
            ("Consider f(x) and 6.", "考虑 f(x) 和 6，另算 3 乘 6。"),
            ("Consider f(x) and 6.", "考虑 f(x) 乘六十。"),
        ):
            self.assertNotIn("可能增加了运算", warnings(en, zh), en)

    def test_shorter_translation_cannot_turn_an_argument_into_a_multiplier(self):
        model = Mock()
        model.generate.return_value = "这里 x，我算 f(x)乘3。"
        source = "So x here, I'm calling f of x with 3."
        original = "所以这里的 x，我将其映射为 f(x)，参数为 3。"
        chosen = _infer(model, source, {"f(x)": "f(x)"}, original, 2.8, pace=5.64)
        model.generate.assert_called_once()
        model.source_loss.assert_not_called()
        self.assertEqual(chosen.text, original)

    def test_possibility_prohibition_and_negated_modal_scope(self):
        for en, zh, changed, label in [
            ("The cache might be stale.", "缓存可能已经过期。", "缓存肯定过期了。", "modality"),
            ("The test may fail.", "测试可能会失败。", "测试不可能失败。", "modality"),
            ("A series need not converge.", "级数未必收敛。", "级数一定不收敛。", "modality"),
            ("It doesn't have to match.", "不要求它匹配。", "它不得匹配。", "modality"),
            (
                "This is not always safe.",
                "这样做并非总是安全的。",
                "这样做必然很危险。",
                "modality",
            ),
            ("No function returns a value.", "没有函数返回值。", "有函数会返回值。", "negation"),
            (
                "Neither argument is optional.",
                "两个参数都不是可选的。",
                "参数可以省略。",
                "negation",
            ),
            ("Sample without replacement.", "做无放回抽样。", "有放回抽样。", "negation"),
            ("Use at least 3 threads.", "使用三个或更多线程。", "使用三个或更少线程。", "relation"),
            ("Two or fewer attempts.", "最多尝试两次。", "至少尝试两次。", "relation"),
        ]:
            with self.subTest(en=en):
                self.assertFalse(audit(en, zh))
                self.assertIn(label, {x["code"] for x in audit(en, changed)})
        for en, zh in [
            ("A crash is not impossible.", "也有可能崩溃。"),
            ("It may have to wait.", "它可能必须等待。"),
            ("We could use a certain value.", "我们可以使用一定的值。"),
            ("If it fails, we may have to reboot.", "一旦失败，可能就必须重新启动。"),
            ("Use no more than 8.", "最多用八个。"),
            ("This is not necessarily impossible.", "这未必不可能。"),
            ("Print `not possible`.", "打印 `not possible`。"),
        ]:
            with self.subTest(en=en):
                self.assertFalse(audit(en, zh))

    def test_excluded_values_are_scoped_to_the_inner_predicate(self):
        for en, correct, changed in [
            ("The count cannot be zero.", "计数不可能是零。", "计数不可能不是零。"),
            ("The answer must not equal −4.", "答案不能是负四。", "答案不能不等于负四。"),
        ]:
            self.assertNotIn("polarity", {e["code"] for e in audit(en, correct)})
            self.assertIn("polarity", {e["code"] for e in audit(en, changed)})
        self.assertFalse(audit("The offset cannot be 1.", "偏移量不能为一，也不能不是二。"))
        self.assertFalse(audit("It cannot be nonzero.", "它不可能不是零。"))

    def test_converse_and_negated_converse_use_the_same_arguments(self):
        from lecturedub_zh.semantics import _paired_claims

        en = "Closure is necessary but not sufficient for compactness."
        for zh in ("闭性是紧性的必要但非充分条件。", "紧性是闭性的充分条件，却不是必要条件。"):
            self.assertFalse(audit(en, zh))
            _, src, dst = _paired_claims(en, zh)
            self.assertEqual(src, ("compactness", "Closure"))
            self.assertEqual(dst, ("紧性", "闭性"))
        _, _, dst = _paired_claims(
            "If the fuse blows, the motor stops.", "电机停转，保险丝就会熔断。"
        )
        self.assertEqual(dst, ("电机停转", "保险丝就会熔断"))

    def test_minimal_contrasts_and_evidence(self):
        for source, good, bad, code in PAIRS:
            with self.subTest(source=source):
                en = _source_text(source)
                self.assertEqual(audit(en, good), [])
                finding = next((x for x in audit(en, bad) if x["code"] == code), None)
                self.assertIsNotNone(finding)
                self.assertTrue(finding["expected"])
                self.assertIn(finding["level"], {"review", "conflict"})
                self.assertIn(finding["message"], warnings(source, bad))

    def test_contrasting_predicates_keep_polarity_without_requiring_a_word_order(self):
        for en, good, bad in (
            ("The sequence is monotonically increasing.", "该数列单调递增。", "该数列单调递减。"),
            (
                "The variance decreases as the sample size increases.",
                "样本量越大，方差越小。",
                "样本量越大，方差越大。",
            ),
            (
                "The output is increasing but the input is decreasing.",
                "输入下降，输出上升。",
                "输入和输出都下降。",
            ),
            (
                "Independence is sufficient but not necessary.",
                "独立性不是必要条件，但它是充分条件。",
                "独立性是必要条件，却不是充分条件。",
            ),
            ("A positive result is necessary.", "阳性结果是必要条件。", "阳性结果是充分条件。"),
        ):
            with self.subTest(source=en):
                self.assertNotIn("direction", {r["code"] for r in audit(en, good)})
                hints = [r for r in audit(en, bad) if r["code"] == "direction"]
                self.assertEqual(len(hints), 1)
                self.assertEqual(hints[0]["level"], "review")
        for en, zh in (
            ("The derivative is not increasing.", "导数在下降。"),
            ("Prices rose.", "价格上涨了。"),
            ("The rate decreases.", "速率变慢了。"),
            ("A non-increasing function.", "一个单调递减的函数。"),
            ("Open `decreasing`.", "打开 `decreasing`，然后增加样本。"),
        ):
            self.assertNotIn("direction", {r["code"] for r in audit(en, zh)})

    def test_equivalent_rewording_can_exchange_roles_or_make_a_change_explicit(self):
        for source, target in (
            ("Continuity is necessary for differentiability.", "可微是连续的充分条件。"),
            ("A is a sufficient condition for B.", "B 是 A 的必要条件。"),
            ("The variance decreases as n increases.", "n 越多，方差越小。"),
            (
                "As the audience grows, the cost per person is lower.",
                "观众增加时，人均成本会降低。",
            ),
        ):
            with self.subTest(source=source):
                self.assertFalse(audit(source, target))

    def test_named_values_stay_with_their_subjects_across_clause_reordering(self):
        for source, good, swapped in (
            (
                "A takes 3 seconds and B takes 8 seconds.",
                "B 用 8 秒，A 用 3 秒。",
                "A 用 8 秒，B 用 3 秒。",
            ),
            ("Set x to 12 and y to 23.", "把 y 设为二十三，x 设为十二。", "x 为 23，y 为 12。"),
            (
                "GPU scored 0.8, CPU scored 0.5.",
                "CPU 得 0.5 分，GPU 得 0.8 分。",
                "CPU 得 0.8 分，GPU 得 0.5 分。",
            ),
        ):
            with self.subTest(source=source):
                self.assertNotIn("binding", {e["code"] for e in audit(source, good)})
                evidence = [e for e in audit(source, swapped) if e["code"] == "binding"]
                self.assertEqual(len(evidence), 1)
                self.assertNotEqual(evidence[0]["expected"], evidence[0]["observed"])
                self.assertIn(evidence[0]["message"], warnings(source, swapped))
        for source, target in (
            ("A and B take 3 and 8 seconds.", "A 用 3 秒，B 用 8 秒。"),
            ("Compare 3 and 8 in A with 8 and 3 in B.", "比较 A 中的 8 和 3，以及 B 中的 3 和 8。"),
            ("In A: x is 3, in B: x is 8.", "在 A 中，x 为 3，在 B 中，x 为 8。"),
            ("Use `x = 2` and `y = 3`.", "使用 `y = 3` 和 `x = 2`。"),
        ):
            self.assertNotIn("binding", {e["code"] for e in audit(source, target)})

    def test_role_review_requires_matching_evidence_in_both_languages(self):
        from lecturedub_zh.semantics import role_check

        source = "If the input is missing, the cursor stops."
        candidate = "如果光标停下，输入就会缺失。"
        model = Mock()
        for scores in ([1, 1, 1, 1], [7, 1, 2, 3, 1, 3, 1, 4], [1.1, 1, 1.05, 1]):
            model.source_loss.side_effect = scores
            self.assertIsNone(role_check(model, source, candidate))
        model.source_loss.reset_mock()
        model.source_loss.side_effect = [3, 1, 2, 1] * 2
        self.assertEqual(role_check(model, source, candidate), "条件与结论")
        calls = model.source_loss.call_args_list
        self.assertEqual(
            [call.kwargs["predict_chinese"] for call in calls], [False] * 4 + [True] * 4
        )
        requests = [call.args for call in calls]
        self.assertEqual(requests[:4], requests[4:])
        self.assertEqual(requests[0][0], requests[1][0])
        self.assertEqual(requests[2][0], requests[3][0])
        self.assertEqual(requests[0][1], requests[3][1])
        self.assertEqual(requests[1][1], requests[2][1])
        model.source_loss.reset_mock()
        for source, chinese in (
            ("If it is true, if we try, then it works.", "如果尝试，就能成功。"),
            ("If and only if it works, print.", "只有成功，才打印。"),
            ("Return `if x, y`.", "如果是 x，就返回 y。"),
            ("Buy 2 books and 2 pencils.", "买两本书和两支笔。"),
            ("Buy 2 books and 3 pencils.", "买两本书。"),
            ("A has 2 books and B has 3.", "A 有 3 本，B 有 2 本。"),
            ("If it works, print. Now save it.", "如果成功，打印并保存。"),
        ):
            self.assertIsNone(role_check(model, source, chinese))
        model.source_loss.assert_not_called()

    def test_compact_math_is_measured_as_spoken_without_hiding_an_omission(self):
        for source, target in (
            ("x is greater than 3.", "3 < x。"),
            ("x is not equal to 2.", "x ≠ 2。"),
            ("Keep x less than or equal to 2.", "保持 x ≤ 2。"),
            ("Consider e to the negative x squared.", "考虑 e^(-x²)。"),
        ):
            with self.subTest(source=source):
                self.assertEqual(warnings(source, target), [])
        self.assertIn("未见中文", warnings("We need to prove that x is greater than 3.", "3 < x。"))
        self.assertIn("比较符号需核对", warnings("x is greater than 3.", "3 > x。"))
        self.assertIn(
            "可能过短", warnings("Keep this entire explanation in the documentation.", "记录。")
        )

    def test_no_inference_or_false_precision_for_units_and_ambiguous_groups(self):
        self.assertEqual(audit("It's more than just an example.", "这不仅仅是个例子。"), [])
        self.assertEqual(audit("In the 1940s.", "在二十世纪四十年代。"), [])
        self.assertEqual(
            audit("The function p-sub-x is equal to a constant.", "函数 p-sub-x 等于一个常数。"), []
        )
        unclear = "e to the negative x squared over 2."
        self.assertEqual(_source_text(unclear), unclear)
        cues = [Cue(0, 4500, "P(A|B) = P(A∩B)/P(B).")]
        with (
            TemporaryDirectory() as tmp,
            patch("lecturedub_zh.translate.Translator", side_effect=AssertionError),
        ):
            result, _ = _load(cues, {}, Path(tmp))
        self.assertEqual(result[0].text, "P(A|B) = P(A∩B)/P(B)。")

    def test_temporal_notation_is_distinct_from_seconds_variables_and_code(self):
        from lecturedub_zh.translate import terms_for
        from lecturedub_zh.language import spoken

        en = "This work dates back to the 1940s."
        self.assertEqual(terms_for(en, {})["1940s"], "1940年代")
        for good in (
            "追溯到 1940 年代。",
            "追溯到一九四零年代。",
            "在 20 世纪 40 年代。",
            "在二十世纪四十年代。",
        ):
            with self.subTest(target=good):
                self.assertEqual(warnings(en, good), [])
                self.assertNotIn("秒", spoken(good))
        for bad in ("在 1940s。", "1940 秒之前。", "在1940年。", "在21世纪40年代。"):
            with self.subTest(target=bad):
                self.assertIn("年代需核对", warnings(en, bad))
        for years in ("From the 1980s to the 1990s.", "From 20s to the 30s."):
            self.assertEqual(_source_text(years), years)
        self.assertEqual(terms_for("Wait for 1940s.", {})["1940s"], "1940s")
        self.assertIn("秒", spoken("等 1940s。"))
        self.assertNotIn("数值与单位需核对", warnings("Delay 1940 s.", "延迟 1940 秒。"))
        self.assertIn("数值与单位需核对", warnings("Delay 1940s.", "延迟 1940 年代。"))
        self.assertEqual(warnings("Copy `the 1940s`.", "复制 `the 1940s`。"), [])
        self.assertEqual(_source_text("s to the third power."), "s^3.")

    def test_decimal_scale_uses_the_complete_value_in_both_languages(self):
        for src, good, wrong in (
            (
                "A 3.7 million parameter model.",
                "一个 370 万参数的模型。",
                "一个 3.7 万参数的模型。",
            ),
            ("Store 4 billion samples.", "保存四十亿个样本。", "保存 4 亿个样本。"),
            ("Use 400 million entries.", "使用 4 亿条记录。", "使用 400 万条记录。"),
            ("Measured 250 million events.", "共测得 2.5 亿次事件。", "共测得 250 次事件。"),
            ("Use 1,000 rows.", "使用一千行。", "使用一百万行。"),
            ("A 2 trillion byte limit.", "限制为两万亿字节。", "限制为两亿字节。"),
            ("Select rows 1,2,3.", "选择第 1、2、3 行。", "选择第 123 行。"),
            ("A 2 trillion byte limit.", "限制为 2 万亿字节。", "限制为 2 亿字节。"),
            ("Include 1.5 thousand values.", "包含 1500 个数值。", "包含 1.5 个数值。"),
            ("2 clients.", "两个客户端。", "两亿个客户端。"),
        ):
            with self.subTest(source=src):
                self.assertNotIn("数字需核对", warnings(src, good))
                self.assertIn("数字需核对", warnings(src, wrong))
        self.assertNotIn("数字需核对", warnings("Take 1/2 of them.", "取其中一半。"))
        self.assertIn("数字需核对", warnings("Take 1/2 and add 2.", "取一半并相加。"))
        self.assertNotIn("运算顺序需核对", warnings("Use (1/2).", "采用 1/2。"))
        self.assertNotIn("数值与单位需核对", warnings("Allocate 1,024 MB.", "分配 1024 MB。"))
        self.assertNotIn("数值与单位需核对", warnings("Allocate 1024 MB.", "分配 1,024 MB。"))
        self.assertNotIn("数字需核对", warnings("Use 16 kHz.", "使用 16 千赫兹。"))
        self.assertNotIn("数字需核对", warnings("Use 64 samples.", "使用 64 个样本。"))

    def test_unit_checks_require_matching_quantities_not_partial_strings(self):
        for en, good, bad in (
            ("Allow 3 ms and 13 ms.", "允许三毫秒和十三毫秒。", "允许三秒和十三毫秒。"),
            ("Store 8 GB in 28 GB.", "在 28 GB 中存 8 GB。", "在 28 GB 中存 8 MB。"),
            ("Keep 1% and 11%.", "保留 11% 和 1%。", "保留 11% 和 1。"),
            ("Use 2%.", "用百分之二。", "用百分之二十。"),
            ("Wait 5 seconds.", "等 5 秒。", "等 0.5 秒。"),
            ("Every 5 seconds.", "每 5 秒一次。", "每 15 秒一次。"),
            ("Set -0.25%.", "设为负百分之零点二五。", "设为百分之零点二五。"),
            ("Keep it at 20°C.", "保持在二十摄氏度。", "保持在负二十摄氏度。"),
            ("Record for 50 ms.", "记录 50 ms。", "记录 50 msecX。"),
            ("Read -4.5 dB.", "读出负四点五分贝。", "读出四点五分贝。"),
        ):
            with self.subTest(source=en):
                self.assertNotIn("unit", {r["code"] for r in audit(en, good)})
                self.assertIn("unit", {r["code"] for r in audit(en, bad)})

    def test_spoken_fraction_stays_one_operand_when_raised_to_a_power(self):
        from lecturedub_zh.language import spoken

        for spoken_source, notation in [
            ("two thirds squared.", "(2/3)^2."),
            ("Three-halves cubed.", "(3/2)^3."),
            ("1 half raised to the power k.", "(1/2)^(k)."),
            ("Two fifths to the power of four.", "(2/5)^4."),
            ("(x + 1) squared.", "(x + 1)^2."),
            ("f of (x+1).", "f(x+1)."),
            ("O of (n+1).", "O(n+1)."),
            ("x to the power (m + 1).", "x^(m + 1)."),
            ("x to the power of two thirds.", "x^(2/3)."),
            ("an eighth of the data.", "1/8 of the data."),
        ]:
            with self.subTest(source=spoken_source):
                self.assertEqual(_source_text(spoken_source), notation)
        self.assertNotEqual(spoken(_source_text("two thirds squared.")), spoken("2/3^2."))
        self.assertIn("三分之二", spoken(_source_text("two thirds squared.")))
        for literal in (
            "a half-hour walk",
            "an eighth layer",
            "a third party",
            "two-thirds.py",
            "x/2 squared",
            "three divided by two squared",
            "2/3^2",
        ):
            with self.subTest(literal=literal):
                self.assertEqual(_source_text(literal), literal)

    def test_quantitative_content_survives_prose_and_technical_boundaries(self):
        for en, good, bad in (
            (
                "The band covers the middle half of the observations.",
                "带内是中间一半的观测值。",
                "带内是中间部分的观测值。",
            ),
            ("Keep half the radius.", "保留半径的 50%。", "保留半径。"),
            ("Half of the samples.", "样本的二分之一。", "样本的三分之一。"),
            (
                "Half the signal is positive and half of it is zero.",
                "信号一半为正，另一半为零。",
                "信号一半为正，1.5 处为零。",
            ),
            ("We need 1/2.", "需要 1/2。", "需要 1/20。"),
            ("Take 3/4.", "取四分之三。", "取十四分之三。"),
            ("Take 3/4.", "取 3/4。", "取四分之三十。"),
        ):
            with self.subTest(source=en):
                self.assertNotIn("分子分母需核对", warnings(en, good))
                self.assertIn("分子分母需核对", warnings(en, bad))
        for src, zh in (
            ("The half-life.", "半衰期。"),
            ("Set `half of 1/2`.", "设为 `half of 1/2`。"),
        ):
            self.assertNotIn("分子分母需核对", warnings(src, zh))

    def test_logarithm_base_ends_at_the_argument_delimiter(self):
        from lecturedub_zh.language import spoken

        for source, expression, script in [
            ("log base one half of p.", "log_{1/2}(p)。", "以二分之一为底，p 的对数。"),
            ("log base 3/4 of y.", "log_{3/4}(y)。", "以四分之三为底，y 的对数。"),
            ("log base b of n.", "log_b(n)。", "以 b 为底，n 的对数。"),
            ("log base pi of x.", "log_{π}(x)。", "以派为底，x 的对数。"),
            ("log base 0.5 of q.", "log_{0.5}(q)。", "以零点五为底，q 的对数。"),
            ("log base (1/2) of p.", "log_{1/2}(p)。", "以二分之一为底，p 的对数。"),
        ]:
            with self.subTest(source=source):
                line = _infer(None, source, {}, None, 5)
                self.assertEqual(line.text, expression)
                self.assertEqual(spoken(line.text), script)
                self.assertEqual(line.notes, [])
        src = "The log base one half of p."
        self.assertIn("对数底数与实参需核对", warnings(src, "看 log_2(p)。"))
        self.assertEqual(
            _source_text("log base 2 of 1 divided by p."), "log base 2 of 1 divided by p."
        )
        self.assertEqual(
            _source_text("log base one half of this distribution."),
            "log base 1/2 of this distribution.",
        )

    def test_function_arguments_and_ambiguous_power_scope(self):
        source = _source_text("Consider f of x times g of y.")
        self.assertEqual(source, "Consider f(x) times g(y).")
        self.assertEqual(audit(source, "考虑 f(x) 乘以 g(y)。"), [])
        self.assertIn("函数与实参需核对", warnings(source, "考虑 f 乘以 x 再乘以 g 和 y。"))
        self.assertEqual(_source_text("The square of negative two."), "(-2)^2.")
        self.assertIn("口述公式的运算范围有歧义", warnings("negative two squared", "负二的平方。"))
        self.assertIn(
            "口述公式的运算范围有歧义",
            warnings("e to the negative x squared over 2.", "e 的负 x 平方除以二。"),
        )
        self.assertEqual(audit("The speed is 3 m/s.", "速度为3米/秒。"), [])

    def test_repair_restores_exact_technical_literals(self):
        source = "Run python3 train.py --seed 42."
        masked, saved = _masked(source)
        self.assertEqual(saved, ["train.py", "--seed"])
        self.assertEqual(_restore(masked, saved), source)
        for text in ("<x1/><x0/>", "<x0/><x0/>", "<x0/>", "<x1/>", "<x0/><x1/><x2/>"):
            self.assertIsNone(_restore(text, saved))
        model = Mock()
        model.generate.side_effect = [
            "运行 python3 train.py --size 42。",
            "运行 python3 <x0/> <x1/> 42。",
        ]
        repaired = _infer(model, source, {}, None, 7)
        self.assertEqual(repaired.text, "运行 python3 train.py --seed 42。")
        self.assertFalse(repaired.notes)

    def test_spoken_coefficients_and_signs_are_structural(self):
        from lecturedub_zh.language import spoken

        for source, display, reading in (
            ("three z minus y equals zero.", "3z − y 等于 0。", "三乘以 z 减 y 等于零。"),
            ("minus x plus two y equals three.", "−x + 2y 等于 3。", "负 x 加二乘以 y 等于三。"),
            ("x equals minus twelve.", "x 等于 −12。", "x 等于负十二。"),
            ("x minus negative two equals y.", "x − (−2) 等于 y。", "x 减负二等于 y。"),
        ):
            with self.subTest(source=source):
                line = _infer(None, source, {}, None, 4)
                self.assertEqual(line.text, display)
                self.assertEqual(line.notes, [])
                self.assertEqual(spoken(line.text), reading)

    def test_embedded_equations_keep_qualifiers_without_guessing_scope(self):
        for source, normalized in (
            ("If two x minus y equals zero,", "If 2x − y = 0,"),
            ("and minus a plus, say, four b equals five.", "and say, −a + 4b = 5."),
            ("Three z plus y equals zero, let's say,", "3z + y = 0, let's say,"),
        ):
            self.assertEqual(_source_text(source), normalized)
            self.assertIn("运算顺序需核对", warnings(source, "比如，3z − y = 1。"))
        for text in (
            "If negative x squared plus y equals zero,",
            "Where one divided by two x equals y.",
            "If the sum of x and y equals z.",
            "Store `minus one and two` in a file.",
            "x minus one and two.",
            "One and negative two point five.",
            "Test vector zero three.",
            "Two minus one and three.",
            "Take three and minus five hundredths.",
            "Three divided by minus two x equals five.",
            "Minus x squared equals one.",
        ):
            self.assertEqual(_source_text(text), text)
        for source in ("Minus x squared equals one.", "y equals minus x squared."):
            self.assertIn("口述公式的运算范围有歧义", warnings(source, "y = −x²。"))
        self.assertEqual(_source_text("x minus y squared equals z."), "x minus y^2 equals z.")

    def test_dictated_scalar_and_list_boundaries(self):
        for source, normalized in (
            ("If x is minus seven, continue.", "If x is −7, continue."),
            ("The result must be negative 2.5.", "The result must be −2.5."),
            ("I get a one and a one and a minus three.", "I get 1, 1 and −3."),
            ("A negative two and an eight that give six.", "−2 and 8 that give six."),
            (
                "That matrix times this vector is twelve seven.",
                "That matrix times this vector is (12, 7).",
            ),
            ("The coordinates are 4 3 7 6?", "The coordinates are (4, 3, 7, 6)?"),
        ):
            self.assertEqual(_source_text(source), normalized)
        for text in (
            "The point one two.",
            "Test vector one two.",
            "The vector is zero minus one.",
            "The vector is zero point one two.",
            "The solution is one two.",
            "The right-hand side is 3 000.",
            "The value is minus one point five.",
            "It would be minus three hundred.",
            "The answer is minus one over x.",
            "A one and a two-bedroom apartment.",
            "A one and a minus two percent change.",
            "Use `vector is seven four` here.",
        ):
            self.assertEqual(_source_text(text), text)
        ambiguous = "The plane is spanned by the vectors a one and a two."
        self.assertEqual(_source_text(ambiguous), ambiguous)
        self.assertIn("口述字母与下标的关系有歧义", warnings(ambiguous, "平面由向量一和二张成。"))
        self.assertIn("数值正负号需核对", warnings("x is minus two.", "x 是减二。"))

    def test_named_component_values_do_not_imply_a_product(self):
        source = "For this component I have a three and a minus three that give zero."
        self.assertEqual(warnings(source, "这个分量里有 3 和 −3，结果是零。"), [])
        self.assertIn(
            "列举分量时可能增加了运算", warnings(source, "这个分量里有 3 和 −3，相乘得到零。")
        )
        self.assertEqual(
            warnings("The components 4 and 5 have product 20.", "分量 4 和 5 相乘得到 20。"), []
        )

    def test_signed_values_can_be_a_list_even_when_asr_omits_the_commas(self):
        src = "Minus eleven minus eleven plus eleven."
        self.assertEqual(_source_text(src), src)
        for zh in ("负十一、负十一、正十一。", "−11 − 11 + 11。"):
            self.assertIn("口述正负号与加减运算有歧义", warnings(src, zh))
        result = _infer(None, src[:-1] + " equals minus eleven.", {}, None, 6)
        self.assertEqual(result.text, "−11 − 11 + 11 等于 −11。")
        self.assertEqual(result.notes, [])

    def test_every_entry_in_a_spoken_list_keeps_its_sign(self):
        src = "The second row is negative 1, 8, negative 1."
        self.assertEqual(_source_text(src), "The second row is −1, 8, −1.")
        self.assertEqual(warnings(src, "第二行是负一、八、负一。"), [])
        for zh in ("第二行是负一、八、一。", "第二行是负一、八。"):
            self.assertIn("各分量的数值与顺序需核对", warnings(src, zh))
        src = "Integers like negative two, negative one, zero, one, and 2 onward."
        self.assertEqual(_source_text(src), "Integers like −2, −1, 0, 1, and 2 onward.")
        for src in ("Use x minus two, three, and four.", "Point two, negative five."):
            self.assertEqual(_source_text(src), src)

    def test_exact_sign_evidence_and_clause_boundary(self):
        src = "This column has a minus four and a two and the last entry is a minus seven."
        self.assertEqual(_source_text(src), "This column has −4 and 2 and the last entry is −7.")
        self.assertNotIn("数值正负号需核对", warnings("x is minus one.", "x 是负1。"))
        self.assertIn("数值正负号需核对", warnings("x is −1.", "x 是 1，y 是 −12。"))
        repeated = "x is −1 and y is −1."
        self.assertIn("数值正负号需核对", warnings(repeated, "x 是 −1 而 y 是 1。"))
        self.assertNotIn("数值正负号需核对", warnings(repeated, "x 和 y 都是负一。"))

    def test_keep_distinct_vector_claims_even_when_whole_lists_change_order(self):
        source = "If the right-hand side B is twelve seven, the solution would be one two."
        self.assertEqual(
            _source_text(source),
            "If the right-hand side B is (12, 7), the solution would be (1, 2).",
        )
        self.assertEqual(warnings(source, "当右端 B 是（12，7）时，解为（1，2）。"), [])
        self.assertEqual(warnings(source, "解为（1，2），条件是右端 B 是（12，7）。"), [])
        self.assertIn(
            "向量与分量的对应需核对", warnings(source, "若右端 B 是（1，2），解为（12，7）。")
        )
        for wrong in ("十二点七", "（7，12）", "（12，12）"):
            self.assertIn(
                "各分量的数值与顺序需核对", warnings(source, f"右端 B 为{wrong}，解是（1，2）。")
            )

    def test_components_are_ordered_inside_each_list(self):
        for src, good, bad in (
            ("One and minus four in the second row.", "第二行是一和负四。", "第二行是一减四。"),
            (
                "The column vector five zero two.",
                "列向量的分量为五、零、二。",
                "列向量为二、零、五。",
            ),
            ("The coordinates are 4 and 4.", "坐标是（4，4）。", "坐标是 4。"),
            (
                "The first row is 1 and 2, the second row 3 and 4.",
                "第二行是三和四，第一行是一和二。",
                "第一行是二和一，第二行是三和四。",
            ),
        ):
            with self.subTest(src=src):
                self.assertEqual(warnings(src, good), [])
                self.assertIn("各分量的数值与顺序需核对", warnings(src, bad))
        self.assertEqual(_source_text("negative six and five in row two."), "−6 and 5 in row two.")
        source = "The first row is 3 and 4, the second row 8 and 9."
        for swapped in ("第一行 8 和 9，第二行 3 和 4。", "第一列 3 和 4，第二列 8 和 9。"):
            self.assertIn("矩阵行列与分量需核对", warnings(source, swapped))
        self.assertFalse(warnings(source, "第 2 行为八、九，第一行是三和四。"))

    def test_an_intact_list_does_not_authorize_a_new_calculation(self):
        for source, literal, computed in (
            ("The column contains 7 and 8.", "这一列有7和8。", "这一列是7和8之积。"),
            ("The coordinates are 5 and 6.", "坐标为五和六。", "把坐标五和六相除。"),
            ("Take the vector with entries 3 and 9.", "取分量为3和9的向量。", "把3和9加到向量上。"),
            ("The second row is 8 and 2.", "第二行是8和2。", "第二行是8和2之差。"),
            ("Here the right-hand column has 8 and 2.", "右列有八和二。", "右列取八和二之差。"),
        ):
            self.assertEqual([], warnings(source, literal))
            self.assertIn("列举分量时可能增加了运算", warnings(source, computed))
        for source, target in (
            ("Add the vectors 1 and 2.", "把向量1和2相加。"),
            ("Multiply the coordinates 8 and 4.", "把坐标八和四相乘。"),
            ("Find the quotient of entries 3 and 5 in that column.", "求这一列中3和5之商。"),
            ("Find the difference of coordinates 4 and 3.", "求坐标4和3之差。"),
            ("Sum the entries 2 and 3 of this column.", "这一列取二和三之和。"),
            ("This vector has entries 6 and 2 after x-y.", "x和y之差对应的向量分量是六和二。"),
        ):
            self.assertNotIn("列举分量时可能增加了运算", warnings(source, target))
        # Plural indices identify objects, and may move with their labels.
        self.assertEqual([], warnings("Rows 4 and 5 are empty.", "第5行和第4行都是空的。"))

    def test_closed_statements_keep_display_and_pronunciation_without_mt(self):
        from lecturedub_zh.language import spoken

        examples = [
            (
                "x squared plus y squared equals r squared.",
                "x^2 + y^2 等于 r^2。",
                "x 的平方加 y 的平方等于 r 的平方。",
            ),
            ("f of x times g of y.", "f(x) × g(y)。", "f x 乘以 g y。"),
            ("P of A given B.", "P(A|B)。", "在 B 条件下，A 的概率。"),
            ("log base 2 of q sub i.", "log_2(q_i)。", "以二为底，q 下标 i 的对数。"),
            ("Big O of n squared.", "O(n^2)。", "大 O，n 的平方。"),
            ("two to the power twenty-one.", "2^21。", "二的二十一次方。"),
            ("x to the negative one half.", "x^(-1/2)。", "x 的幂，指数是负二分之一。"),
            ("two to the negative 10.", "2^(-10)。", "二的负十次方。"),
            ("sigma squared.", "σ^2。", "西格玛的平方。"),
            ("square root of two.", "√2。", "根号二。"),
            ("square-root-of-pi.", "√π。", "根号派。"),
            ("square root of x sub k.", "√x_k。", "根号 x 下标 k。"),
        ]
        model = Mock()
        for src, text, speech in examples:
            with self.subTest(source=src):
                result = _infer(model, src, {}, None, 4)
                self.assertEqual(result.text, text)
                self.assertEqual(result.notes, [])
                self.assertEqual(spoken(text), speech)
        model.generate.assert_not_called()
        model.source_loss.assert_not_called()

    def test_spoken_and_written_operators_share_operand_boundaries(self):
        from lecturedub_zh.language import spoken

        for source, written in [
            ("e to the negative x²", "e^(-x²)"),
            ("e to the negative x^2", "e^(-x^2)"),
            ("Big O of n²", "O(n²)"),
            ("Big O of n_i^3", "O(n_i^3)"),
            ("P of A given B_i", "P(A|B_i)"),
            ("log base 2 of q_i", "log_2(q_i)"),
            ("f of x₁", "f(x₁)"),
        ]:
            with self.subTest(source=source):
                self.assertEqual(_source_text(source), written)
                self.assertEqual(spoken(_source_text(source)), spoken(written))

    def test_verbal_operators_bind_across_word_hyphens_only(self):
        from lecturedub_zh.language import spoken

        for phrase in (
            "x squared",
            "2 cubed",
            "Big O of n squared",
            "r sub k",
            "f of x",
            "e to the negative y squared",
            "log base two of q sub i",
        ):
            for sep in ("-", "‑"):
                with self.subTest(phrase=phrase, sep=sep):
                    compound = phrase.replace(" ", sep)
                    result = _source_text(compound)
                    self.assertNotEqual(result, compound)
                    self.assertEqual(result, _source_text(phrase))
                    self.assertEqual(spoken(result), spoken(_source_text(phrase)))
        for text in (
            "The x-axis and y-axis.",
            "cross-entropy",
            "x-y",
            "x-3",
            "2-1",
            "x-pi",
            "test/x-squared",
            "x-squared.txt",
            "--x-squared",
            "\x60x-squared\x60",
        ):
            self.assertEqual(_source_text(text), text)
        self.assertEqual(_source_text("x-y-squared"), "x-y^2")

    def test_symbols_with_a_spoken_form_are_not_empty_translations(self):
        from lecturedub_zh.translate import _grade

        for value in ("√π", "σ²", "Ω"):
            line = _grade(value, value, 2, 5.7)
            self.assertIsNotNone(line)
            self.assertNotIn("空译", line.notes)
            self.assertGreater(line.duration, 0)
        for value in ("", " ... ", "。？！", "()"):
            self.assertIsNone(_grade("A test.", value, 2, 5.7))

    def test_radical_argument_and_scope(self):
        from lecturedub_zh.notation import verbal_math

        for source, correct, other in [
            ("√2", "二的平方根", "根号二十"),
            ("√π", "圆周率的平方根", "圆周率的平方"),
            ("√σ", "西格玛的平方根", "西格玛的平方"),
            ("sqrt(x)", "根号 x", "根号 y"),
        ]:
            with self.subTest(source=source):
                self.assertEqual(audit(source, correct), [])
                self.assertIn("radical", {r["code"] for r in audit(source, other)})
        self.assertEqual(
            verbal_math("square root of x over 2, then y squared."),
            ("square root of x over 2, then y^2.", ("square root of x over 2",)),
        )
        literal = "Keep \x60square root of two\x60 in the file."
        self.assertEqual(_source_text(literal), literal)
        self.assertNotIn("√2", _source_text("square root of two and a half."))

    def test_radical_hint_requires_a_complete_operator_sequence(self):
        from lecturedub_zh.translate import terms_for

        for phrase, speech in [
            ("square root of 3 times sigma", "根号三乘以西格玛"),
            ("square root of x squared plus y squared", "根号x的平方加y的平方"),
            ("square root of 2 over 2", "根号二除以二"),
        ]:
            with self.subTest(source=phrase):
                self.assertEqual(terms_for(phrase, {})[phrase], speech)
                self.assertEqual(terms_for(phrase, {phrase: "自定义"})[phrase], "自定义")
                self.assertIn("scope", {e["code"] for e in audit(phrase, speech)})
        self.assertEqual(
            terms_for("square root of all this, square root of n times the original", {}), {}
        )

    def test_unknown_scope_remains_open_and_auditable(self):
        from lecturedub_zh.language import spoken

        for text in (
            "log base 2 of 1 divided by p.",
            "the square root of 2 times sigma.",
            "square root of x squared plus y squared.",
            "square root of x² over 2.",
            "square root of 2 pi.",
            "square root of 1/2.",
            "log base 2 of 3 to the fifth.",
            "f of x squared.",
            "p-sub-x-plus-y.",
            "q sub m minus n.",
            "e-to-the-negative-x-squared-over-two.",
            "f of x².",
            "e to the negative x²/2.",
            "P of A given B + C.",
            "e to the negative x squared plus y squared.",
            "x divided by sigma squared.",
            "Two to the power one hundred and one.",
        ):
            with self.subTest(text=text):
                self.assertEqual(_source_text(text), text)
                self.assertIn("scope", {r["code"] for r in audit(text, "有待核查。")})
        from lecturedub_zh.notation import verbal_math

        self.assertEqual(
            verbal_math("h of x squared is equal to f of y."),
            ("h of x squared is equal to f(y).", ("h of x squared",)),
        )
        code = "Use \x60x squared\x60 in test.py."
        self.assertEqual(_source_text(code), code)
        self.assertEqual(spoken("theta.py"), "theta 点 P Y。")
        self.assertIn("西塔", spoken("sin(theta)"))
        self.assertIn("下标", spoken(_source_text("q sub i")))

    def test_embedded_examples_keep_spacing_punctuation_and_spelling(self):
        from lecturedub_zh.language import spoken
        from lecturedub_zh.subtitles import compact, import_subtitles
        from lecturedub_zh.translate import _fraction_hints, _powers, _render_math, terms_for

        code = '\x60print("<i>  one half &amp; x^2")\x60'
        source = f"Run {code} with a-half.py --a-half /a-half/a-half.txt."
        self.assertEqual(_source_text(source), source)
        self.assertEqual(_fraction_hints(source), {})
        self.assertEqual(_powers(source), {})
        self.assertEqual(compact(source), source)
        self.assertNotIn("one", terms_for(source, {"one": "一"}))
        subtitles = f"1\n00:00:00,000 --> 00:00:03,000\n{source}\n"
        self.assertEqual(import_subtitles(subtitles, 3000)[0].text, source)
        self.assertIn("双引号", spoken(code))
        self.assertNotIn("平方", spoken(code))
        self.assertIn("脱字符", spoken(code))
        self.assertEqual(_render_math("One third.", "\x60三分之一\x60"), "\x60三分之一\x60")
        text = "Consider e to the negative x squared."
        self.assertEqual(terms_for(_source_text(text), {}), {"e^(-x^2)": "e^(-x^2)"})
        self.assertEqual(_render_math(text, "看 e^(-x^2)"), "看 e^(-x^2)")
        self.assertEqual(_render_math("x squared", "看 x^2+y"), "看 x^2+y")
        self.assertEqual(_source_text("A third of them."), "1/3 of them.")

    def test_alphanumeric_variables_remain_whole_operands(self):
        from lecturedub_zh.language import spoken
        from lecturedub_zh.translate import terms_for

        text = "q2 squared plus y1 squared."
        result = _infer(None, text, {}, None, 4)
        self.assertEqual(result.text, "q2^2 + y1^2。")
        self.assertEqual(result.notes, [])
        self.assertEqual(spoken(result.text), "q 二的平方加 y 一的平方。")
        self.assertEqual(spoken("2x1 + 3x2"), "二乘以 x 一加三乘以 x 二。")
        self.assertEqual(spoken("z_2"), "z 下标二。")
        self.assertEqual(spoken("z2"), "z 二。")
        self.assertEqual(spoken("f1(x)"), "f 一 x。")
        self.assertEqual(spoken("128D 空间"), "一百二十八 D 空间。")
        self.assertEqual(terms_for("Call p3.", {}), {"p3": "p3"})
        self.assertEqual(_masked("Open x2.py and compare x1 to x2.")[1], ["x2.py", "x1", "x2"])
        self.assertEqual(audit("x1 is less than y2.", "y2 大于 x1。"), [])
        self.assertFalse(audit("A result by Erdős.", "厄多斯的一个结果。"))
        self.assertIn("比较符号需核对", warnings("x1 is less than y2.", "y2 小于 x1。"))
        for src, wrong in [
            ("The distance is h1.", "距离为一小时。"),
            ("Use x1 here.", "这里用 x10。"),
            ("Consider x1 squared.", "看 x 乘以一的平方。"),
            ("Add p1 and p2.", "把 p2 与 p2 相加。"),
        ]:
            with self.subTest(src=src):
                self.assertIn("变量需核对", warnings(src, wrong))

    def test_variable_mentions_do_not_count_files_units_or_identifier_prefixes(self):
        from lecturedub_zh.semantics import variable_deficit

        self.assertEqual(variable_deficit("Wait 5 s.", "等五秒。"), 0)
        source = "In x1.py, pass x1 and use x1 again."
        self.assertEqual(variable_deficit(source, "在 x1.py 里传入 x1，再用 x10。"), 1)
        self.assertEqual(variable_deficit(source, "在 x1.py 里传入 x1，再用 x1。"), 0)

    def test_operator_changes_and_longer_power_prefixes_are_not_equivalent(self):
        for src, good, wrong in [
            ("x squared", "x 的二次方", "x^20"),
            ("x - y", "x 减去 y", "x 加 y"),
            ("f of x times g of y.", "f(x) × g(y)。", "f(x) - g(y)。"),
            ("x + 2", "x 加上 2", "x+20"),
            ("log base 2 of q sub i", "log_2(q_i)", "log_3(q_i)"),
            ("1e3", "1e3", "1e-3"),
        ]:
            with self.subTest(src=src):
                self.assertFalse(audit(_source_text(src), good))
                self.assertTrue(audit(_source_text(src), wrong))
        source = "It is not going to necessarily run at all."
        self.assertTrue(audit(source, "未必就会完全跑不起来。"))
        self.assertFalse(audit(source, "它未必能运行。"))
