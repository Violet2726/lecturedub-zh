"""Coverage checks for group translation and preservation of technical speech."""

import unittest
from unittest.mock import MagicMock
from lecturedub_zh.translate import (
    _dictation,
    _numeral,
    _render_math,
    _powers,
    _infer,
    _reflow,
    _source_text,
    suggest_terms,
    terms_for,
    warnings,
)
from lecturedub_zh.subtitles import Cue
from lecturedub_zh.synthesize import spoken


class LocalTranslation(unittest.TestCase):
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

    def test_glossary_scope(self):
        regular = suggest_terms([Cue(0, 2000, "The function of a bicycle is transportation.")])
        self.assertNotIn("function", regular)
        technical = suggest_terms([Cue(0, 3500, "Use a text editor to write code in Python.")])
        self.assertEqual(technical["functions"], "函数")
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

    def test_prompt_echo_is_rejected(self):
        for text in ["〖待翻译文本〗猜猜看", "【背景信息】不应出现", "<s2>错</s2>"]:
            self.assertIn("重复或多余解释", warnings("Guess.", text))
        model = MagicMock()
        model.create_chat_completion.side_effect = [
            {"choices": [{"finish_reason": "stop", "message": {"content": x}}]}
            for x in ("〖待翻译文本〗多余说明", "可行。")
        ]
        result = _infer(model, "It works.", {}, None, 3.0)
        self.assertEqual(result["text"], "可行。")
        self.assertEqual(model.create_chat_completion.call_count, 2)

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
