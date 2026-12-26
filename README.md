# LectureDub-ZH · 英文讲解视频中文配音

把英文计算机、数学等单人讲解视频转成普通话配音视频。默认在画面底部显示中英双语字幕，中文在上、英文在下。保留背景音，可选保留英文原声。

默认处理顺序为 HTDemucs 分离、Whisper large-v2 转录、Hy-MT3 1.8B Q8 翻译、VoxCPM2 Q8 配音、Whisper 回听和 FFmpeg 混音压字。

项目面向 WSL2 和 4 GB 显存的 NVIDIA 显卡。模型和依赖准备完成后可断网使用，无需在线推理、API 密钥或订阅。请只处理有权使用的视频和音色，并向听众说明中文声音由 AI 合成。

## 已安装时

在 WSL 里进入项目目录，传入一个本地文件。

```bash
cd ~/projects/lecturedub-zh
./dub "/mnt/d/Videos/talk.mp4"
```

终端打印结果路径。默认任务目录位于 `jobs/视频名-内容指纹/`。如需指定目录，可传 `-o jobs/talk`。保留任务目录即可续跑。

| 主要文件 | 如何使用 |
| --- | --- |
| `dubbed.mp4` | 直接播放。默认中文音轨，双语字幕随画面显示。 |
| `zh.srt` | UTF-8 中文稿。改字、修改时间、合并或拆分句子后重跑。 |
| `en.srt` | 导入或从原声识别出的英文。可修正姓名、数字和术语。 |
| `review.html` | 离线校对页。按语义提示或回听差异筛选，逐句对照原声，调整译文和起止时间，导出中文 SRT。 |
| `review.json` | 与最近一次完成的成片绑定的逐句记录，含英文、中文、翻译检查证据、朗读稿、机器回听和音频时间。 |
| `last-run.json` | 最近一次运行的耗时、设备、显存和各阶段缓存命中情况。 |

### 原片已有字幕

用 `--subtitles existing` 沿用原画中的字，避免重叠。再加 `--keep-original`，即可在播放器内切回英文。这个模式不会改写画面中的原有文字，中文配音稿仍单独保存。

```bash
./dub "/mnt/d/Videos/course.mp4" --subtitles existing --keep-original
```

输入也支持一对完整、未加密的本地 `.m4s` 音视频文件。传入包含这两个文件的目录，或其直接上层目录。一个目录有多组视频时请选择具体的子目录。程序不读取账号信息或播放地址，合并副本保存在项目的 `work/inputs/` 中。音视频时长差超过一秒时会拒绝配对。

### Windows

项目位于默认发行版的 `~/projects/lecturedub-zh` 时，可把本地视频拖到 `LectureDub-ZH.cmd`。在 PowerShell 中也可用以下命令。第二条适用于已带字幕的片源。

```powershell
.\LectureDub-ZH.cmd 'D:\Videos\talk.mp4'
.\LectureDub-ZH.cmd 'D:\Videos\课程目录' --existing
```

若项目不在默认位置，可在 PowerShell 设置 `$env:LECTUREDUB_ZH_DISTRO` 和 `$env:LECTUREDUB_ZH_WSL_DIR`。路径填写 WSL 内的项目目录。要使用全部选项，可直接执行 `wsl.exe --cd '~/projects/lecturedub-zh' --exec ./dub 'D:\Videos\talk.mp4' --keep-original`。

## 首次安装

在现有 CUDA 环境的 Ubuntu 24.04 x86-64 上测试，要求 Python 3.12、venv、curl、flock、libseccomp2。WSL 内应能执行 `nvidia-smi`。建议为程序与安装缓存留出 30 GB，另为片源、逐句音频和输出留空间。将源码解压到 WSL 的 Linux 文件系统，在项目内执行以下命令。

```bash
./install.sh
./install.sh --verify
./dub --help
```

- 首次安装联网。`./install.sh --cn` 优先使用国内镜像。大文件中断后可重跑，安装器按长度和 SHA-256 核对下载。版本、哈希与来源见 [依赖锁](requirements.lock) 和 [资源清单](assets.lock.json)。
- 默认资源清单约 12.11 GB（十进制），其中模型与配套文件约 6.53 GB，其余包含 PyTorch、CUDA 和媒体工具，另计 `requirements.lock` 的组件及可选字体。安装器只在项目目录中创建 `.venv`、`.tools`、`models`、`vendor` 和 `work`。不安装驱动，不要求 sudo。
- 默认使用本机已有的中文和英文字体。缺少 Windows 字体时安装器会获取约 17 MB 的 Noto Sans CJK SC。可用 `LECTUREDUB_ZH_ZH_FONT` 和 `LECTUREDUB_ZH_EN_FONT` 指向自己有权使用的字体文件。
- 默认安装翻译用的 CUDA 后端。若要节省下载量，首次安装可设置 `LECTUREDUB_ZH_CPU_MT=1`，让翻译用 CPU。分离和配音需要 CUDA。
- 离线校验用 `./install.sh --verify`。生成时，控制器通过 libseccomp 限制本进程及其子进程新建 IPv4/IPv6 套接字。每个模型在独立进程中加载，退出后再运行下一阶段。整个项目同时只处理一个任务。

