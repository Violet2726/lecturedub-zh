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
