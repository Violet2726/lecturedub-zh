# 样例来源与许可

## Harvard CS50P

以下三种裁片来自 Harvard University 的 [CS50’s Introduction to Programming with Python，Lecture 0](https://cs50.harvard.edu/python/weeks/0/)，讲者 David J. Malan。使用课程提供的 [720p MP4 下载](https://cdn.cs50.net/python/2022/x/lectures/0/lecture0-720p.mp4)。[课程许可说明](https://cs50.harvard.edu/python/license/) 允许非商业改编，原片和本次剪辑、中文字幕及配音成片均按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 使用。

| 输入 | 原片区间 | 内容 |
| --- | --- | --- |
| `one-minute.mp4` | 609.500 至 669.500 秒 | 无观众发言的连续讲授。内容是编程用的文本编辑器。 |
| `ten-minutes.mp4` | 2.250 至 602.250 秒 | 保留约 22 秒片头音乐，其后连续讲授，到首次观众提问前截止。 |
| `course-600.mp4` | 32.009 至 632.009 秒 | 从讲授开始后截取的十分钟，末段有一次观众发言。与一分钟样本重叠 22.509 秒。 |

所做改动包括裁切、重编码为 1280×720、24 fps、分离背景、自动识别英文、机器翻译、用原片声音作参考合成普通话、更换声音、在底部加入中文和英文字幕。中文声音由 AI 生成，讲者没有录制这些中文台词。本地非商业实验，无官方背书。请勿将样例用于商业、代言或冒充。若需公开发布含合成音色的视频，还应另行确认适用的声音、肖像等权利。

[官方英文字幕](https://cdn.cs50.net/python/2022/x/lectures/0/lang/en/lecture0.srt) 仅用于选段、比对和评估。推理时的英文来自视频音轨。`one-minute` 和 `ten-minutes` 互不重叠。各片段均未拼接或循环。

## 使用

已有两个 MP4 时，直接从项目根目录运行以下命令。只需保留输入素材和当前版本的任务目录。

```bash
./dub examples/one-minute.mp4 -o jobs/test-60
./dub examples/ten-minutes.mp4 -o jobs/test-600
```

各自的任务目录里包含 `dubbed.mp4`、`zh.srt`、`en.srt` 和 `review.html`。详细用法与独立验收步骤见 [项目说明](../README.md) 和 [实测记录](../BENCHMARKS.md)。

## 重新准备素材

已有 `examples/*.mp4` 时无需执行。以下辅助命令会联网，按字节区间获取原片中所需的部分，再用本地 FFmpeg 裁切。

```bash
.venv/bin/python scripts/sample.py --download
```

也可以只准备指定的口述样本。下列命令只读取相应区间和 MP4 索引，分别校验媒体字节。默认裁片集合仍为最初的两个样本。`course-600` 和 `ten-minutes` 的内容、校对时间基准和背景评估不同。两者的成绩请分开报告。

```bash
.venv/bin/python scripts/sample.py --download --only one-minute --encoder cpu
.venv/bin/python scripts/sample.py --download --only course-600 --encoder cpu
./dub examples/course-600.mp4 -o jobs/course --keep-original
.venv/bin/python scripts/verify.py jobs/course --example course-600
.venv/bin/python scripts/verify_mix.py jobs/course
```

如原站版本或时间轴发生变化，脚本将因校验不一致而停止。`work/downloads/cs50-raw.mp4` 是只填充了部分字节区间的临时稀疏文件，不能当整部原片播放。

正式输入最初用 libx264 裁切，改进后的准备脚本默认优先使用 NVDEC 和 NVENC，兼容性不足时回到 libx264。要用相同的软件编码方式，传入 `--encoder cpu`。已有文件默认保留，可用 `--output work/alternate-inputs` 指定新目录。不同编码器产生的文件哈希会不同，重试配音时不要混用已有任务目录。

## MIT OpenCourseWare

三个可选样本均保留讲授原声，以软件编码保留 480×360 存储尺寸和原片约 29.97 fps 的帧率。运行下列命令只获取相应讲座的 MP4 索引、关键帧及所需的媒体区间和官方英文 VTT。按 SHA-256 验证后在本地解封装、裁切。VTT 只供验收，按字幕中点是否在选段内取样。原始词错率仍会计入公式书写、讲稿润色和边界差异，应结合试听与画面核对。

```bash
for name in linear scope bayes; do
  .venv/bin/python scripts/sample.py --download --only "$name" --encoder cpu
  ./dub "examples/$name.mp4" -o "jobs/$name" --keep-original
  .venv/bin/python scripts/verify.py "jobs/$name" --example "$name" --speaker
  .venv/bin/python scripts/verify_mix.py "jobs/$name" --device cpu
done
```

### 数学板书

取自 Gilbert Strang 的 [MIT OpenCourseWare 18.06 第一讲](https://ocw.mit.edu/courses/18-06-linear-algebra-spring-2010/resources/lecture-1-the-geometry-of-linear-equations/)。原始 MP4 标注 [CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/)，课程页标注 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)。本实验为非商业裁片、转码和 AI 配音，按 4.0 同方式共享，无讲者或学校背书。素材与合成声音均不随代码发布。

`linear` 从课程页的 [01.mp4](https://archive.org/download/MIT18.06S05_MP4/01.mp4) 取 145.110 至 212.940 秒，2033 帧，显示比例 4:3。实验输入的 AAC 包流 SHA-256 为 `ee51b7bbdde3bce3d4a2f09047b5886f190008734fa5ab75a866887ea587df5d`。

独立核对原声、画面和[英文讲稿](https://ocw.mit.edu/courses/18-06-linear-algebra-spring-2010/d292ec07b3ed5124ae1409dc520e61fe_J7DzL2_Na80.vtt)。讲稿在第二式漏了加号，板书和原声为 `−x + 2y = 3`。核对系数矩阵时，第一行是 2 和 −1，第二行是 −1 和 2。等号右边的列向量从上到下是 0 和 3。

### Python 作用域

`scope` 取自 Ana Bell 的 [MIT 6.0001 第四讲](https://ocw.mit.edu/courses/6-0001-introduction-to-computer-science-and-programming-in-python-fall-2016/resources/lecture-4-decomposition-abstraction-and-functions/)，[视频](https://archive.org/download/MIT6.0001F16/MIT6_0001F16_Lecture_04_300k.mp4) 1150.330 至 1297.490 秒，4411 帧，像素宽高比 4:3，显示比例 16:9。非商业改编，裁切、转码、AI 中文配音与双语字幕按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 使用。无讲者或学校背书，不随代码发布。

对照[讲稿](https://ocw.mit.edu/courses/6-0001-introduction-to-computer-science-and-programming-in-python-fall-2016/89d4f8a478a957b49244641cb53d1cf8_MjbuarJ7SE0.vtt)与代码画面，分别核对实参和形参、局部变量和全局变量、打印和返回值、`None` 与字符串，并观察字幕是否遮住赋值语句或箭头。实验输入的 AAC 包流 SHA-256 为 `2fb1866207af9fab0c672d9f8a00b0575934c3b5932e95cc7ef8ae00844edbee`。

### 条件概率

`bayes` 取自 John Tsitsiklis 的 [MIT 6.041SC 第二讲](https://ocw.mit.edu/courses/6-041sc-probabilistic-systems-analysis-and-applied-probability-fall-2013/resources/lecture-2-video/)，[视频](https://archive.org/download/MIT6.041F10/MIT6_041F11_lec02_300k.mp4) 912.400 至 1052.400 秒，4196 帧，显示比例 4:3。原片标 [CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/)，课程页标 [4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)。非商业裁片、转码和 AI 配音按 4.0 使用，无讲者或学校背书，不随代码发布。

核对[讲稿](https://ocw.mit.edu/courses/6-041sc-probabilistic-systems-analysis-and-applied-probability-fall-2013/TluTv5V0RmE_captions.webvtt)与板书。已知 B 发生，分子是 A 与 B 的交集概率 2/6，分母是 B 的概率 3/6，比值为 2/3。B 的概率为零时该比值没有定义。实验输入的 AAC 包流 SHA-256 为 `d25eaf2c6e751bccbff17179116f73db72d262d05a04a9202df64a627d83f46b`。

各样本的包流可用 `.tools/bin/ffmpeg -v error -i examples/bayes.mp4 -map 0:a:0 -c copy -f hash -hash sha256 -` 核对，替换文件名即可。

## Harvard CS50 二分查找

Doug Lloyd 在 [CS50 Binary Search](https://cs50.harvard.edu/x/shorts/binary_search/) 中用动画同步演示伪代码、数组和四个状态变量。[原片](https://cdn.cs50.net/2017/fall/shorts/binary_search/binary_search-1080p.mp4)选取 179.700 至 310.700 秒，从有序前提讲到成功查找，保留 2560×1080 超宽画面及约 23.976 fps 的帧率。[官方英文 SRT](https://cdn.cs50.net/2017/fall/shorts/binary_search/lang/en/binary_search.srt) 仅供独立核验。Harvard University，[课程许可](https://cs50.harvard.edu/x/license/)。裁切、重编码、AI 中文配音与双语字幕按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 进行本地非商业实验。无讲者或学校背书，媒体不随源码发布。

```bash
.venv/bin/python scripts/sample.py --download --only binary --encoder cpu
./dub examples/binary.mp4 -o jobs/binary --keep-original
.venv/bin/python scripts/verify.py jobs/binary --example binary
.venv/bin/python scripts/verify_mix.py jobs/binary
```

第一遍只听中文，逐轮写下目标值、上下界和中间下标。第二遍对照上方表格及数组高亮。目标值 19，范围从下标 0 到 14，中点 7 的值是 15，故更新左端至 8。中点 11 的值大于目标，更新右端至 10。最后在下标 9 找到 19。检查每一步的比较方向和除法范围，尤其注意底部字幕是否挡住右下角的伪代码。

实验输入含 3141 帧，AAC 包流 SHA-256 为 `dcd45a61996c7baa08f1e010d324b89076366580cfe77234bb587ed4b7930d94`。

## Harvard CS50 AI 图像卷积

Brian Yu 在 [CS50 AI 第 5 讲](https://cs50.harvard.edu/ai/weeks/5/)中逐格移动卷积核，高亮当前像素块，再把结果填入特征图。截取[原片](https://cdn.cs50.net/ai/2020/spring/lectures/5/lecture5-720p.mp4) 3546.375 至 3689.750 秒，保留 1280×720、24 fps 及原声，第一句和最后一句在停顿处裁切。[官方英文字幕](https://cdn.cs50.net/ai/2020/spring/lectures/5/lang/en/lecture5.srt)只供验收。遵守 Harvard University [课程许可](https://cs50.harvard.edu/ai/license/)，本地非商业剪辑、转码和 AI 配音按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 使用。中文声音由 AI 生成，不代表讲者或学校。

```bash
.venv/bin/python scripts/sample.py --download --only convolution --encoder cpu
./dub examples/convolution.mp4 -o jobs/convolution --keep-original
.venv/bin/python scripts/verify.py jobs/convolution --example convolution --speaker
.venv/bin/python scripts/verify_mix.py jobs/convolution --device cpu
```

* 只听配音，区分 4×4 图像、实际使用的 3×3 核和举例用的 5×5 核。逐项相乘后求和，第一次取左上角九个像素，下一次向右滑动一个像素。讲者还提到允许更大的步长。
* 配合画面复查两次乘加。第一处从 `10 × 0 + 20 × (−1) + 30 × 0` 开始。第二处从 `20 × 0 + 30 × (−1) + 40 × 0` 开始，稍后提到 `30 × 5`。注意负号、乘数和高亮窗口是否同步。省略的算项不应凭空补读。
* 核中心是 5，上下左右为 −1，四角为 0。由此可独立算出特征图上排是 10、20，下排是 40、50。讲者只明确说出前三个值，第四个出现在画面中。检查字幕有无挡住结果。

实验输入含 3441 帧，AAC 包流 SHA-256 为 `09c9003bf838d249b6fe1d86712204aec4da1b6a405e53674e2a0b8f26a162bb`。

## 观看参照

以下链接仅供观看与对照。准备样例的脚本不会下载、配音或分发这些内容。

| 主题 | 片源与复核问题 |
| --- | --- |
| 矩阵变换 | 3Blue1Brown [线性变换](https://www.3blue1brown.com/lessons/linear-transformations/)和[矩阵乘法](https://www.3blue1brown.com/lessons/matrix-multiplication/)。先旋转还是先错切？右边的矩阵对应哪一步？ |
| 条件概率 | [StatQuest 条件概率](https://youtu.be/_IgyaD7vOOA)与 3Blue1Brown [贝叶斯定理](https://www.3blue1brown.com/lessons/bayes-theorem/)。已知条件变了，画面中作为分母的区域怎样变化？ |
| 卷积与代码 | 3Blue1Brown [卷积](https://www.3blue1brown.com/lessons/convolutions/)与 [MIT 18.S191 图像处理与动态规划](https://computationalthinking.mit.edu/Fall20/lecture3/)。能否跟上数组位置、滤波器和代码的变化？ |
| 注意力 | 3Blue1Brown [注意力机制](https://www.3blue1brown.com/lessons/attention/)与 [StatQuest 的讲解](https://youtu.be/PSs6nxngL6k)。谁发出查询、谁提供键和值？箭头和公式的读法是否对应？ |
| 离散傅里叶变换 | [MIT 18.S191](https://computationalthinking.mit.edu/Fall20/lecture26/) 与 [The Coding Train 的绘图实现](https://thecodingtrain.com/challenges/130-drawing-with-fourier-transform-and-epicycles)。从数学符号切换到程序时，变量名、复数和图像能否一一对应？ |

[Grant Sanderson 的推荐](https://www.3blue1brown.com/blog/recommendations/)还包括下列不同讲者。可从中选取难度和呈现方式不同的观看参照。

* [Welch Labs 的虚数系列](https://www.youtube.com/watch?v=T647CGsuOVU&list=PLiaHhY2iBX9g6KIvZ_703G3KJXapKkNaF)适合跟踪复数运算与几何图像的对应，尤其留意负号、平方和平方根。
* [Mathologer 讲 π 的超越性](https://youtu.be/WyoH_vgiqXM)适合检验证明中引入的假设、反证步骤和结论，区分无理数与超越数。
* [Looking Glass Universe 讲自旋](https://youtu.be/cd2Ua9dKEl8)适合检查物理术语、类比的适用范围和画面指代。

3Blue1Brown [作者说明](https://www.3blue1brown.com/about/)列有短片引用条件、翻译合作与授权方式，另有[中文团队](https://space.bilibili.com/88461692/)。引用片段、改编完整视频和使用讲者声音应分别核实许可。动画源码、成片与音轨可能适用不同条款。