## 使用已有字幕

选择顺序为显式指定的 `--english`，视频同目录的同名 `.en.srt`、`.en.vtt`，最后是唯一标明英语、非强制的内嵌文本轨。都没有时才运行 Whisper。软件不判断字幕是否人工制作。内嵌图像字幕和画面里的字不会被识别为可编辑稿。只有中文稿时，程序仍需英文稿或原声转录来制作双语字幕。

```bash
./dub lecture.mp4 --english lecture.en.vtt --glossary channel.json -o jobs/lecture
./dub course.mp4 --english source.srt --chinese checked.srt -o jobs/course
```

提供 `--chinese` 时直接用给定译稿，跳过翻译。最好用时间一致、逐条配对的中英文稿。仅导入英文时会合并停顿很短的未完短句。输入文件应为 UTF-8 编码，时间单调、无交叠。滚动式字幕请先整理。任务目录中的 `en.srt`、`zh.srt` 是工作副本，原始文件保持不变。两处同时修改同一语言的内容且结果不同，程序会停下并保留两份稿件。

## 控制术语和读音

按频道保存一个 JSON 文件。每个词条用 `keep` 指定保留原词，或用 `translation` 指定译法。可选的 `spoken` 仅改变配音。例如把下面的内容保存为 `channel.json`。

```json
{
  "CLI": {"keep": true, "spoken": "C L I"},
  "PyTorch": {"keep": true, "spoken": "Pie Torch"},
  "cache miss": {"translation": "缓存未命中"},
  "dot product": {"translation": "点积", "spoken": "点积"}
}
```

程序把匹配的术语提示给翻译模型，检查译文是否包含约定词形。读法只替换字幕中实际出现的目标词。重新运行时保持 `--glossary` 参数。只改读法不触发重译。建议先用 `--stop-after translate` 浏览译文，再生成声音。

| 屏幕文字 | 朗读稿 |
| --- | --- |
| `O(n²)` | 大 O，n 的平方 |
| `O(n log n)` | 大 O，n 乘以 n 的对数 |
| `a_i != 0` | a 下标 i 不等于零 |
| `1/2 + 1/3 = 5/6` | 二分之一加三分之一等于六分之五 |
| `hello.py` | hello 点 P Y |
| `1e-4` | 一乘以十的负四次方 |
| `-2²` | 二的平方的相反数 |
| `(-2)²` | 负二的平方 |
| `1/(n+1)` | 一除以左括号，n 加一，右括号 |

程序只转写有限的数学记法，不计算公式。复杂求和式、嵌套括号、缩写、隐含运算和同音字都需要复核。英文中说成单词的公式可能被识别器误分，例如把集合里的几个数认成一个整数。

在任务目录中打开 `review.html`。用“语义”筛选查看比较关系、否定、数值、公式或代码的原文和译文证据。“检测到冲突”表示两侧识别出的信息不一致，“待确认”也可能来自上下文、歧义或未识别的同义表达。没有提示仍需抽查。机器回听只比对读音，无法证明翻译正确。中文同音字可能让“复数”和“负数”听起来一样，可用“在复平面上”等上下文消歧。

在 `--stop-after translate` 暂停时可听英语原声并核对预计朗读稿。用 `--stop-after align` 暂停可预听尚未混音的中文。生成成片后，点击句子播放中文视频，点“听原声”对照同一时段的英文。原声播放器需要保留任务目录内的 `.cache/source.flac`。暂停时的预览页不会加载旧成片。成片校验会比对视频、两种字幕和校对记录的内容摘要。

## 修改与续跑

```bash
./dub "lesson.mp4" -o jobs/lesson --stop-after translate
# 打开 jobs/lesson/review.html 校对，导出并替换 jobs/lesson/zh.srt。
./dub "lesson.mp4" -o jobs/lesson
```

中断后重新执行相同命令即可。完整生成后，也可以修改 `zh.srt` 再执行原命令。若使用校对页，请将导出的文件保存回原任务目录，替换 `zh.srt`。时间可精确到毫秒。导出时会检查重叠、越界、无效文本及不足 150 毫秒的时段。离开页面前请确认已下载，改稿后重新执行命令才能更新音频、字幕及复核结果。若浏览器无法直接播放，可选择对应的本地媒体。

