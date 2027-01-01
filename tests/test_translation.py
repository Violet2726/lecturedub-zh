"""Coverage checks for group translation and preservation of technical speech."""

import unittest
from unittest.mock import MagicMock
from lecturedub_zh.common import DubError
from lecturedub_zh.translate import (
    _dictation,
    _numeral,
    _render_math,
    _powers,
    _infer,
    _python_cue,
    _Line,
    _reflow,
    _source_text,
    _translate_group,
    suggest_terms,
    terms_for,
    warnings,
)
from lecturedub_zh.subtitles import Cue
from lecturedub_zh.synthesize import spoken


class LocalTranslation(unittest.TestCase):
    def test_only_restore_spoken_names_in_a_recognized_python_context(self):
        lecture = [
            Cue(0, 3000, "Our Python function call returns none."),
            Cue(3000, 6000, "The variables are in local scope."),
        ]
        terms = suggest_terms(lecture)
        cue = Cue(6000, 9000, "And none is a value of type none type.")
        updated = _python_cue(cue, terms, set(terms))
        self.assertEqual(updated, Cue(6000, 9000, "And None is a value of type NoneType."))
        self.assertEqual(cue.text, "And none is a value of type none type.")
        self.assertEqual(_python_cue(cue, {}, set()), cue)
        self.assertEqual(_python_cue(cue, terms | {"none type": "空类型"}, set(terms)), cue)
        for text in (
            "None of them will return none of these.",
            "Compare `none` and 'none' with \"none\".",
            "Use --none with src/none or none.txt and a_none.",
        ):
            q = Cue(0, 3000, text)
            self.assertEqual(_python_cue(q, terms, set(terms)), q)
            self.assertNotIn("None", terms_for(text, terms))

    def test_grid_dimensions_keep_order_and_distinguish_sizes_from_arithmetic(self):
        for source, expected in (
            ("We begin with a four-by-three image.", "We begin with a 4×3 image."),
            ("The kernel is 2 by 4.", "The kernel is 2×4."),
            ("Use a 28-by-28 pixel grid.", "Use a 28×28 pixel grid."),
            ("The next two by three section.", "The next 2×3 section."),
            ("A one-by-one filter.", "A 1×1 filter."),
            ("The resolution is 1280 by 720.", "The resolution is 1280×720."),
            ("A 36 by 24 mm negative.", "A 36×24 mm negative."),
        ):
            self.assertEqual(_source_text(source), expected)
        for source in (
            "Divide 120 by 4 rows.",
            "Multiply 20 by 8.",
            "They move one by one.",
            "Increase 3 by 4.",
            "Read a three-by-three-dimensional label.",
            "Inspect a twenty-three by five matrix.",
            "The step size is 3.5 by 4.",
            "The input shape is 3 by 8 by 8.",
            "The size is 7 by 1/2.",
            "The grid is two by four hundred.",
            "The array is two by three point five.",
            "Reduce 6 by 3 mm.",
            "Increase the speed from 40 by 4 km/h.",
        ):
            self.assertEqual(_source_text(source), source)
        en = "Consider a two by five matrix."
        for zh in ("看一个 2×5 矩阵。", "看这个两行五列的矩阵。", "考虑一个二乘五矩阵。"):
            self.assertEqual(warnings(en, zh), [])
        for zh in ("看一个 5×2 矩阵。", "它是五行两列。", "矩阵的第二行五列。"):
            self.assertIn("运算顺序需核对", warnings(en, zh))
        self.assertEqual(spoken("一个 2×5 矩阵。"), "一个二乘五矩阵。")
        self.assertEqual(spoken("分辨率为 1280×720。"), "分辨率为一千二百八十乘七百二十。")
        self.assertEqual(spoken("2×5 = 10。"), "二乘以五等于十。")

    def test_ascii_dimensions_keep_axes_attached_to_their_object(self):
        for source in ("A 3x4 matrix.", "The matrix is 3 X 4.", "Use 3 x4 matrices."):
            with self.subTest(source=source):
                self.assertIn("3×4", terms_for(source, {}).values())
                for zh in ("一个3x4矩阵。", "使用三行四列的矩阵。"):
                    self.assertFalse(warnings(source, zh))
                for zh in ("一个4x3矩阵。", "使用四行三列的矩阵。", "这是3加4。"):
                    self.assertIn("运算顺序需核对", warnings(source, zh))
        self.assertEqual(spoken("一个3X4卷积层"), "一个三乘四卷积层。")
        self.assertEqual(spoken("图像的3 x 4区域"), "图像的三乘四区域。")
        self.assertEqual(spoken("分辨率是 320x240。"), "分辨率是三百二十乘二百四十。")
        self.assertEqual(spoken("6x4cm 的底片"), spoken("6×4 厘米的底片"))
        self.assertEqual(spoken("2x3 + 2x4 = 8"), "二乘以 x 三加二乘以 x 四等于八。")
        for text in (
            "2x3",
            "2x3.1 matrix",
            "2x3x4 tensor",
            "1.2x3 matrix",
            "pixels_2x3",
            "2x3.py",
            "--size=2x3",
            "0x23 pixels",
            "a 2x3 mm/s adjustment",
            "the size is 2x3 + y",
            "a 4 x 2 x 3 tensor",
            "`2x3 matrix`",
        ):
            self.assertNotIn("×", "".join(terms_for(text, {}).values()), text)

    def test_reconstruct_only_a_whole_spoken_product_or_sum(self):
        source = "7 times zero plus 13 times negative 1 plus 5 times two,"
        formula = "7 × 0 + 13 × (−1) + 5 × 2"
        line = _infer(None, source, {}, None, 6)
        self.assertEqual(line.text, formula + "，")
        self.assertEqual(line.notes, [])
        self.assertEqual(spoken(line.text), "七乘以零加十三乘以负一加五乘以二。")
        lead = "For this patch, I'll say "
        self.assertEqual(_source_text(lead + source), lead + formula + ",")
        self.assertIn("运算顺序需核对", warnings(lead + source, "比如 7×0 + 13 + 5×2。"))
        self.assertEqual(_source_text("and so on, plus 30 times 5."), "and so on, plus 30 × 5.")
        for text in (
            "It is at least 3 times 4 percent.",
            "Now compute 3 times 4 over x.",
            "It was, say, three times more than two.",
        ):
            self.assertEqual(_source_text(text), text)
        same = "Use x + 1 in this position."
        self.assertIn("未见中文", warnings(same, same))

    def test_specialized_terms_follow_the_lecture_domain(self):
        def terms(text):
            return suggest_terms([Cue(0, 1000, text)])

        algebra = terms("Compare linear equations, coefficients and the matrix form.")
        self.assertEqual(algebra["column picture"], "列视角")
        self.assertEqual(algebra["row picture"], "行视角")
        self.assertNotIn("column picture", terms("Edit the column picture for this article."))
        active = terms("In image convolution we apply a kernel to neighboring pixels.")
        self.assertEqual(active["kernel"], "卷积核")
        self.assertEqual(active["feature map"], "特征图")
        self.assertEqual(active["stride length"], "步幅")
        for src in (
            "The operating system kernel loads an image and handles pixels.",
            "This matrix has a nontrivial kernel.",
            "A kernel function for convolution of signals.",
        ):
            self.assertNotIn("kernel", terms(src))

    def test_exponent_values_survive_translation(self):
        text = "It will be two to the power four hundred."
        self.assertEqual(_source_text(text), "It will be 2^400.")
        self.assertEqual(_powers(text), {"2^400": "二的四百次方"})
        self.assertIn("幂次需核对", warnings(text, "它等于二的四次方。"))
        self.assertNotIn("幂次需核对", warnings(text, "结果是二的四百次方。"))
        self.assertEqual(_render_math(text, "结果是 2 ^ 400。"), "结果是 二的四百次方。")
        self.assertEqual(
            _powers("2 to the 2000 plus two to the four hundred."),
            {"2^2000": "二的两千次方", "2^400": "二的四百次方"},
        )
        self.assertEqual(_powers("negative one to the zeroth power"), {"(-1)^0": "负一的零次方"})
        self.assertEqual(_powers("Go to the second floor."), {})
        self.assertEqual(_numeral(111), "一百一十一")
        self.assertEqual(_numeral(30), "三十")
        self.assertEqual(_numeral(2004), "二千零四")
        self.assertEqual(_numeral(11), "十一")

    def test_reflow_preserves_complete_text(self):
        lines = [Cue(0, 3200, "First, wash the fruit."), Cue(3300, 6500, "Then slice it.")]
        anchors = ["首先把水果洗净，", "然后再把它切成片。"]
        whole = "首先把水果洗干净，然后再把它切成片。"
        parts = _reflow(lines, anchors, whole)
        self.assertEqual("".join(parts), whole)
        self.assertEqual(len(parts), 2)
        self.assertIsNone(_reflow(lines, anchors, "把水果洗干净。"))
        self.assertIsNone(_reflow(lines, anchors, "把汽车停好，然后去图书馆。"))

    def test_reflow_at_a_pause_preserves_the_actual_names_of_the_values(self):
        cues = [
            Cue(0, 5040, "It's a node following this distribution with three possible values--"),
            Cue(5040, 7980, "none for no rain, light for light rain, heavy for heavy rain."),
        ]
        anchors = [
            "它将成为一个节点，遵循这种分布，其中有三个可能取值——",
            "无雨为0，小雨为1，大雨为2。",
        ]
        labels = "无雨为 none，小雨为 light，大雨为 heavy。"
        for pause in ("——", "……", "..."):
            first = "这将是一个遵循这种分布的节点，其中有三个可能的值" + pause
            self.assertEqual(_reflow(cues, anchors, first + labels), [first, labels])
            model = MagicMock()
            model.generate.side_effect = [
                f"<s1>{anchors[0]}</s1><s2>{anchors[1]}</s2>",
                first + labels,
            ]
            self.assertEqual(_translate_group(model, cues, [{}, {}], [], 5.7), (first, labels))

    def test_reflow_uses_speech_time_without_moving_a_literal(self):
        cues = [
            Cue(0, 1200, "As we zoom in on the sketch,"),
            Cue(1250, 4200, "the lines are straight, so the fit is good."),
        ]
        parts = ["把图放大以后，", "可以看出线条是直的，", "所以拟合很好。"]
        anchors = [parts[0] + parts[1], parts[2]]
        whole = "".join(parts)
        self.assertEqual(_reflow(cues, anchors, whole), [parts[0], parts[1] + parts[2]])
        # More time cannot force a split that trips the existing length check.
        longer = [Cue(0, 3000, cues[0].text), Cue(3050, 4250, cues[1].text)]
        self.assertIn("可能过短", warnings(longer[1].text, parts[2]))
        self.assertEqual(_reflow(longer, anchors, whole), [parts[0], parts[1] + parts[2]])
        # With two eligible breaks, only the time budget changes the winner.
        for boundary, expected in [(1200, [parts[0], parts[1] + parts[2]]), (3000, anchors)]:
            timed = [
                Cue(0, boundary, cues[0].text),
                Cue(boundary + 50, 4250, "the lines are straight and fit well."),
            ]
            self.assertEqual(_reflow(timed, anchors, whole), expected)
        code = "\x60plot(x, y)\x60"
        self.assertIsNone(
            _reflow(
                [Cue(0, 1400, "Type the command"), Cue(1400, 3000, "with both arguments.")],
                ["输入函数 plot(x，", "y) 和参数。"],
                "输入函数 " + code + " 和参数。",
            )
        )

    def test_protect_terms_and_negation(self):
        lines = [
            Cue(0, 3600, "Do not delete input.csv."),
            Cue(3700, 6500, "Select the 30 best results."),
        ]
        anchors = ["不要删除 input.csv，", "选择最好的 30 项结果。"]
        for text in [
            "不要删除文件，选择最好的 30 项结果。",
            "删除 input.csv，选择最好的 30 项结果。",
            "不要删除 input.csv，选择最好的结果。",
        ]:
            self.assertIsNone(_reflow(lines, anchors, text))
        self.assertEqual(_reflow(lines, anchors, "".join(anchors)), anchors)

    def test_file_extension_and_spoken_relations(self):
        self.assertIn("文件名需核对", warnings("It ends in .py.", "文件扩展名为 py。"))
        self.assertNotIn("文件名需核对", warnings("It ends in.py.", "文件扩展名为 .py。"))
        self.assertIn("文件名需核对", warnings("Edit main.cpp.", "修改 main.c。"))
        self.assertIn("比较符号需核对", warnings("x is less than or equal to 3.", "x 小于 3。"))
        self.assertNotIn("比较符号需核对", warnings("x is greater than or equal to 1.", "x ≥ 1。"))
        self.assertEqual(_source_text("Transform 0s and 1s."), "Transform 0 and 1.")
        self.assertIn("10s", _source_text("The delay is 10s."))

    def test_technical_terms_follow_context_and_respect_literal_overrides(self):
        cues = [
            Cue(0, 4000, "The Python function call returns none."),
            Cue(4000, 8000, "The formal parameter is in local scope."),
        ]
        terms = suggest_terms(cues)
        self.assertEqual(terms["actual argument"], "实参")
        self.assertEqual(terms["formal parameter"], "形参")
        self.assertEqual(terms["global scope"], "全局作用域")
        self.assertEqual(terms_for("It returns none.", terms)["None"], "None")
        self.assertNotIn("None", terms_for("None of them.", terms))
        self.assertEqual(terms_for("None of them.", terms | {"None": "无"})["None"], "无")
        self.assertNotIn(
            "None", suggest_terms([cues[1], Cue(8000, 9500, "Return none of them in Python.")])
        )
        math = suggest_terms(
            [Cue(0, 5000, "Find the coefficient matrix for these linear equations.")]
        )
        self.assertEqual(math["coefficient matrix"], "系数矩阵")
        self.assertEqual(math["right-hand side"], "右端")

    def test_generation_benchmark_does_not_pass_neighbour_or_reference_text(self):
        from scripts.verify_translation import generate

        model = MagicMock(calls=0, scored=0)
        model.generate.side_effect = ["缓存已经清空。", "保持原来的顺序。"]
        report = generate(model, ["The cache was cleared.", "Keep the original order."])
        self.assertEqual(
            [r["translation"] for r in report["outputs"]], ["缓存已经清空。", "保持原来的顺序。"]
        )
        second = model.generate.call_args_list[1].args[0]
        self.assertIn("Keep the original order.", second)
        self.assertNotIn("cache", second)
        self.assertNotIn("缓存", second)
        model.source_loss.assert_not_called()

    def test_glossary_scope(self):
        regular = suggest_terms([Cue(0, 2000, "The function of a bicycle is transportation.")])
        self.assertNotIn("function", regular)
        statistics = suggest_terms(
            [Cue(0, 4200, "The variables and parameters of density functions.")]
        )
        self.assertNotIn("argument", statistics)
        self.assertNotIn("parameters", statistics)
        self.assertNotIn("scope", statistics)
        learning = suggest_terms(
            [
                Cue(
                    0,
                    5200,
                    "We use backpropagation to train the model parameters. Here is the source code.",
                )
            ]
        )
        self.assertNotIn("parameters", learning)
        self.assertEqual(learning["loss function"], "损失函数")
        self.assertEqual(learning["backpropagation"], "反向传播")
        technical = suggest_terms([Cue(0, 3500, "Use a text editor to write code in Python.")])
        self.assertEqual(technical["functions"], "函数")
        self.assertEqual(technical["argument"], "参数")
        self.assertEqual(_source_text("Run node of app.js."), "Run “node app.js”.")
        words = "Sum, open parenthesis, quote, sample, close quote, close parenthesis."
        self.assertEqual(
            _dictation(words, terms_for(words, technical)),
            "Sum，左括号，引号，sample，右引号，右括号。",
        )
        self.assertIsNone(_dictation("We should close the book.", technical))
        self.assertEqual(_dictation("Print, open parenthesis,", technical), "print，左括号，")
        self.assertEqual(_dictation("quote, hello, world,", technical), "引号，hello，world，")
        self.assertIsNone(_dictation("Quote, please.", technical))

    def test_preserve_repeated_output_without_permitting_extra_copies(self):
        source = "The loop prints ping ping ping."
        text = "循环会打印 ping ping ping。"
        model = MagicMock()
        model.generate.return_value = text
        self.assertEqual(_infer(model, source, {}, None, 2.5).text, text)
        model.generate.assert_called_once()
        for wrong in (
            "循环会打印 ping ping ping ping。",
            "循环会打印 ping ping ping。然后再打印 ping ping ping。",
            "循环会打印 ping ping ping。继续执行继续执行继续执行。",
            "循环会打印 pong pong pong。",
        ):
            self.assertIn("重复或多余解释", warnings(source, wrong))
        model.generate.return_value = "循环会打印 pong pong pong。"
        with self.assertRaisesRegex(DubError, "重复.*未跳过"):
            _infer(model, source, {}, None, 2.5)

    def test_literal_lists_can_change_separators_but_must_not_grow(self):
        en = "We use if, elif, elif, elif, else."
        for sep in ("、", "，", ", "):
            zh = "我们用 " + sep.join(["if", "elif", "elif", "elif", "else"]) + "。"
            self.assertNotIn("重复或多余解释", warnings(en, zh))
            self.assertIn("重复或多余解释", warnings(en, zh + zh))
            wrong = "我们用 " + sep.join(["elif"] * 4) + "。"
            self.assertIn("重复或多余解释", warnings(en, wrong))

    def test_prompt_echo_is_rejected(self):
        for text in ["〖待翻译文本〗猜猜看", "【背景信息】不应出现", "<s2>错</s2>"]:
            self.assertIn("重复或多余解释", warnings("Guess.", text))
        model = MagicMock()
        model.generate.side_effect = ["〖待翻译文本〗多余说明", "可行。"]
        result = _infer(model, "It works.", {}, None, 3.0)
        self.assertEqual(result.text, "可行。")
        self.assertEqual(model.generate.call_count, 2)

    def test_commands_and_sentence_ends(self):
        self.assertNotIn("句末可能不完整", warnings("Its behavior.", "它的行为。"))
        self.assertIn("句末可能不完整", warnings("It becomes better.", "它会变得。"))
        self.assertIn("文件名需核对", warnings("Open main.js.", "打开文件。"))
        self.assertEqual(_source_text("I typed out node of app.js."), "I entered “node app.js”.")
        self.assertEqual(_source_text("I was typing in English."), "I was typing in English.")
        self.assertIn("点 P Y", spoken("文件以.py结尾。"))

    def test_lists_do_not_double_punctuate(self):
        self.assertEqual(spoken("先看这个菜单、"), "先看这个菜单。")
        self.assertEqual(spoken("输入 print、"), "输入 print。")

    def test_speech_normalization(self):
        self.assertEqual(spoken("运行demo.py。"), "运行 demo 点 P Y。")
        self.assertIn("百分之十二点五", spoken("增加12.5%。"))
        self.assertIn("V S Code", spoken("用VS Code写。"))
        self.assertIn("C S 六十", spoken("打开CS60。"))


