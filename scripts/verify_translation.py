"""Offline contrast tests for the actual translator, separate from speech recognition."""

import argparse
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lecturedub_zh.common import ROOT, DubError
from lecturedub_zh.gpu import engine_device
from lecturedub_zh.mt_backend import CUDA_LIBS, Translator, present
from lecturedub_zh.offline import deny_ip, exclusive, local_environment
from lecturedub_zh.semantics import audit, role_check
from lecturedub_zh.subtitles import Cue
from lecturedub_zh.translate import (
    _literal,
    _source_text,
    _translate_group,
    suggest_terms,
    terms_for,
    warnings,
)
from lecturedub_zh.language import spoken

# English, faithful Chinese, deliberately altered Chinese, and the changed fact.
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


NATURAL = [
    (
        "The sample mean changes from run to run.",
        "每次运行时样本均值都会变化。",
        "每次运行时总体均值都会变化。",
        "subject",
    ),
    (
        "The distribution gets narrower as the sample size grows.",
        "样本量越大，分布就越窄。",
        "样本量越大，分布就越宽。",
        "direction",
    ),
    (
        "The input is an array and the output is a single value.",
        "输入是数组，输出是一个值。",
        "输入是一个值，输出是数组。",
        "roles",
    ),
    (
        "The program writes the result to disk.",
        "程序将结果写入磁盘。",
        "程序从磁盘读取结果。",
        "direction",
    ),
    (
        "Moving the cursor does not change the text.",
        "移动光标不会改变文字。",
        "移动光标会改变文字。",
        "negation",
    ),
    (
        "This could be an error in the compiler.",
        "这可能是编译器的错误。",
        "这一定是编译器的错误。",
        "modality",
    ),
    (
        "The function returns a value instead of printing it.",
        "函数返回一个值，并不打印它。",
        "函数打印一个值，并不返回它。",
        "roles",
    ),
    (
        "Independence is sufficient but not necessary.",
        "独立性是充分条件，但不是必要条件。",
        "独立性是必要条件，但不是充分条件。",
        "roles",
    ),
    (
        "Use the same random variable for both experiments.",
        "两次实验使用同一个随机变量。",
        "两次实验使用不同的随机变量。",
        "scope",
    ),
    (
        "Some of these functions are continuous.",
        "这些函数中有些是连续的。",
        "这些函数都是连续的。",
        "scope",
    ),
    ("We sample without replacement.", "我们进行不放回抽样。", "我们进行有放回抽样。", "negation"),
    (
        "A narrow peak can still have a large area.",
        "很窄的峰下面积仍然可能很大。",
        "很窄的峰下面积仍然可能很小。",
        "direction",
    ),
    (
        "The density depends on position, but the mass does not.",
        "密度随位置变化，但质量不变。",
        "质量随位置变化，但密度不变。",
        "roles",
    ),
    (
        "The model predicts the next token, not the entire sequence.",
        "模型预测下一个词元，而非整个序列。",
        "模型预测整个序列，而非下一个词元。",
        "roles",
    ),
    (
        "We normalize the weights before sampling.",
        "我们先归一化权重，再抽样。",
        "我们先抽样，再归一化权重。",
        "order",
    ),
    (
        "Open the file, make a copy, and close the original.",
        "打开文件，拷贝一份，再关闭原文件。",
        "打开文件，再关闭原文件。",
        "omission",
    ),
    (
        "First calculate the mean and the standard deviation.",
        "先计算均值和标准差。",
        "先计算均值。",
        "omission",
    ),
    (
        "The sum is Gaussian provided the two variables are independent.",
        "只要这两个变量相互独立，它们的和就服从高斯分布。",
        "这两个变量的和服从高斯分布。",
        "condition",
    ),
    (
        "The gradient points toward the steepest increase.",
        "梯度指向上升最快的方向。",
        "梯度指向下降最快的方向。",
        "direction",
    ),
    (
        "The function changes the list in place.",
        "这个函数直接修改原列表。",
        "这个函数创建一个新列表。",
        "meaning",
    ),
    ("Sample at most five times.", "最多采样五次。", "最多示范五次。", "sense"),
    (
        "The volume is conserved even though the shape changes.",
        "尽管形状改变了，体积仍保持不变。",
        "尽管形状改变了，面积仍保持不变。",
        "subject",
    ),
    (
        "The area under the curve represents a probability.",
        "曲线下的面积表示一个概率。",
        "曲线的高度表示一个概率。",
        "subject",
    ),
    (
        "Every pair has the same probability.",
        "每一对的概率都相同。",
        "每一对的概率都不同。",
        "scope",
    ),
    (
        "An empty string is a valid input.",
        "空字符串是有效输入。",
        "空字符串是无效输入。",
        "negation",
    ),
    ("The second number is the denominator.", "第二个数是分母。", "第二个数是分子。", "term"),
    (
        "The two events may occur together.",
        "这两个事件可能同时发生。",
        "这两个事件一定同时发生。",
        "modality",
    ),
    (
        "We divide the difference by the standard deviation.",
        "我们用差值除以标准差。",
        "我们用标准差除以差值。",
        "roles",
    ),
    (
        "The absolute value is unchanged by reflection.",
        "反射并不会改变绝对值。",
        "反射并不会改变符号。",
        "term",
    ),
    (
        "The display shows the error code and the filename.",
        "屏幕显示错误代码和文件名。",
        "屏幕显示错误代码，随后程序退出。",
        "addition",
    ),
    ("Make a copy of the array.", "复制一份数组。", "复制一份数组，再将原数组清空。", "addition"),
    ("The coefficient is a constant.", "这个系数是常数。", "这个系数是一个正整数。", "addition"),
]

