"""Contrastive pairs: a one-token change can invalidate a lecture."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from lecturedub_zh.semantics import audit
from lecturedub_zh.translate import _infer, _source_text, _load, _masked, _restore, warnings
from lecturedub_zh.subtitles import Cue

PAIRS = [
    ("x is less than y.", "x 小于 y。", "y 小于 x。", "relation"),
    ("x is greater than 3.", "3 < x。", "3 > x。", "relation"),
    ("Keep x less than or equal to 2.", "保持 x ≤ 2。", "保持 x < 2。", "relation"),
    ("Sample at most five times.", "最多采样五次。", "至少采样五次。", "relation"),
    ("The threshold is at least 10.", "阈值至少为十。", "阈值至多为十。", "relation"),
    ("x is not greater than 5.", "x 不大于 5。", "x 不小于 5。", "relation"),
    ("x is not equal to 2.", "x ≠ 2。", "x 等于 2。", "relation"),
    ("Increase from 8 to 16.", "从八增至十六。", "从十六增至八。", "range"),
    ("Wait for 50 ms.", "等待五十毫秒。", "等待五十秒。", "unit"),
    ("The speed is 3 m/s.", "速度为每秒三米。", "速度为每秒三千米。", "unit"),
    ("Keep 0.25% of the data.", "保留百分之零点二五的数据。", "保留 0.25 的数据。", "unit"),
    ("Use 1e-4 as the threshold.", "用 1e-4 作阈值。", "用 1e4 作阈值。", "scientific"),
    ("The offset is -7.", "偏移量是负七。", "偏移量是七。", "sign"),
    ("Open /tmp/data.csv.", "打开 /tmp/data.csv。", "打开 /etc/data.csv。", "path"),
    ("Keep main.py unchanged.", "保持 main.py 不变。", "保持 main.js 不变。", "file"),
    ("Pass --seed 42.", "传入 --seed 42。", "传入 --size 42。", "option"),
    ("Print batch_size.", "输出 batch_size。", "输出 batch_count。", "identifier"),
    ("Do not delete the file.", "不要删除该文件。", "删除该文件。", "negation"),
    ("You don't have to close the window.", "你不必关闭窗口。", "你不能关闭窗口。", "modality"),
    (
        "This works only if the input is sorted.",
        "只有输入有序时才可行。",
        "输入有序就可行。",
        "only_if",
    ),
    (
        "It works if and only if both hold.",
        "当且仅当两者都成立时才可行。",
        "只要两者都成立就可行。",
        "iff",
    ),
    ("Compute P(A | B).", "计算 P(A|B)。", "计算 P(B|A)。", "conditional"),
    ("Use x_i + x_j.", "用 x_i + x_j。", "用 x_i + x_i。", "subscript"),
    ("Subtract x - y.", "计算 x - y。", "计算 y - x。", "expression"),
    (
        "Consider e to the negative x squared.",
        "考虑 e^(-x²)。",
        "考虑 e 乘以负 x 的平方。",
        "power",
    ),
    ("Use O(n log n).", "使用 O(n log n)。", "使用 O(n²)。", "complexity"),
    ("When n is zero.", "当 n 为零时。", "当 m 为零时。", "variable"),
]


class SemanticChecks(unittest.TestCase):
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
            patch("lecturedub_zh.translate._engine", side_effect=AssertionError),
        ):
            result, _ = _load(cues, {}, Path(tmp))
        self.assertEqual(result[0].text, "P(A|B) = P(A∩B)/P(B)。")

    def test_function_arguments_and_ambiguous_power_scope(self):
        source = _source_text("Consider f of x times g of y.")
        self.assertEqual(source, "Consider f(x) times g(y).")
        self.assertEqual(audit(source, "考虑 f(x) 乘以 g(y)。"), [])
        self.assertIn("函数与实参需核对", warnings(source, "考虑 f 乘以 x 再乘以 g 和 y。"))
        self.assertEqual(_source_text("The square of negative two."), "(-2)^2.")
        self.assertIn("口述幂次或负号范围有歧义", warnings("negative two squared", "负二的平方。"))
        self.assertIn(
            "口述幂次或负号范围有歧义",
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
        model.create_chat_completion.side_effect = [
            {"choices": [{"finish_reason": "stop", "message": {"content": x}}]}
            for x in ("运行 python3 train.py --size 42。", "运行 python3 <x0/> <x1/> 42。")
        ]
        repaired = _infer(model, source, {}, None, 7)
        self.assertEqual(repaired["text"], "运行 python3 train.py --seed 42。")
        self.assertFalse(repaired["notes"])
