# localdub 决策与进度

## 2026-12-22 12:03 CST — 初始化
- 在 WSL Ubuntu 24.04 的 /home/violet/projects/localdub 创建独立仓库。RTX 3050 Laptop 4096 MiB，空闲时卡上已占 79 MiB。i5-12500H，WSL 可用内存总量 7.8 GiB，交换区 8 GiB。
- 目标是本地、串行、独立进程完成英语单人视频的中文配音和字幕。只在项目内安装依赖和缓存，不修改驱动。待办为评估 pyVideoTrans，选型、安装、开发、验证 60 秒和 600 秒、续跑和改单句、编写说明。

## 12:05 — 先评估 pyVideoTrans，再决定集成边界

- 已实际浅克隆并阅读 [pyVideoTrans 4.21](https://github.com/jianchang512/pyvideotrans/tree/02f20dc70299b41b946b099c6324d42672d14ddc) 的 CLI、缓存和各提供方代码，未安装或跑其完整 GUI。优点为已有 VTV 串行调用、字幕回填、逐条 TTS 缓存和克隆子进程。见 cli.py 272–296、videotrans/task/_stage_dubbing.py 81–115。
- CLI 默认 clear_cache=True，可以关闭。但其 GGUF 路径 videotrans/translator/_llama.py 调用 activate_llama_server，翻译完成后没有在该接口确保退出。videotrans/tts/_qwenttslocal.py 会同时检查并可能下载 Base、CustomVoice。其自动下载、全局配置、Python 3.10 和大量提供方依赖会增加精简部署和强制离线的改造量。选择只自研调度、时间轴、缓存和质量检查，直接复用下列开源组件，不拷贝整套 GUI 代码。
- 计划依次运行 HTDemucs（4.1.0 内本地 safetensors 加载器）、Parakeet TDT 0.6B v3（onnx-asr INT8 CPU）、腾讯 Hy-MT3 1.8B Q4_K_M（llama.cpp 进程内调用，无端口）、Qwen3-TTS 0.6B Base（先试 faster-qwen3-tts CUDA Graph）及 FFmpeg。识别用 CPU 避免 NeMo 与显存压力，翻译先测 CPU 版。实际可用性和质量待测。
- 许可素材选 [CS50P Lecture 0, David J. Malan / Harvard University](https://cs50.harvard.edu/python/weeks/0/)，[课程许可 CC BY-NC-SA 4.0](https://cs50.harvard.edu/python/license/)，仅作本地非商业测试。下载公开 MP4 需要的片段，选择单人讲授区间。派生样例保留署名、说明 AI 配音、同许可。官方英文 SRT 仅用于选段和独立评估，推理只读视频音轨。
- 下载日志在 work/logs/；固定各模型修订号和校验值，网络仅用于研究、准备材料与安装。计划通过 Linux 进程级过滤器限制推理时的联网能力。

## 12:16 — 首批实现

- 完成控制器、进程锁、阶段状态/指标、字幕解析与分句、分离/识别/翻译初版。使用 libseccomp 仅限制本次推理及其子进程的 IPv4/IPv6 套接字，附加模型离线变量，避免任何本地 HTTP 服务。控制器用 NVML 采集整卡占用，不加载 Torch。推理按阶段进程退出释放资源。
- 已验证离线策略下读取实际视频、调用 ffprobe、NVML、提取原音轨和 --no-separate 干声处理。测试目录 work/dev/dry test，复跑命中两项缓存。开发样片裁点没有对齐帧，实测 59.958 秒，不能算入 60 秒验收；正式测试选帧对齐起点。
- FFmpeg、llama-cpp-python CPU wheel、Demucs 权重已下载并校验。其他权重和依赖还在下载，详见 work/logs/{fast,qc,small,wheel_download,video-data}.log。对大文件使用 curl 断点下载，上游 SHA-256 校验，慢速时可切换镜像；PyTorch 选择 2.8.0 的 PyPI CUDA 12.8 版。
- 下一步是自动选取参考、克隆、中文回听检查、按句变速合成、安装脚本和单元/真机验收。尚未完成全链路测试。

## 12:24 — 译配及合成初版

- 新增参考段选择、Qwen3-TTS 逐句缓存、SenseVoice INT8 回听和独立重读流程。回听用拼音编辑距离作为排查提示，不能代替人耳或保证翻译语义。字幕时刻放在绝对采样位置，FFmpeg Rubber Band 保持音高，MP4 默认中文音轨和可切换 mov_text 字幕，另提供外置可改 SRT。
- 已在禁止 IPv4/IPv6 的进程用 Hy-MT3 1.8B Q4_K_M + llama-cpp-python 0.3.38 CPU 真推理，4 句开发用例每句 0.8–1.1 秒，模型载入约 3 秒。记录不代表成片耗时。13 项测试通过（含模拟中断、单句缓存、SRT 校验、真实 FFmpeg 音轨字幕封装和损坏文件恢复）；测试音 260 Hz 在变速后约 260 Hz。
- 新增 install.sh、assets.lock.json（各模型与工具的地址和 SHA-256）、requirements.lock、scripts/assets.py。模型约 4.85 GB，CUDA/PyTorch wheel 约 3.91 GB。尚待 GPU 和整段实测；临时材料位于 work/。如中断，在旧下载进程结束后运行 ./install.sh --cn 继续。

## 12:36 — 补充离线检查和候选导出比较

- 18 个自编开发样本×3 种提示词已在本地 Hy-MT3 比较，含否定、数字、短语和术语。估算每秒发音单位均值为 4.67（带上下文口语）、4.79（默认）、4.48（精炼风格）。精炼样本曾把技术“性能”写成“表现”，先选前者，异常句重试。具体输出保存在 work/mt-pilot.json。
- 加入独立的公开样片下载/裁切脚本和离线验收脚本 scripts/sample.py、scripts/verify.py。后者可完整解码、对比视频包、音轨标记与字幕、计算词错误与时间偏差。可选 3D-Speaker CAM++ 只用于音色相似性对比，不能当成主观评分。运行库 SoX 解包在项目 .tools 内。所有推理子进程继承进程锁，父进程异常退出时通知子进程，避免孤立的 CUDA 模型。
- 境外源反复出现 TLS 断流。Qwen3-TTS 与 Hy-MT3 已通过权重校验。SenseVoice 续传换到 SHA-256 相同的 ModelScope 镜像，加载实测成功。Parakeet 的另一份 INT8 导出（sherpa-onnx）正在下载，三个公共镜像的 encoder/decoder/joiner 哈希一致。将以实测决定识别后端。

## 12:49 至 13:02 — 从开发片到正式素材

- 全部下载已经完成。50 项固定资产 10.208 GB，包含 4.857 GB 模型、3.910 GB CUDA 12.8/PyTorch、独立翻译加速选项 1.317 GB、工具及评估权重。不含 Python 小依赖、研发尝试与片段素材。开发过程因反复断点续传，没有精确总流量。此后只做本地工作。
- 正式采用相同 Parakeet TDT 0.6B v3 的 sherpa-onnx INT8 导出。它有完整的 token、timestamps、durations，离线识别成功，且与 SenseVoice 共用运行库。删除运行清单里的 onnx-asr 依赖，原备选下载只保留在工作区。两段测试素材实测 60.000 秒（1,440 帧）、600.000 秒（14,400 帧），音视频等长。
- 开发片段实测 Qwen3-TTS 的 xvector 配音回听错误较低，但英文 ICL 的成片配对声纹余弦中位数约 0.518，高于纯音色的 0.423。不同语言、句长、背景和口音会影响指标。默认 auto 先用 ICL，独立 SenseVoice 过程标出可疑句，重读过程改用 xvector，另一个回听进程选择较好结果。每个工作进程退出后才可启动下一步。
- 尝试直接导入 llama-cpp-python 0.3.37-cu130 时因 CPU 库含 AVX-512 指令异常退出，无显存溢出。确认本机 AVX2 后改用 0.3.38 CPU 主库，按 ggml 公开注册接口只加载固定包中的 libggml-cuda.so。实测 33/33 层上卡。同一 13 条译文测试由 CPU 62.3 秒降到 GPU 22.2 秒（均包含启动，受磁盘缓存影响）；GPU 实测约 1,749 MiB，保留 CPU 回退。所有文件均在项目中。
- 60 秒首轮运行用时 165.72 秒，整卡峰值 2,766.5 MiB。完整解码、原画、双份字幕和声音检查通过，但发现前文污染导致后一句漏掉 popular 含义，不能作为最终验收。更改为带标签的分句联译，逐条核验数量/顺序，异常时退回单句，不再直接拼上句作为背景；也减少在连词之后断开。首轮材料将归档在 work/dev。
- 已通过 15 项 Python 测试和单独的 Node SRT 导出测试。浏览器工具的本地文件 URL 限制使校对页没有完成真实点击验证。该页是附加校对入口，直接编辑 UTF-8 字幕与命令行流程独立可用。
- 600 秒分离预跑在 work/dev/long-review，实测 14/14 块 81.56 秒，整卡 920.5 MiB。下一步对长片识别、译文进行检查，再做改进版的两次完整验收和实际中断/重跑/改单句。

## 13:03 至 13:14 — 调整 CPU / GPU 分工

- 600 秒开发预跑完成。原 INT8 CPU 识别 102.95 秒（6 线程、当时机器负载下），相对课程参考字幕的归一化词错率约 4.16%，没有连续丢掉 4 词以上的删除段。GPU 翻译 135 条用时 53.13 秒。按中英逐条查看，发现括号、命令名等术语和部分从句不自然，尝试通用技术术语表和口述命令格式化。没有用参考字幕替换识别。
- 按用户要求让 GPU 优先承担适合的工作，CPU 也可正常多线程。临时单线程实验已结束。当前按可见 CPU 动态取值，这台机器上音频等用 4 线程，CPU 推理或软件编码上限通常为 6 线程，nice +5，等待时尽量不自旋。记录每个子进程的 CPU 时间。MP4 能复制时直接复制，否则尝试 NVDEC/NVENC，保留软件回退。
- 增加 [sherpa-onnx v2.0.4](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v2.0.4) CUDA 12 / cuDNN 9 版 ONNX Runtime 1.28.2，410,709,961 字节已校验，另有安装转换所需的 ONNX Python 依赖约 22 MiB。未下载第二套语音模型。混合后端原样跑 INT8 在 60 秒片上比纯 CPU 慢（13.65 对 6.22 秒，含模型加载），且消耗更多 CPU 时间。
- 仅在本机把锁定 INT8 权重还原到半精度表示，替换编码器动态量化计算为 CUDA 可执行的混合精度矩阵乘法/卷积，保留小型解码器和 joiner 的 INT8。不会恢复以前量化丢失的信息。60 秒识别预跑 4.59 秒，词错率仍为 4/229。600 秒 19 块在 21.44 秒内解码完成，预跑脚本随后因同时改了验证模块的导入而退出。已从保存的词时间戳独立复算得到 83/2020（4.11%），对齐 202/205 个标记，绝对偏差中位 50 毫秒、P95 为 180 毫秒。长片显存峰值 2,326.5 MiB。这些都是开发实测，不代替最后的全流程复跑。

## 13:15 至 13:18 — 加速后端落地与断网复装

- 取开发成片的同一组 15 条语音做中文回听比较。CPU INT8 用时 3.96 秒，直接选择 CUDA 的 INT8 用时 12.68 秒，混合精度 CUDA 用时 8.38 秒。为估算长批次开销，把这组语音重复送入模型共 135 次，仅作性能微测。CPU 用时 29.03 秒、消耗 107.98 个 CPU 秒，混合精度 CUDA 用时 17.81 秒、消耗 17.36 个 CPU 秒。实际长片测试不重复这些语音。自动模式用 GPU 识别英文。中文回听按批量选择，60 条以上用 GPU，短批次用 CPU。CUDA 后端失败时原进程退出后再尝试 CPU。
- 两套 GPU 语音图都在本地从锁定原件转换。计算图、外部数据文件及运行库单独校验 SHA-256。重新转换的结果和首轮一致。使用 UV_OFFLINE=1 ./install.sh --cn 从项目缓存复装并执行 ./install.sh --verify，两项都通过。118 个包依赖检查通过。一度出现 WSL 新连接超时，原进程正常进行，重连自动恢复，未重启 WSL。
- 开始在独立开发片执行 SIGINT、恢复、改一条字幕、重复运行、回滚字幕五步测试。日志见 work/logs/resume-proof.log。脚本执行时不干扰其他进程。