# Different surface forms and plausible distractors, including fluent omissions.
PARAPHRASES = [
    (
        "A larger sample generally gives a tighter estimate.",
        "通常样本越多，估计就越精确。",
        "样本越多，估计一定越精确。",
        "modality",
    ),
    (
        "A failed assertion stops the loop.",
        "断言不成立时就跳出循环。",
        "断言成立时就跳出循环。",
        "condition",
    ),
    (
        "Each row is divided by its own sum.",
        "把每一行分别除以这一行的总和。",
        "把每一行分别除以这一列的总和。",
        "scope",
    ),
    (
        "No more than one of these cases can apply.",
        "这些情况至多有一种成立。",
        "这些情况中恰好有一种成立。",
        "quantifier",
    ),
    ("Ignore the sign for the moment.", "先不管正负号。", "始终忽略正负号。", "scope"),
    (
        "The acceleration vanishes while the velocity stays positive.",
        "加速度为零，速度仍为正。",
        "速度为零，加速度仍为正。",
        "roles",
    ),
    (
        "The order in which we add the values can affect rounding.",
        "求和次序可能改变舍入结果。",
        "求和次序对舍入没有影响。",
        "negation",
    ),
    (
        "Only the caller sees the returned string.",
        "返回的字符串只有调用方能看到。",
        "被调用的函数才能看到返回的字符串。",
        "roles",
    ),
    (
        "The function is continuous except at the origin.",
        "除了原点以外，这个函数处处连续。",
        "这个函数处处连续。",
        "omission",
    ),
    (
        "We keep the direction and change the magnitude.",
        "方向保持原样，只调整大小。",
        "大小保持原样，只调整方向。",
        "roles",
    ),
    (
        "A low error on the training set is no guarantee of generalization.",
        "训练误差小，未必能很好地泛化。",
        "只要训练误差小，泛化就好。",
        "implication",
    ),
    (
        "It can be a sound. Here we see text on screen.",
        "也可能是声音，这里看到的则是屏幕上的文字。",
        "声音就是屏幕上的文字。",
        "conflation",
    ),
    (
        "The ratio tends to zero, although the numerator grows.",
        "虽然分子在变大，比值却趋近于零。",
        "分子变大，所以比值也在变大。",
        "direction",
    ),
    (
        "The default is used only when the key is absent.",
        "只有找不到这个键时才用默认值。",
        "这个键的值为零时就用默认值。",
        "condition",
    ),
    ("A square matrix need not be invertible.", "方阵未必可逆。", "方阵不可逆。", "modality"),
    (
        "The heat flows from the hotter body to the cooler one.",
        "热量从高温物体传到低温物体。",
        "低温物体把热量传给高温物体。",
        "direction",
    ),
]