class SemanticReuse(unittest.TestCase):
    """A warm run must make exactly the same translation requests as a cold one."""

    def setUp(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from unittest.mock import patch
        from lecturedub_zh.common import Job

        self.directory = self.enterContext(TemporaryDirectory())
        self.job = Job(
            dict(
                input="mock",
                output=self.directory,
                run=self.directory,
                media={"duration": 50000},
                glossary={},
            )
        )
        self.folder = Path(self.directory) / ".cache/translations"
        self.engine = self.enterContext(
            patch("lecturedub_zh.translate.Translator", return_value=MagicMock(calls=0, scored=0))
        )

        def grouped(engine, cues, terms, *, context=()):
            prompt = "|".join(x.text for x in [*context, *cues]) + "".join(terms.values())
            return [f"组合{prompt}第{i + 1}条" for i in range(len(cues))]

        def single(model, text, terms, group, seconds, *, pace, context):
            result = (group or text + "译文") + f"时长{seconds}秒。"
            return _Line(result, [], (0, 0, 0), seconds, seconds)

        # The fake translator prefers the paragraph it generated. Exercise
        # the full request identity, including any cross-clause terminology.
        self.engine.return_value.source_loss.side_effect = (
            lambda en, zh: 0.2 if "组合" in zh else 1.2
        )
        self.group = self.enterContext(
            patch("lecturedub_zh.translate._group_candidate", side_effect=grouped)
        )
        self.enterContext(
            patch(
                "lecturedub_zh.translate._fluent_group",
                side_effect=lambda m, c, t, a, rate, *, context, optional: a,
            )
        )
        self.single = self.enterContext(patch("lecturedub_zh.translate._infer", side_effect=single))

    def run_track(self, cues):
        from lecturedub_zh.subtitles import srt, read_srt
        from lecturedub_zh.translate import translate

        self.job.en.write_text(srt(cues))
        result = translate(self.job)
        return result["generated"], read_srt(self.job.zh, self.job.duration)

    def test_numbered_turns_keep_the_dialogue_as_context_without_speaking_the_label(self):
        from lecturedub_zh.subtitles import srt
        from lecturedub_zh.translate import translation_notes

        cues = [
            Cue(0, 2150, "SPEAKER 1: And the result"),
            Cue(2150, 5100, "SPEAKER 2: We get 8."),
        ]
        self.assertEqual(self.run_track(cues)[0], 2)
        self.assertEqual(
            [c.args[1] for c in self.single.call_args_list], ["And the result", "We get 8."]
        )
        self.assertEqual(
            [q.text for q in self.single.call_args.kwargs["context"]], ["And the result"]
        )
        self.assertEqual(self.job.en.read_text(), srt(cues))
        self.assertEqual(self.run_track(cues)[0], 0)
        for text in ("得到八。", "得到九。"):
            self.assertEqual(
                translation_notes(cues[1].text, text, {}),
                translation_notes("We get 8.", text, {}),
            )
        self.assertTrue(translation_notes(cues[1].text, "得到九。", {})[0])

    def test_spoken_literal_is_only_restored_in_the_automatic_translation_request(self):
        from lecturedub_zh.subtitles import srt

        text = "In local scope this Python function call returns none."
        cues = [Cue(0, 4500, text)]
        self.assertEqual(self.run_track(cues)[0], 1)
        self.assertEqual(self.single.call_args.args[1], text.replace("none", "None"))
        self.assertEqual(self.job.en.read_text(), srt(cues))
        self.assertEqual(self.run_track(cues)[0], 0)
        self.job.cfg["glossary"] = {"none": "空值"}
        self.assertEqual(self.run_track(cues)[0], 1)
        self.assertEqual(self.single.call_args.args[1], text)
        self.assertEqual(self.single.call_args.args[2]["none"], "空值")
        self.assertEqual(self.run_track(cues)[0], 0)

    def test_adopting_an_automatic_hint_protects_it_on_repair(self):
        cues = [
            Cue(0, 2600, "Consider the operating system,"),
            Cue(2600, 5900, "which never writes to disk."),
            Cue(10000, 12000, "The task is complete."),
        ]
        self.assertEqual(self.run_track(cues)[0], 3)
        self.assertEqual(self.run_track(cues)[0], 0)
        # The hint is unchanged, but it is now required on every attempt.
        self.job.cfg["glossary"] = {"operating system": "操作系统"}
        self.assertEqual(self.run_track(cues)[0], 2)
        self.assertEqual(self.run_track(cues)[0], 0)

    def test_model_evidence_follows_the_exact_bilingual_pair_across_reuse_and_edits(self):
        from lecturedub_zh.common import DubError, read, write
        from lecturedub_zh.review import _draft
        from lecturedub_zh.subtitles import srt
        from lecturedub_zh.translate import translate

        source = Cue(0, 3500, "The drum holds 8 liters and the jar holds 3 liters.")
        swapped = "桶装 3 升，罐装 8 升。"
        self.job.en.write_text(srt([source]), encoding="utf8")
        self.single.side_effect = lambda *a, **kw: _Line(swapped, [], (0, 0, 0), 3, 3.5)
        loss = self.engine.return_value.source_loss
        loss.side_effect = [3, 1, 2, 1] * 4

        def check(count):
            result = translate(self.job)
            self.assertEqual(result["generated"], count)
            cues = [e for flag in result["flags"] for e in flag["evidence"] if e["code"] == "roles"]
            self.assertEqual(len(cues), 1)
            self.assertEqual(cues[0]["level"], "review")
            self.assertIn(cues[0], _draft(self.job)["lines"][0]["translation_checks"])

        check(1)
        check(0)
        self.job.zh.unlink()
        check(0)
        self.assertEqual(loss.call_count, 8)
        (entry,) = self.folder.glob("*.json")
        write(entry, {**read(entry), "role": None})
        self.job.zh.unlink()
        check(1)
        self.assertEqual(loss.call_count, 16)
        edited = srt([Cue(0, 3500, "罐装 3 升，桶装 8 升。")])
        self.job.zh.write_text(edited, encoding="utf8")
        self.assertFalse(
            any(
                e["code"] == "roles"
                for flag in translate(self.job)["flags"]
                for e in flag["evidence"]
            )
        )
        self.assertFalse(
            any(e["code"] == "roles" for e in _draft(self.job)["lines"][0]["translation_checks"])
        )
        origin = read(self.job.translation)
        write(self.job.translation, {**origin, "checks": {}})
        with self.assertRaises(DubError):
            translate(self.job)
        self.assertEqual(self.job.zh.read_text(encoding="utf8"), edited)
        self.assertEqual(loss.call_count, 16)

    def test_manual_caption_never_loads_translator_for_role_checks(self):
        from lecturedub_zh.review import _draft

        source = Cue(0, 3500, "If a function is differentiable, then it is continuous.")
        supplied = Cue(0, 3500, "函数可导，就一定连续。")
        self.job.cfg["chinese"] = [supplied.json()]
        self.assertEqual(self.run_track([source]), (0, [supplied]))
        self.job.cfg.pop("chinese")
        self.assertEqual(self.run_track([source]), (0, [supplied]))
        self.assertFalse(_draft(self.job)["lines"][0]["translation_checks"])
        self.engine.assert_not_called()

    def test_incomplete_utterance_carries_the_preceding_fragment_into_the_next_group(self):
        def sample(subject):
            return [
                Cue(i * 1350, (i + 1) * 1350, v)
                for i, v in enumerate(
                    [
                        "Look at",
                        "this plot",
                        "showing",
                        "the shape of",
                        subject,
                        "and observe",
                        "its spread.",
                        "A new complete",
                        "sentence.",
                    ]
                )
            ]

        def short_group(engine, cues, terms, *, context=()):
            topic = context[-1].text if context else ""
            answer = "观测正态分布。" if "Gaussian" in topic else "观测分布。"
            return [answer] * len(cues)

        self.group.side_effect = short_group
        first = sample("a Gaussian,")
        count, rows = self.run_track(first)
        self.assertEqual(count, len(first))
        self.assertEqual(self.group.call_args_list[1].kwargs["context"], first[3:5])
        self.assertEqual(self.group.call_args_list[2].kwargs["context"], [])
        self.assertEqual(rows[5].text, "观测正态分布。")
        self.assertEqual(rows[7].text, "观测分布。")
        count, changed = self.run_track(sample("a uniform distribution,"))
        self.assertEqual(count, 7)
        self.assertEqual(self.group.call_args.kwargs["context"][-1].text, "a uniform distribution,")
        self.assertEqual(changed[6].text, "观测分布。")
        self.assertEqual(changed[7:], rows[7:])
        self.assertEqual(self.run_track(first)[0], 0)

    def test_context_exact_duration_and_moving_the_whole_group(self):
        a, b = Cue(0, 1500, "Tools."), Cue(1500, 3500, "They work.")
        outside = Cue(6000, 8000, "A new topic.")
        self.assertEqual(self.run_track([a, b, outside])[0], 3)
        val = self.run_track([Cue(0, 1500, "Brains."), b, outside])
        self.assertEqual(val[0], 2)
        self.assertIn("Brains.", val[1][1].text)
        changed = [Cue(0, 1500, "Brains."), Cue(1500, 3510, b.text), outside]
        count, new = self.run_track(changed)
        self.assertEqual(count, 1)
        self.assertIn("2.01", new[1].text)
        moved = [Cue(c.start + 75, c.end + 75, c.text) for c in changed]
        count, shifted = self.run_track(moved)
        self.assertEqual(count, 0)
        self.assertEqual([c.text for c in new], [c.text for c in shifted])
        self.assertEqual(shifted[-1].end, 8075)
        # A gap long enough to sever the pronoun dependency invalidates the referent.
        count, alone = self.run_track([a, Cue(3500, 5510, b.text), outside])
        # The shift also moves the last cue within the second cue's context.
        self.assertEqual(count, 2)
        self.assertNotIn("组合", alone[1].text)
        self.assertIn(b.text, alone[2].text)
        self.assertEqual(self.run_track([a, b, outside])[0], 0)

    def test_context_format_is_a_real_dependency_only_for_conditioned_groups(self):
        from unittest.mock import patch
        from lecturedub_zh import translate
        from lecturedub_zh.subtitles import srt

        cues = [
            Cue(0, 1700, "A condition."),
            Cue(1900, 3500, "It holds."),
            Cue(7000, 9200, "Next topic."),
        ]
        count, initial = self.run_track(cues)
        self.assertEqual(count, 3)
        self.job.zh.write_text(srt([initial[0], Cue(1900, 3500, "已人工核对。"), initial[2]]))
        with patch.object(translate, "CONTEXT_PROMPT", "A different request. {history} {source}"):
            count, updated = self.run_track(cues)
            self.assertEqual(count, 1)
            self.assertEqual(updated[1].text, "已人工核对。")
            self.assertEqual(self.run_track(cues)[0], 0)
        self.assertEqual(self.run_track(cues)[1][1].text, "已人工核对。")

    def test_non_pronominal_word_senses_depend_on_a_nearby_example(self):
        first = Cue(0, 1900, "Here is the spreadsheet.")
        second = Cue(1900, 3900, "The cell is selected.")
        third = Cue(6100, 7700, "Next.")
        _, original = self.run_track([first, second, third])
        count, changed = self.run_track([Cue(0, 1900, "Here is a leaf."), second, third])
        self.assertEqual(count, 2)
        self.assertNotEqual(original[1].text, changed[1].text)
        self.assertEqual(original[2], changed[2])

    def test_terms_duration_and_corruption_regenerate_a_complete_group(self):
        from lecturedub_zh.common import read, write

        a, b = Cue(0, 1500, "A graph"), Cue(1500, 3800, "has vertices.")
        _, first = self.run_track([a, b])
        self.job.cfg["glossary"] = {"graph": "图"}
        count, terms = self.run_track([a, b])
        self.assertEqual(count, 2)
        self.assertNotEqual(terms[1].text, first[1].text)
        self.assertIn("图", terms[1].text)
        # Different duration budgets can legitimately give identical words.
        # Damage the actual cache entry committed by the new request.
        prior = set(self.folder.glob("*.json"))
        b = Cue(1500, 3810, b.text)
        count, expected = self.run_track([a, b])
        self.assertEqual(count, 2)
        (tag,) = set(self.folder.glob("*.json")) - prior
        self.assertEqual(read(tag)["texts"], [c.text for c in expected])
        for broken in ([], {"texts": ["失去一行"]}, {**read(tag), "texts": ["伪", "造"]}):
            with self.subTest(broken=broken):
                write(tag, broken)
                self.job.zh.unlink()
                self.group.reset_mock()
                count, recovered = self.run_track([a, b])
                self.assertEqual(count, 2)
                self.assertEqual(recovered, expected)
                self.group.assert_called_once()
                self.assertEqual(self.group.call_args.args[1], [a, b])

    def test_interrupted_group_is_not_committed_as_independent_fragments(self):
        cues = [Cue(0, 1800, "A graph"), Cue(1800, 4500, "has edges.")]
        infer = self.single.side_effect
        grouped = self.group.side_effect
        self.group.side_effect = [None]  # Incomplete tagged translation.
        self.single.side_effect = [_Line("半句", [], (0, 0, 0), 1, 2), RuntimeError("interrupted")]
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.run_track(cues)
        self.assertFalse(list(self.folder.glob("*.json")))
        self.assertFalse(self.job.zh.exists())
        self.single.side_effect = infer
        self.group.side_effect = grouped
        count, rows = self.run_track(cues)
        self.assertEqual(self.group.call_count, 2)
        self.assertEqual(count, 2)
        self.assertTrue(all("组合" in c.text for c in rows))

    def test_preserve_edit_across_insertion_and_reordering(self):
        from lecturedub_zh.subtitles import srt
        from lecturedub_zh.common import DubError

        a, b = Cue(0, 1000, "Open."), Cue(1000, 2500, "Run.")
        _, rows = self.run_track([a, b])
        self.job.zh.write_text(srt([Cue(0, 1000, "手改。"), rows[1]]))
        new = [Cue(0, 1000, "Run."), Cue(1000, 2000, "Open."), Cue(2000, 3000, "Close.")]
        _, out = self.run_track(new)
        self.assertEqual(out[1], Cue(1000, 2000, "手改。"))
        self.assertIn("Run.", out[0].text)
        keep = self.job.zh.read_bytes()
        with self.assertRaisesRegex(DubError, "手改"):
            self.run_track([new[0], new[2]])
        self.assertEqual(self.job.zh.read_bytes(), keep)

    def test_concurrent_edit_and_broken_snapshot_do_not_overwrite_user_text(self):
        from lecturedub_zh.common import DubError, read, write
        from lecturedub_zh.subtitles import srt

        a = [Cue(0, 1800, "Hello.")]
        self.run_track(a)
        manual = srt([Cue(0, 1800, "人工修订。")])

        def conflict(*args, **kwargs):
            self.job.zh.write_text(manual)
            return _Line("模型结果。", [], (0, 0, 0), 1, 2)

        self.single.side_effect = conflict
        with self.assertRaisesRegex(DubError, "期间"):
            self.run_track([Cue(0, 2000, "Changed.")])
        self.assertEqual(self.job.zh.read_text(), manual)
        tag = self.job.cache / "translation.json"
        info = read(tag)
        info["auto"][0]["text"] = "被损坏的内容"
        write(tag, info)
        with self.assertRaisesRegex(DubError, "损坏"):
            self.run_track(a)
        self.assertEqual(self.job.zh.read_text(), manual)


class SourceScoring(unittest.TestCase):
    def test_timing_does_not_reward_lost_meaning(self):
        from lecturedub_zh.translate import _choose

        scores = MagicMock()
        long = "曲线下的面积表示一个概率。"
        short = "曲线很高。"
        source = "The area represents a probability."

        def line(text, duration):
            return (_Line(text, [], (0, 0, 0), duration, 1.1),)

        a, b = line(long, 3.5), line(short, 1.1)
        scores.source_loss.side_effect = [0.4, 1.5]
        self.assertEqual(_choose(scores, source, [a, b]), a)
        # When information is equally well supported, the speaker's window matters.
        brief = line("曲线下面积代表概率。", 1.1)
        scores.source_loss.side_effect = [0.4, 0.4]
        self.assertEqual(_choose(scores, source, [a, brief]), brief)

    def test_time_pressure_is_relative_even_when_neither_candidate_fits(self):
        from lecturedub_zh.translate import _choose

        src = "Review the whole computation."
        long = (_Line("请你把整个计算过程好好地检查一遍。", [], (0, 0, 0), 3.6, 1.5),)
        shorter = (_Line("请检查整个计算过程。", [], (0, 0, 0), 2.25, 1.5),)
        model = MagicMock()
        model.source_loss.side_effect = [0.51, 0.54]
        self.assertEqual(_choose(model, src, [long, shorter]), shorter)
        model.source_loss.side_effect = [0.54, 0.51]
        self.assertEqual(_choose(model, src, [shorter, long]), shorter)

    def test_time_credit_does_not_pay_for_dropping_a_symbol_across_clauses(self):
        from lecturedub_zh.translate import _choose

        def line(text, duration):
            return _Line(text, [], (0, 0, 0), duration, 2.0)

        source = "We have n equations and n unknowns."
        full = (line("共有 n 个方程，", 2.4), line("以及 n 个未知数。", 2.3))
        short = (line("n 个方程，", 1.9), line("以及未知数。", 1.6))
        model = MagicMock()
        for candidates in ([full, short], [short, full]):
            model.source_loss.side_effect = [0.6 if p == full else 0.63 for p in candidates]
            self.assertEqual(_choose(model, source, candidates), full)
        # Anaphora can be faithful. A symbol count alone is not a veto.
        source = "Declare x, and set x to 2."
        verbose = (line("先声明变量 x，", 2.4), line("再将 x 设为 2。", 2.3))
        concise = (line("声明 x，", 1.4), line("令其为 2。", 1.5))
        model.source_loss.side_effect = [0.6, 0.58]
        self.assertEqual(_choose(model, source, [verbose, concise]), concise)

    def test_only_total_speech_pressure_requests_concision(self):
        from lecturedub_zh.translate import _fluent_group

        cues = [Cue(0, 1300, "Consider a box,"), Cue(1300, 5000, "sitting on the table.")]
        hints = ["我们考虑一个盒子，", "放在桌上。"]
        model = MagicMock()
        model.generate.return_value = "我们考虑一个盒子，放在桌上。"
        _fluent_group(model, cues, {}, hints, 5)
        self.assertNotIn("字以内", model.generate.call_args.args[0])
        _fluent_group(
            model,
            cues,
            {},
            ["这里我们来考虑这样一个特别精美的盒子，", "这个盒子是放在一张桌子上面的。"],
            5,
        )
        self.assertIn("25字以内", model.generate.call_args.args[0])

    def test_unsupported_operation_retries_the_group_with_all_required_terms(self):
        from lecturedub_zh.translate import _fluent_group

        cues = [
            Cue(0, 2800, "In data.py, read the sample,"),
            Cue(2800, 5900, "the vector with components 7 and 3."),
        ]
        hints = {"data.py": "data.py", "sample": "样本", "vector": "向量"}
        anchors = ["在 data.py 中读取样本，", "向量的分量是 7 和 3。"]
        model = MagicMock()
        model.generate.side_effect = [
            "在 data.py 中读取样本，把 7 和 3 加到向量上。",
            "".join(anchors),
        ]
        parts = _fluent_group(model, cues, hints, anchors, 5.6, optional={"vector"})
        self.assertEqual(parts, anchors)
        original, retry = (c.args[0] for c in model.generate.call_args_list)
        self.assertEqual(original.replace("vector 翻译成 向量\n", ""), retry)
        self.assertIn("sample 翻译成 样本", retry)
        self.assertIn("data.py 翻译成 data.py", retry)
        # No punctuation to split on, no evidence of an altered fact.
        model.generate.side_effect = ["在 data.py 中读取样本向量的分量 7 和 3。"]
        self.assertIsNone(_fluent_group(model, cues, hints, anchors, 5.6, optional={"vector"}))

    def test_source_loss_cannot_override_a_structural_conflict(self):
        from lecturedub_zh.translate import _infer

        model = MagicMock()
        model.generate.return_value = "x 大于 3。"
        model.source_loss.side_effect = AssertionError
        out = _infer(model, "x is greater than 3.", {}, "x 小于 3。", 3)
        self.assertEqual(out.text, "x 大于 3。")
        model.source_loss.assert_not_called()

    def test_bounded_context_never_becomes_a_tagged_target_or_a_repeated_literal(self):
        from lecturedub_zh.translate import _translate_group

        model = MagicMock()
        previous = [Cue(0, 3000, "We have a probability density,")]
        cues = [
            Cue(3000, 5400, "and a constant in front,"),
            Cue(5400, 7900, "so it integrates to one."),
        ]
        model.generate.side_effect = [
            "<s1>前面有个常数，</s1><s2>这样积分为一。</s2>",
            "前面有个常数，这样积分为一。",
        ]
        self.assertEqual(
            _translate_group(model, cues, [{}, {}], previous, 5.7),
            ("前面有个常数，", "这样积分为一。"),
        )
        self.assertEqual(model.generate.call_count, 2)
        for call in model.generate.call_args_list:
            history, target = call.args[0].split("【待翻译文本】", 1)
            self.assertIn(previous[0].text, history)
            self.assertNotIn(previous[0].text, target)
            for c in cues:
                self.assertEqual(target.count(c.text), 1)
        model.reset_mock()
        model.generate.side_effect = ["所以计算一下。"]
        mixed = [Cue(3000, 5000, "2 + 2"), Cue(5000, 6650, "so calculate it.")]
        out = _translate_group(model, mixed, [{}, {}], previous, 5.7)
        self.assertIn("2", out[0])
        self.assertEqual(out[1], "所以计算一下。")
        self.assertEqual(model.generate.call_count, 1)

    def test_context_conditions_only_the_current_sentence(self):
        from lecturedub_zh.translate import _group_candidate

        model = MagicMock()
        model.generate.return_value = "它依然有效。"
        cues = [Cue(2000, 4000, "It still works.")]
        context = [Cue(0, 1800, "Run the algorithm.")]
        self.assertEqual(_group_candidate(model, cues, {}, context=context), ["它依然有效。"])
        body = model.generate.call_args.args[0]
        self.assertEqual(body.count("Run the algorithm."), 1)
        self.assertTrue(body.endswith("It still works."))
        self.assertTrue(body.startswith("【背景信息】\nRun the algorithm."))
        self.assertIn("【待翻译文本】\nIt still works.", body)
        self.assertNotIn("<s1>", body)

    def test_repair_never_rewrites_fraction_words_inside_code(self):
        model = MagicMock()
        src = "Print `half of x` next to 1/2."
        model.generate.side_effect = ["打印 `half of x`。", "在 1/2 旁边打印 `half of x`。"]
        _infer(model, src, {}, None, 3)
        self.assertNotIn("`1/2 of x`", model.generate.call_args.args[0])

    def test_quantity_repair_keeps_the_context_that_disambiguates_the_subject(self):
        from lecturedub_zh.translate import _translate_group

        model = MagicMock()
        model.generate.side_effect = ["下一位指示选区。", "下一比特指示区间的左半部分。"]
        previous = [Cue(0, 2100, "Each bit selects a smaller interval.")]
        pending = [Cue(2200, 4800, "The next bit selects the left half of the interval.")]
        result = _translate_group(model, pending, [{}], previous, 5.7)
        self.assertEqual(result, ("下一比特指示区间的左半部分。",))
        self.assertEqual(model.generate.call_count, 2)
        first, second = (call.args[0] for call in model.generate.call_args_list)
        self.assertIn("half of the interval", first)
        self.assertIn(previous[0].text, second)
        self.assertIn("1/2 of the interval", second)

    def test_lost_translation_tags_do_not_break_the_spoken_sentence(self):
        from lecturedub_zh.translate import _translate_group

        rows = [
            Cue(0, 3200, "The model increases the distance between"),
            Cue(3200, 7000, "unrelated images, while keeping matching images close together."),
        ]
        fluent = "模型增大无关图像间的距离，同时让相互匹配的图像保持接近。"
        parts = ["模型会增大两者之间的距离，", "无关的图像，同时让匹配的图像保持接近。"]
        for whole, expected in (
            (fluent, ("模型增大无关图像间的距离，", "同时让相互匹配的图像保持接近。")),
            ("只是一段无关的话。", tuple(parts)),
        ):
            with self.subTest(whole=whole):
                model = MagicMock()
                model.generate.side_effect = ["<s1>错误片段</s1><s2>", *parts, whole]
                result = _translate_group(model, rows, [{}, {}], [], 5.7)
                self.assertEqual(result, expected)
                self.assertEqual(model.generate.call_count, 4)
                request = model.generate.call_args.args[0]
                self.assertIn("between unrelated images", request)
                self.assertNotIn("错误片段", request)

    def test_matched_clause_breaks_do_not_request_an_extra_translation_after_bad_markup(self):
        from lecturedub_zh.translate import _translate_group

        model = MagicMock()
        model.generate.side_effect = [
            "<s1>不完整</s1>",
            "尽管列出了所有可能的答案，",
            "但几乎所有样本看起来都合理。",
            "虽然列出了所有可能的答案，但大多数样本看起来都合理。",
        ]
        cues = [
            Cue(0, 2550, "Although every possible answer is listed,"),
            Cue(2550, 5550, "almost all of the samples look plausible."),
        ]
        result = _translate_group(model, cues, [{}, {}], [], 5.7)
        self.assertEqual(model.generate.call_count, 3)
        self.assertEqual(result, ("尽管列出了所有可能的答案，", "但几乎所有样本看起来都合理。"))

    def test_repair_compares_complete_hypotheses_after_word_reordering(self):
        from unittest.mock import patch
        from lecturedub_zh.translate import _translate_group

        cues = [
            Cue(0, 1800, "Set the color of"),
            Cue(1800, 3650, "the first square in the grid to blue."),
        ]
        contextual = ["找到网格里的第一个正方形，", "把它涂成蓝色。"]
        independent = ["设置颜色，", "把网格里的第一个正方形涂成蓝色。"]
        model = MagicMock()
        for preferred, other in [(contextual, independent), (independent, contextual)]:
            with (
                patch("lecturedub_zh.translate._group_candidate", return_value=contextual),
                patch("lecturedub_zh.translate._fluent_group", return_value=independent),
                patch("lecturedub_zh.translate._infer", side_effect=AssertionError),
            ):
                losses = {"".join(preferred): 0.21, "".join(other): 1.7}
                model.source_loss.side_effect = lambda src, text: losses[text]
                out = _translate_group(model, cues, [{}, {}], [], 5.6)
                self.assertEqual(list(out), preferred)

    def test_fitting_context_is_authoritative_and_ambiguity_does_not_spawn_retries(self):
        model = MagicMock()
        model.generate.side_effect = AssertionError
        model.source_loss.side_effect = AssertionError
        result = _infer(model, "The cell is selected.", {}, "选中这个单元格。", 2.1)
        self.assertEqual(result.text, "选中这个单元格。")
        value = _infer(model, "Evaluate f of x squared.", {}, "计算 f 的 x 的平方。", 2.5)
        self.assertIn("口述公式的运算范围有歧义", value.notes)

    def test_speaker_timing_and_punctuation(self):
        from lecturedub_zh.translate import _reference_pace, estimate_seconds

        self.assertEqual(_reference_pace({}), _reference_pace(dict(external=True)))
        text = "First write a line of code, then check the result."
        slow = _reference_pace(dict(text=text, start=0, end=6000))
        fast = _reference_pace(dict(text=text, start=0, end=2000))
        self.assertLess(slow, fast)
        self.assertGreater(estimate_seconds("看这里。", slow), estimate_seconds("看这里。", fast))
        self.assertGreater(estimate_seconds("看，这里。", fast), estimate_seconds("看这里。", fast))
        self.assertGreater(estimate_seconds("x^(-y^2)", fast), estimate_seconds("x", fast))

    def test_teacher_forcing_shifts_tokens_and_discards_the_previous_target(self):
        from lecturedub_zh.mt_backend import Translator
        import numpy as np
        import ctypes

        engine = object.__new__(Translator)
        model = engine.model = MagicMock()
        engine._evaluated = []
        engine.scored = 0
        engine.before, engine.after = [1], [2]
        model.tokenize.side_effect = [[3, 4], [6, 7, 8]]
        model.n_ctx.return_value = 128
        model.n_batch = 2
        model.n_vocab.return_value = 10
        model.token_eos.return_value = 9
        outputs = []
        for ids in [[6, 7], [8, 9]]:
            table = np.zeros((2, 10), dtype="float32")
            table[np.arange(2), ids] = 15
            outputs.append(table)
        model._ctx.get_logits.side_effect = [
            a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)) for a in outputs
        ]
        self.assertLess(engine.source_loss("something", "某物"), 1e-4)
        model.eval.assert_called_once_with([1, 3, 4])
        chunks = model._batch.set_batch.call_args_list
        self.assertEqual([x.args for x in chunks], [([2, 6], 3), ([7, 8], 5)])
        self.assertTrue(all(x.kwargs["logits_all"] for x in chunks))
        self.assertEqual(model.reset.call_count, 1)
        self.assertEqual(engine.scored, 1)
        model.tokenize.side_effect = [[3, 4], [6, 7, 8]]
        model._ctx.get_logits.side_effect = [
            a.ctypes.data_as(ctypes.POINTER(ctypes.c_float)) for a in outputs
        ]
        score = engine.source_loss("something", "某物", predict_chinese=True)
        self.assertLess(score, 1e-4)
        prompt, target = [c.args[0].decode() for c in model.tokenize.call_args_list[-2:]]
        self.assertIn("翻译为简体中文", prompt)
        self.assertTrue(prompt.endswith("something"))
        self.assertEqual(target, "某物")
        model._ctx.kv_cache_seq_rm.assert_called_once_with(-1, 3, -1)
        self.assertEqual(model.eval.call_args.args[0], [])
        model.tokenize.side_effect = [[3, 5], [6, 7, 8]]
        model._ctx.get_logits.side_effect = RuntimeError("decode")
        with self.assertRaisesRegex(RuntimeError, "decode"):
            engine.source_loss("other", "某物")
        self.assertEqual(model._ctx.kv_cache_seq_rm.call_args.args, (-1, 2, -1))
        self.assertEqual(model.eval.call_args.args[0], [5])
        self.assertEqual(engine._evaluated, [])
        self.assertEqual(model.reset.call_count, 2)
