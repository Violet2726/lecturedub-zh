# LocalDub · 本地英语视频转中文配音

面向 WSL2、Ubuntu 24.04 x86-64 和 RTX 3050 Laptop 4 GB。适合英文单人讲课、讲解、演示。一条命令输出普通话配音 MP4 和可编辑的简体中文字幕。会自动选择原片中一段清晰人声作为参考，也可指定自己的参考音频。请只处理获准使用的素材和音色。

## 在已安装的电脑上使用

先在 WSL 终端进入项目并传入视频。Windows 的 `D:\Videos\talk.mp4` 对应 `/mnt/d/Videos/talk.mp4`。路径含空格或中文时加引号。

```bash
cd /home/violet/projects/localdub
./dub "/mnt/d/Videos/talk.mp4"
```

在 Windows PowerShell 中也可以传入带盘符的路径。复制路径后用单引号括起来。

```powershell
wsl.exe -d Ubuntu-24.04 --cd /home/violet/projects/localdub --exec ./dub 'D:\Videos\talk.mp4'
```

在当前电脑上也可以把一个本地视频拖到 `LocalDub.cmd` 上。它调用固定路径下的 WSL 项目，转换不依赖 Windows Python。其他电脑请按实际发行版和项目路径修改此启动文件。

完成后终端会打印视频、字幕和统计文件的绝对路径，以及资源管理器可打开的任务目录。默认写入项目的 `jobs/视频名-指纹前8位/`。在资源管理器地址栏输入 `\\wsl.localhost\Ubuntu-24.04\home\violet\projects\localdub\jobs` 即可打开。`-o` 可以指定一个新的任务目录，建议用 WSL 的 Linux 文件系统保存中间缓存。

| 文件 | 用途 |
| --- | --- |
| `dubbed.mp4` | 原画、默认中文 AAC 音轨、可开关的中文软字幕。 |
| `zh.srt` | UTF-8 简体中文字幕，亦是校稿入口。 |
| `en.srt` | 从音频识别出的英文，必要时可纠正专名。 |
| `review.html` | 本地校对页，可按句回放、筛选、搜索、编辑和导出 SRT。 |
| `review.json` | 中英逐句对照、回听识别、速度、时间、建议复核的行号。 |
| `last-run.json` | 最近一次执行的阶段、耗时、缓存命中数和整卡显存采样。 |
| `runs/<时间>/` | 历次配置、工作进程号、指标、分句选择和校对前备份。 |
| `.cache/` | 原音轨、分离块、识别结果、音色参考、翻译、逐句原始及变速后的音频。请保留以便续跑。 |

播放软件未自动显示字幕时，选择“简体中文”轨或手动加载 `zh.srt`。软字幕不覆盖原视频画面。输出视频含 AI 合成配音标记。如希望切换英语原声，加 `--keep-original`。

## 校稿和续跑

1. 如果只想先看译文，执行 `./dub "讲座.mp4" -o jobs/talk --stop-after translate`。
2. 编辑 `jobs/talk/zh.srt`，以 UTF-8 保存，保持每条时间在视频范围内，条目间用空行分隔，同一时刻只保留一条。可以修改文字、时间、增删或合并条目。
3. 执行 `./dub "讲座.mp4" -o jobs/talk`。完整成片后仍可反复执行第 2、3 步。运行中途按 Ctrl+C 也可重跑同一命令。收到中断后等当前进程退出，再继续运行。
4. 如有英文误识别，先修正 `en.srt` 的文字，再执行相同命令。相同条数和位置下，手工改过的中文优先。两种字幕同时增删条目会使对应关系不明确，此时程序会提示处理冲突。避免在推理进行时改文件。

只改中文文字时保留原始识别、翻译、参考人声及其他句子的音频。只改时间时，原始配音可复用，变速基于新的可用时长计算。新时间压缩前一句可用的间隙时，前一句的变速也可能受影响。重新混音和封装会生成新的视频文件。完全不变时直接使用已校验的成片。重复文本可以共用同一录音。更换参考音频或克隆方式会重做相应配音。

每块分离、识别和每条翻译、配音都会独立保存。输出和缓存先写临时文件，成功后才替换。可恢复到最后一个完整提交的块或句。任务目录绑定输入内容和人声分离模式。视频被替换或要切换 `--no-separate`，请用新的 `-o` 目录。

也可以双击任务目录的 `review.html` 打开本地校对页。让它与 `dubbed.mp4` 保持在同一目录。按“待核对”筛选，选择一句即可播放，左侧能看到英文、中文和机器回听内容。改字不会立刻改变旧视频中的声音。点击“导出 SRT”，用导出的字幕替换原目录中的 `zh.srt`，再执行原命令。如果浏览器限制文件访问，可直接用文本编辑器修改 `zh.srt`。

## 参数