# These use the same quantities or words in different logical roles.
# Keep them separate from the original contrast sets and model ranking.
CLAIMS = [
    (
        "The first urn contains 4 red balls and 7 blue balls.",
        "第一个罐子里有 7 个蓝球和 4 个红球。",
        "第一个罐子里有 7 个红球和 4 个蓝球。",
        "role",
    ),
    (
        "Both tests pass, but only the second measurement is accurate.",
        "两项测试都过了，不过只有第二次测量是准确的。",
        "两次测量都很准，不过只有第二项测试通过。",
        "scope",
    ),
    (
        "A yellow light is sufficient to stop the machine.",
        "只要黄灯亮起，机器就会停下来。",
        "只有黄灯亮起，机器才会停下来。",
        "condition",
    ),
    (
        "The temperature rises while the pressure falls.",
        "压力下降的同时，温度上升。",
        "压力上升的同时，温度下降。",
        "direction",
    ),
    (
        "If a matrix is invertible, its determinant cannot be zero.",
        "只要矩阵可逆，它的行列式就不可能是零。",
        "只要矩阵可逆，它的行列式就不可能不是零。",
        "polarity",
    ),
    (
        "Convergence of the series implies that its terms tend to zero.",
        "级数收敛可以推出通项趋近于零。",
        "通项趋近于零就能推出级数收敛。",
        "implication",
    ),
    (
        "Allocate 32 MB to the reader and 8 MB to the writer.",
        "写入端分配 8 MB，读取端分配 32 MB。",
        "读取端分配 8 MB，写入端分配 32 MB。",
        "role",
    ),
    (
        "Use the cache only when the key matches.",
        "只有键匹配时才用缓存。",
        "只要键匹配就用缓存。",
        "condition",
    ),
    (
        "The absolute error drops as the frequency goes up.",
        "频率越高，绝对误差越小。",
        "频率越高，绝对误差越大。",
        "direction",
    ),
    (
        "A square is a rectangle, but a rectangle need not be a square.",
        "正方形都是长方形，长方形却未必是正方形。",
        "长方形都是正方形，正方形却未必是长方形。",
        "implication",
    ),
    (
        "At time t, x equals 14 and z equals 5.",
        "在 t 时刻，z 等于 5，x 等于 14。",
        "在 t 时刻，x 等于 5，z 等于 14。",
        "assignment",
    ),
    (
        "R has 2 rows and S has 9 rows.",
        "S 有 9 行，R 有 2 行。",
        "R 有 9 行，S 有 2 行。",
        "assignment",
    ),
    (
        "The function is strictly decreasing on this interval.",
        "函数在这个区间内严格递减。",
        "函数在这个区间内严格递增。",
        "direction",
    ),
    (
        "The speed is constant, but the direction is not.",
        "速率不变，方向却在变。",
        "方向不变，速率却在变。",
        "polarity",
    ),
    (
        "Failure to converge does not imply divergence to infinity.",
        "不收敛不能推出发散到无穷大。",
        "不收敛就会发散到无穷大。",
        "polarity",
    ),
    (
        "A negative charge moves opposite to the field.",
        "负电荷沿电场的反方向运动。",
        "负电荷沿电场的方向运动。",
        "direction",
    ),
    (
        "We draw three cards without replacing any of them.",
        "连续抽三张牌，每次都不放回。",
        "抽三张牌，每次都要放回。",
        "polarity",
    ),
    (
        "The mean is 3 and the variance is 11.",
        "方差为 11，平均值为 3。",
        "方差为 3，平均值为 11。",
        "role",
    ),
    (
        "Differentiability is sufficient but not necessary for continuity.",
        "可导是连续的充分条件，却不是必要条件。",
        "可导是连续的必要条件，却不是充分条件。",
        "condition",
    ),
    (
        "Falling prices do not guarantee higher demand.",
        "价格下降，需求未必增加。",
        "价格一下降，需求就一定增加。",
        "polarity",
    ),
    (
        "Increasing the number of bits cuts the error in half.",
        "位数增加，误差就会减半。",
        "位数增加，误差就会翻倍。",
        "direction",
    ),
    (
        "There is at least one element outside the set.",
        "集合外至少有一个元素。",
        "集合外至多有一个元素。",
        "bound",
    ),
    (
        "The filter rejects noise and keeps the signal.",
        "滤波器留下信号，滤掉噪声。",
        "滤波器留下噪声，滤掉信号。",
        "role",
    ),
    (
        "The event is rare, but it is not impossible.",
        "这种事很少见，但仍有可能。",
        "这种事不是少见，而是根本不可能。",
        "scope",
    ),
]