- 改一句中文，只重新生成改变的句子。相同内容可以复用同一份录音。只改时间时复用原录音，按新时间窗重新对齐。如改动挤压了前一句的可用间隔，前一句也可能需要调速。最终视频会重新封装，压字需要重新编码画面。
- 改英文后，程序按改动重译。位置和条数一致时优先保留手改中文。若同时重排两种语言的条目，程序无法可靠确定对应关系，会提示处理冲突。
- 双语字幕按中文时间显示。条数相同时依次配对，中文条数改变后按时间重叠配对。长句尽量沿停顿与标点分屏。跨句的英文可能重复，缺少对应英文的新增句只显示中文。
- `.cache/`、`job.json` 与 `runs/` 保存分块、音色、翻译、逐句录音与历史指标。请勿在运行中修改它们。换了片源内容或改变是否分离背景音时，用新的任务目录。

### 字幕挡住了终端或公式

默认双语模式首次合成时，程序每秒抽取一张低分辨率灰度图，检测下半屏明暗背景上的密集文字行。字幕优先放在底部中央，发生冲突时可略缩、横移或成对上移。检测结果缓存在任务内。它无法读懂屏幕内容，手写字、图表、低对比度文字、快速切镜和密集页面都可能漏判。

需要指定位置时，在任务目录新建 `subtitle-layout.json`，再执行原命令。规则覆盖所选条目的自动位置。填 0 可恢复该范围的默认底部居中位置。下面的规则将 `zh.srt` 第 3 至 5 句的双语字幕上移画面高度的 5%。区间含首尾，不能重叠，上移范围为 0 到 20。改变分句后请同步调整序号。

```json
[{"first": 3, "last": 5, "lift_pct": 5}]
```

## 常用选项

| 选项 | 用途 |
| --- | --- |
| `--keep-original` | 增加英文音轨，默认仍播放中文。 |
| `--no-separate` | 纯人声录音可跳过分离。不会保留原背景。 |
| `--bg-db -8` | 降低背景音，默认值为 -4 dB。 |
| `--reference ref.wav` | 指定已获授权的单人干声。建议 4 到 8 秒，最多读取前 9 秒。全片、重读和续跑都用相同参考。 |
| `--glossary terms.json` | 频道术语和读音表，同名条目覆盖内置提示。 |
| `--speech-device auto` | 英文识别和中文回听优先用 GPU。可指定 `cuda` 或 `cpu`。 |
| `--mt-device auto` | 翻译优先用 GPU。自动模式下，加载 GPU 后端失败会另起进程尝试 CPU。 |
| `--stop-after translate` | 暂停点还可选 `asr`、`tts`、`align`，继续时去掉该选项。 |
| `--no-retry`、`--no-check` | 分别跳过自动重读，或连同回听一并跳过。默认建议保留。 |

## 质量边界

工具按一句一段对齐，不做口型重绘。单一说话人、清楚干声最合适。多人重叠、背景人声、强音乐、方言、英文缩写、人名和数学符号都可能造成偏差。音色、语气、发音不能保证和真人相同。自动回听只查读音近似程度，同音字、数字和语义仍需人工核实。

若配音持续偏离，优先检查参考是否含其他人声、点击声或背景噪声，必要时用 `--reference` 指定更干净的片段。若个别句过快，先缩短译文。如果 CUDA 进程异常中止（SIGABRT），会在新进程中重试一次。识别、翻译和回听的自动模式可以接着回退到 CPU。显存不足时，请等其他占用降低再续跑。整卡显存统计含系统和其他程序，按约 100 毫秒采样，可能错过短峰值。

## 验证与开发

在已安装的项目中检查一次完整任务。验证脚本也使用项目锁，请等生成完成后再执行。

```bash
.venv/bin/python scripts/verify.py jobs/lesson
.venv/bin/python scripts/verify_mix.py jobs/lesson
.venv/bin/python -m unittest discover -s tests -v
node tests/test_export.cjs
```

第一条完整解码，检查语音覆盖、混音延迟与字幕。压字模式会为每屏抽取一帧，分别检查中英文字形与描边。第二条直接回听最终 AAC 音轨，记录为 `mix-check.json`。可选的声纹评估需在联网准备阶段先执行 `.venv/bin/python scripts/assets.py --groups evaluation`，然后为 `verify.py` 增加 `--speaker`。声纹余弦只能用于比较，不能换算成真人相似百分比。

贡献前请运行测试，功能修改补充回归用例。普通问题请提供版本、发行版、GPU 型号、触发步骤与脱敏错误。涉及隐私的问题请通过维护者的非公开渠道联系。不要在公开问题、源码或测试中提交个人视频、录音、声纹、真实字幕、账号信息或整份任务目录。

[设计记录](DECISIONS.md) · [模型与第三方许可](MODELS.md) · [验证数据](BENCHMARKS.md)

## 许可

自有源码按 [Apache-2.0](LICENSE) 提供。模型、外部程序、驱动、字体和素材分别按各自的许可使用，源代码归档中不包含这些资源。