| 参数 | 用法 |
| --- | --- |
| `--stop-after asr/translate/tts/align` | 四选一，在对应阶段后暂时退出。 |
| `--keep-original` | 增加一条可切换的英语原声。 |
| `--no-separate` | 适用于只有人声的干净录制。跳过分离，成片中不混入原背景音。 |
| `--bg-db -8` | 降低分离后的背景声，默认 -4 dB。原声泄漏明显时可以进一步降低。 |
| `--voice auto` | 默认。先用带逐字稿的参考音频克隆，回听差异大的句子改用纯音色特征重试。自备无逐字稿音频时使用纯音色特征。 |
| `--speech-device auto` | 默认 GPU 识别英语和批量回听，少于 60 条的回听批次用 CPU。传 `cpu` 或 `cuda` 可固定设备。 |
| `--mt-device auto` | 自动尝试 GPU 翻译，加载失败后换独立 CPU 进程。传 `cpu` 或 `cuda` 可固定设备。 |
| `--voice xvector` | 仅提取说话人音色特征，跨语言时较少带入参考片段的词音。 |
| `--voice icl` | 同时使用英文参考音频和逐字稿，可影响口音和语调。 |
| `--reference "/path/ref.wav"` | 使用经授权的清晰单人参考录音。推荐 4～8 秒，最多读取开头 12 秒。 |
| `--reference-text "..."` | 使用自备参考音频和 icl 模式时，填写与实际参考片段一致的英文逐字稿。 |
| `--glossary glossary.json` | JSON 字符串映射，例如 `{"function": "函数", "argument": "参数"}`。传入时替换内置提示，优先按你的术语表翻译，仍需核对。 |
| `--no-retry` | 生成回听记录，省去自动重读。 |
| `--no-check` | 跳过中文回听检查和重读，节省时间。 |
| `-h` | 查看全部参数。 |

默认有少量英语习语提示。检测到至少三种编程相关表达时，会用项目里的 [编程术语表](localdub/programming.json)。口述的脚本命令会规范成常见写法，朗读时将文件后缀、缩写和百分数改写得更便于发音，原始识别保留在 `en.srt`。想关闭自动术语时，用内容为 `{}` 的 JSON 文件传给 `--glossary`。改过术语表后保留相同选项再运行。

## 安装与离线检查

当前项目已独立安装。在新副本中需要 Python 3.12 和 venv、curl、dpkg-deb、libseccomp2、可用的 WSL CUDA 环境和匹配的 Windows 驱动。先确认 WSL 能运行 `nvidia-smi`。安装过程不使用 sudo，不更改驱动。建议至少预留 28 GB 可用空间，另为视频和中间音频留空间。

```bash
cd /home/violet/projects/localdub
./install.sh --cn
./install.sh --verify
```

`--cn` 优先使用国内镜像，也可直接执行 `./install.sh`。首次安装需要网络获取开源依赖和权重。大文件续传后核对 SHA-256，网络中断时重新执行安装命令。安装器把依赖放在 `.venv`，FFmpeg、ffprobe、SoX 放在 `.tools`，模型放在 `models`。`assets.lock.json` 固定模型、CUDA 轮包和工具的来源及校验值。`requirements.lock` 记录其余 Python 库的精确版本。`vendor/` 和 `work/wheels/` 保存已下载的安装文件。FFmpeg 使用带 Rubber Band 的 Linux 构建，若上游移除旧构建，保留已有的 `vendor/ffmpeg.tar.xz` 便于恢复安装。

默认安装 PyTorch 2.8.0 的 CUDA 12.8 wheel。语音识别使用与之配套的 CUDA 12 和 cuDNN 9，在安装时将现有 INT8 权重转换成适合 GPU 的混合精度计算图。增加约 1.73 GB 本地文件，原始 INT8 模型保留作 CPU 回退。新安装选择 `LOCALDUB_CPU_SPEECH=1 ./install.sh --cn` 可跳过 411 MB 的语音加速下载和转换。翻译单独使用项目内的 ggml CUDA 13.0 库，仅在翻译进程中加载。它们和驱动是不同组件。新机器若不希望下载约 1.32 GB 的可选翻译加速文件，用 `LOCALDUB_CPU_MT=1 ./install.sh --cn`，仍然可以用显卡分离和配音。

下载清单含 51 项共 10.62 GB（十进制，包含 4.86 GB 模型、加速组件和 28 MB 的可选音色评估模型），另计 Python 小依赖、测试视频和断线重试。安装缓存与解压文件占用的磁盘空间大于网络下载量。本机开发、模型、安装包及所有样片缓存合计约 25.17 GB，使用 WSL 的 du 统计，不等于下载流量。

安装后无需启动服务、无需激活环境或提供密钥。`./dub` 仅使用本地路径，设置离线环境变量，并通过 libseccomp 在本次进程及子进程中禁用 IPv4/IPv6 套接字。每个工作进程都校验该限制。它不更改系统防火墙或其他应用的联网状态。

## 运行机制