def measure(engine, rows):
    start = time.monotonic()
    misses = []
    structural = distinguished = false_alarms = missed = 0
    for source, good, bad, kind in rows:
        clean = _source_text(source)
        a = audit(clean, good)
        b = audit(clean, bad)
        first, second = engine.source_loss(source, good), engine.source_loss(source, bad)
        structural += bool(not a and b)

        def alerted(text, evidence):
            return bool(
                warnings(source, text, evidence=evidence) or role_check(engine, clean, text)
            )

        right, wrong = alerted(good, a), alerted(bad, b)
        distinguished += wrong and not right
        false_alarms += right
        missed += not wrong
        if second <= first:
            misses.append(dict(source=source, kind=kind, margin=round(second - first, 5)))
    return dict(
        pairs=len(rows),
        preferred_faithful=len(rows) - len(misses),
        ties_or_reversals=misses,
        structurally_distinguished=structural,
        only_altered_flagged=distinguished,
        faithful_flagged=false_alarms,
        altered_not_flagged=missed,
        seconds=round(time.monotonic() - start, 3),
    )


def generate(engine, sources):
    """Run individual utterances without target text, neighbours or a response cache."""
    start = time.monotonic()
    wpm, pace = 160, 5.7
    outputs = []
    for source in sources:
        duration = max(500, round(60000 * len(source.split()) / wpm))
        cue = Cue(0, duration, source)
        clean = _source_text(source)
        terms = terms_for(clean, suggest_terms([cue]))
        calls, scores = engine.calls, engine.scored
        model = None if _literal(source, terms) else engine
        (text,) = _translate_group(model, [cue], [terms], [], pace)
        role = role_check(engine, clean, text) if model else None
        outputs.append(
            dict(
                source=source,
                milliseconds=duration,
                translation=text,
                spoken=spoken(text),
                warnings=warnings(source, text),
                role=role,
                generation_calls=engine.calls - calls,
                evaluated_candidates=engine.scored - scores,
            )
        )
    return dict(
        words_per_minute=wpm,
        han_per_second=pace,
        seconds=round(time.monotonic() - start, 3),
        outputs=outputs,
    )


def main():
    parser = argparse.ArgumentParser(description="用同一离线模型对照忠实译文和有意改错的译文。")
    parser.add_argument(
        "--device", choices=("cpu", "cuda"), default=engine_device() if present() else "cpu"
    )
    parser.add_argument(
        "--generate", action="store_true", help="只按英文原句独立生成，输出真实译文和朗读稿供核对"
    )
    args = parser.parse_args()
    local_environment()
    # The dynamic loader reads LD_LIBRARY_PATH at process startup.
    if (
        os.name != "nt"
        and args.device == "cuda"
        and str(CUDA_LIBS) not in os.environ["LD_LIBRARY_PATH"].split(":")
    ):
        os.environ["LD_LIBRARY_PATH"] = str(CUDA_LIBS) + ":" + os.environ["LD_LIBRARY_PATH"]
        os.execv(sys.executable, [sys.executable, *sys.argv])
    deny_ip()
    os.environ["LECTUREDUB_ZH_MT_DEVICE"] = args.device
    with exclusive(ROOT / "work/dub.lock"):
        start = time.monotonic()
        model = Translator()
        result = dict(
            device=args.device,
            load_seconds=round(time.monotonic() - start, 3),
        )
        groups = dict(structure=PAIRS, meaning=NATURAL, paraphrase=PARAPHRASES, claims=CLAIMS)
        for name, rows in groups.items():
            if args.generate:
                result[name] = generate(model, [source for source, _, _, _ in rows])
            else:
                result[name] = measure(model, rows)
            print(f"{name} {len(rows)}", file=sys.stderr, flush=True)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except DubError as exc:
        sys.exit(str(exc))