| 阶段 | 本地实现 | 资源控制 |
| --- | --- | --- |
| 音频 | FFmpeg，HTDemucs | GPU 每次仅处理一个推理窗口。分离缓存每 45 秒保存，块边缘带上下文。 |
| 英语识别 | NVIDIA Parakeet TDT 0.6B v3，sherpa-onnx | GPU 混合精度编码器，解码器和联合网络为 INT8。按低能量间隔切块，结合词元时间、标点与停顿分句。 |
| 翻译 | Tencent Hy-MT3 1.8B Q4_K_M，llama.cpp | 优先 GPU。将跨字幕分句的原句按标签一起翻译，核对标签数量、顺序和非空内容，必要时逐句重译。 |
| 配音 | Qwen3-TTS 12Hz 0.6B Base，faster-qwen3-tts | GPU，BF16、单句串行、静态缓存、每次解码 48 帧并保留上下文。 |
| 回听 | SenseVoice（WSYue-ASR 导出） | 大批量用 GPU 混合精度，小批量用 CPU INT8。根据中文读音差异标出可疑条目。疑难句在新的 TTS 进程重读，再用独立进程复核。 |
| 合成 | FFmpeg Rubber Band、AAC、mov_text | 先缩短过长的低能量停顿，保留边缘语音并淡化接缝，再保持音高调整句长，按绝对采样位置混音。兼容时复制视频流。需要转码时按顺序尝试 NVDEC 与 NVENC、仅 NVENC、软件 H.264。 |

不限制系统或其他任务。程序自身以 nice +5 运行，常用音频运算按机器资源最多使用 4 个线程，CPU 识别、翻译或软件编码最多 6 个工作线程。GPU 库还会自行创建辅助线程。

同一项目用进程锁限制并发。控制进程不加载模型。上一阶段工作进程退出后才启动下一阶段，避免同时占用显存。采样间隔约 100 毫秒，整卡数据包含桌面和其他程序，可能漏掉更短的峰值。整卡数字包含本机约 134 MiB 驱动预留。PyTorch 步骤另记最大分配和保留显存。

## 排错

| 现象 | 处理 |
| --- | --- |
| 未检测到 CUDA | 先在 WSL 终端运行 `nvidia-smi` 和 `./install.sh --verify`。项目不改驱动。 |
| 其他应用占用显存 | 等有足够空间后重跑相同命令。识别和翻译可以分别传 `--speech-device cpu`、`--mt-device cpu`，配音仍需 GPU。 |
| 下载中断 | 保留 `.part` 等文件并重试安装，按校验结果续传或切换镜像。 |
| 报错指向具体字幕 | 按提示更正时间、长度、空行或过长文本后直接重跑。不要覆盖 `.cache`。 |
| 机器回听认为读错 | 在 `review.html` 或播放器中听该句。标点、同音字、英文缩写都可能影响判定。用适合朗读的文字修正 `zh.srt`，必要时替换参考音频。 |
| 参考中混入其他人声 | 选择一段授权的单人干声，使用 `--reference`。若只有干净人声且无需背景音，也可以用新任务目录和 `--no-separate`。 |
| 提示任务目录属于别的视频 | 换一个新的 `-o` 目录。项目不会覆盖旧任务。 |

## 样例、测试和限制

在本机 WSL 项目中，`examples/one-minute` 和 `examples/ten-minutes` 是从零开始运行的自动样片。另有 `examples/ten-minutes-reviewed` 示范字幕校订。默认算法没有读取校订稿，也不会把它用到其他输入。详细统计见 [实机验收记录](BENCHMARKS.md)。

Windows 交付文件夹中的视频、字幕和校对页是便于播放的副本。要复用已完成的推理，请编辑 WSL 原任务目录里的 `zh.srt`，或把校对页导出的 SRT 保存回原任务目录，再运行原命令。源码压缩包里不含模型、环境和样例媒体，已安装的 WSL 项目可直接运行。

```bash
./dub examples/one-minute.mp4 -o examples/one-minute
./dub examples/ten-minutes.mp4 -o examples/ten-minutes
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python scripts/verify.py examples/one-minute --example one-minute --speaker
.venv/bin/python scripts/verify_mix.py examples/one-minute
```

详见 [样例与许可](examples/README.md)、[决策和进度](DECISIONS.md)、[上游模型和转换说明](MODELS.md) 及 [测试记录](BENCHMARKS.md)。若在新安装中需要可选的音色比较权重，联网准备时执行 `.venv/bin/python scripts/assets.py --groups evaluation`。验证其他视频时去掉 `--example`。官方英文参考字幕仅供样例事后评测，普通视频不需要参考字幕。额外的 `scripts/verify_mix.py` 直接回听成片里的第一条音轨，以 `mix-check.json` 保存结果，不改动成片。它与配音程序共用进程锁，不要同时启动。

- 单一参考音色贯穿整片。不同说话人、重叠讲话、唱歌及背景音乐响亮的场景可能出现误识别、串音或残留英文。
- 时间同步以句子为单位，不做口型重绘。中英文时长差异较大时可能语速较快或句尾留白。请优先复核 `review.json` 的 `review` 行号。
- 口音、姓名、缩写、代码、数字或计量单位可能译错或读错。回听对比关注发音，不能验证译文语义，也不能证明与真人听感完全一致。
- 任务目录含原声、音色参考和缓存，注意隐私。分享成片前请确认授权并注明 AI 配音。不要把整个任务目录直接分发。
