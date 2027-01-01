# 模型、组件和使用范围

所有推理都在本机完成。安装器根据 [资源锁文件](assets.lock.json) 和 [Python 依赖锁](requirements.lock) 获取固定版本并检查摘要。源码包只包含项目代码、测试、文档和清单，不分发模型权重、第三方运行库、个人录音或声纹。

## 当前配方

| 环节 | 模型和库 | 选择依据与许可 |
| --- | --- | --- |
| 工作流评估 | [pyVideoTrans 4.21 源码](https://github.com/jianchang512/pyvideotrans/tree/02f20dc70299b41b946b099c6324d42672d14ddc) | 先审阅命令行、缓存和提供方实现。没有安装或实测整套软件。独立调度便于逐进程收回显存，避免常驻翻译服务和运行时补下载。 |
| 分离人声 | [HTDemucs 权重](https://huggingface.co/adefossez/HTDemucs)、[Demucs](https://github.com/facebookresearch/demucs) | 用本地 safetensors。保留其余声部分轨作背景，长音轨按块存盘。[Demucs 代码](https://github.com/facebookresearch/demucs/blob/main/LICENSE)为 MIT 许可。权重以实际来源条款为准。 |
| 识别与回听 | [Whisper large-v2 的 INT8 转换](https://huggingface.co/mukowaty/faster-whisper-int8/tree/main/faster-whisper-large-v2-int8)、[faster-whisper](https://github.com/SYSTRAN/faster-whisper) | [原始代码和权重](https://github.com/openai/whisper#license)及[转换模型说明](https://huggingface.co/mukowaty/faster-whisper-int8)标为 MIT。英文逐词定时，普通话逐句独立回听。磁盘存放预量化权重，CUDA 以 `int8_float16` 执行，CPU 为 `int8`。有足够显存时批量识别，并对置信度、漏词和特殊读音复核。每个阶段独立运行。 |
| Linux CPU 中文回听 | [SenseVoiceSmall](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) by FunAudioLLM / FunASR, Alibaba Group · [社区 ONNX INT8 转换](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07) | 权重适用 [FunASR 模型协议 1.1 及 SenseVoiceSmall 授权说明](https://github.com/QwenAudio/SenseVoice/blob/995f3f014d60436dd3f0272b1cad4daa6a46d35c/MODEL_LICENSE.md)。[sherpa-onnx 2.0.4](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/LICENSE) 运行库为 Apache-2.0。固定中文，保留口述形式。 |
| 翻译 | [腾讯 Hy-MT3 1.8B GGUF](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/tree/main)、[llama.cpp](https://github.com/ggml-org/llama.cpp) | [模型许可](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/blob/main/LICENSE.txt)为 Apache-2.0，推理库为 MIT。使用 Q8_0。生成与反向条件评分共用同一模型实例，数值、变量与逻辑检查单独执行。 |
| 音色克隆 | [OpenBMB VoxCPM2](https://huggingface.co/openbmb/VoxCPM2)、[社区转换文件](https://huggingface.co/audio-cpp/audio.cpp-gguf/tree/main/VoxCPM2-GGUF) | 官方标注 Apache-2.0。[社区仓库的逐模型清单](https://huggingface.co/audio-cpp/audio.cpp-gguf)也将 VoxCPM2 列为 Apache-2.0。该仓库包含多种授权，结论仅适用于这里选定的 VoxCPM2。使用 Q8_0、固定英文人声、简体中文读稿、原生 48 kHz 输出。 |
| 配音运行库 | [audio.cpp 0.9.9](https://github.com/0xShug0/audio.cpp/releases/tag/v0.9.9)、[C 接口](https://github.com/0xShug0/audio.cpp/blob/v0.9.9/include/audiocpp.h) | [库许可](https://github.com/0xShug0/audio.cpp/blob/v0.9.9/LICENSE)为 Apache-2.0。Windows x64 使用 CUDA 12.4 构建，Linux x86-64 使用 CUDA 12.8 构建，保留随附许可。工作进程直接调用 C 接口，每一轮复用参考音特征。编码容量按参考音实际长度和完整音频块计算，分块解码 48 kHz 音频，退出时释放会话。 |
| 合成 | [FFmpeg](https://ffmpeg.org/ffmpeg-filters.html#atempo)、[FFmpeg-Builds 构建](https://github.com/FFmpeg-Builds/FFmpeg-Builds) | 项目只调用独立程序。使用 atempo 调速及 libass 压字。当前 FFmpeg 构建附 GPLv3 许可，见 `.tools/LICENSE.txt`。如另行分发二进制，请先阅读 [FFmpeg 许可说明](https://ffmpeg.org/legal.html)。 |
| 参考音与验收 | [sherpa-onnx 说话人模型发布页](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models)、[3D-Speaker](https://github.com/modelscope/3D-Speaker) | 中英双语 CAM++，约 27 MiB，模型文件随常规安装准备。用于检查参考音能否代表主讲人，也可比较原片与成片对应片段。只做相对参考，不判断身份，不把余弦值换成相似度百分比。 |

字幕换行和分页使用 [rjieba 0.2.2](https://pypi.org/project/rjieba/0.2.2/)，词典随锁定的原生扩展安装，无需另行联网。[Python 扩展](https://github.com/messense/rjieba-py)、[jieba-rs](https://github.com/messense/jieba-rs) 和 [jieba](https://github.com/fxsjy/jieba) 采用 MIT 许可，见 [NOTICE](NOTICE)。分词只影响版面，不用于改写字幕和朗读稿。

## 实测带来的取舍

- 先用有权使用的英文字幕。无字幕时，用同一份人声和独立课程对照稿测试 [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) 与 large-v2。后者在两段计算机讲课中词错误更少，起点误差的高分位略大。[实测方法与数值](BENCHMARKS.md)列出范围。
- 比较了 [Systran 的常规转换](https://huggingface.co/Systran/faster-whisper-large-v2) 和 [预量化转换](https://huggingface.co/mukowaty/faster-whisper-int8)。后者可省约 1.51 GB，使用相同的 CUDA 推理精度。两段课程样本的逐词文本和词起点相同。不同材料仍可能产生差异，加载速度受系统和磁盘缓存影响。
- 对 Hy-MT3 Q4_K_M 和 Q8_0 的 48 组比较中，Q8 的部分措辞和缩写保留更合适。两版都出现过分子分母颠倒。为避免类似错误，能明确识别的简单分数算式按顺序转写。无法可靠确定的片段保留人工复核提示。
- [开发术语短句测试](https://terryl.in/zh-cn/blog/voxcpm2-voice-cloning)使用普通话参考音。本项目用英文参考音重新比较 VoxCPM2、[Qwen3-TTS 0.6B Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base) 和 [Ming 3.0 TTS 0.5B](https://huggingface.co/inclusionAI/Ming-3.0-tts-0.5B)。Qwen 加普通话引导有助于音色稳定。Ming 保留了明显的外语口音。三位讲者的同句测试中，VoxCPM2 仅用英文参考音，比另加中文引导时更接近原始声纹。自动引导和额外换声均未引入最终流程。
- [OmniVoice](https://huggingface.co/k2-fsa/OmniVoice#license) 的代码和预训练权重授权不同。权重带非商业限制，未作为默认模型。没有实测 GSV-TTS-Lite、IndexTTS 等模型，不能据此排列质量。
- 对比了 [SenseVoice 系列的一个社区导出](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09) 与 Whisper 回听。Whisper 会把口述内容写回 `C++`、百分数和文件名等形式。先统一成读稿再比较，有助于减少混合术语的误报。两者都无法判定译文是否与原文等义。当前 CPU 配方另选 2024-07-17 导出，用 [原模型的 SentencePiece 词表](https://huggingface.co/FunAudioLLM/SenseVoiceSmall/tree/21d26ca904138df3c5b1f7585f6f0f47c457cc30) 按 [转换脚本](https://github.com/k2-fsa/sherpa-onnx/blob/v2.0.4/scripts/sense-voice/export-onnx.py#L99-L103) 导出 25,055 项，与锁定的 tokens.txt 逐字节相同。

## 运行时与分发

- [Apache-2.0](LICENSE) 适用于 LectureDub-ZH 自有源码。Windows 应用私有界面字体 [Inter](desktop/LectureDub/Fonts/Inter-OFL.txt) 按 SIL OFL 1.1 分发。源码发布包不打包第三方运行库、模型、成片字幕字体、输入素材、声纹或成片。模型卡、社区导出和加速库可能采用不同条款，请使用各自的来源链接核对。
- Linux 纯 CPU 安装改用 [PyTorch CPU wheel](https://download.pytorch.org/whl/cpu/) 和同版本 audio.cpp 的 `ubuntu-x64-cpu-portable` 包。动态库与 ggml 的指令集插件一同校验，运行时按本机指令集选择内核。配音权重、采样率、扩散步数与 GPU 安装相同。
- PyTorch、torchaudio、[CUDA](https://docs.nvidia.com/cuda/eula/index.html) 和 cuDNN 由项目单独安装。NVIDIA 组件受其许可约束。请勿直接分发本机虚拟环境、下载缓存或权重目录。
- 可选测试材料仅在显式运行 `scripts/sample.py --download` 时获取。默认取 [Harvard CS50P](https://cs50.harvard.edu/python/weeks/0/)，讲者 David J. Malan，见[课程许可](https://cs50.harvard.edu/python/license/)。`--only linear`、`--only scope`、`--only bayes` 分别取 MIT OpenCourseWare 的 Gilbert Strang 线性代数、Ana Bell Python 和 John Tsitsiklis 概率课程。课程页均标 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)，18.06 和 6.041SC 原始 MP4 标 3.0。参阅[各段出处及许可](examples/README.md)。测试仅作本地非商业研究，涉及裁切、分离、翻译、AI 中文配音和中英字幕改编。不得据此主张讲者本人录制、授权代言或同意其他用途。
- 软件许可与素材、声音和肖像的使用权限相互独立。公开成片前请确认相应授权并标明 AI 配音。
- 另用 [Wikimedia Sverige 的英文教程](https://commons.wikimedia.org/wiki/File:Create_a_Wikipedia_article_using_Visual_Editor.webm)检查不同讲者和操作停顿。署名 Josefine Hellroth Larsson / Wikimedia Sverige，原作 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)。未将测试视频随代码分发。
- Windows 版本随安装程序提供 .NET 10、LibVLCSharp、LibVLC、CPython 3.12 和许可文件。推理依赖通过资源包单独准备。使用 PyTorch 与 torchaudio 2.8.0 的 cu128 构建，语音和翻译进程共享其 CUDA 运行库文件。`llama-cpp-python` 0.3.38 仅提供 Python 绑定，配套的 [llama.cpp b12651](https://github.com/ggml-org/llama.cpp/releases/tag/b12651) 提供 CPU 自动分派和 CUDA 动态库。见 [Windows 说明](desktop/README.md)。
- 在 Linux 上，`lecturedub_zh/mt_backend.py` 保留支持本机 AVX2 的 llama.cpp 主库，从另一个固定 wheel 仅通过 ggml API 注册 CUDA 后端。未把有额外 CPU 指令要求的另一整套 Python 库放进导入路径。本次搭配通过实测。更换 llama.cpp 或 ggml 单个组件不保证接口兼容，请按锁文件成套安装。
- WSL 环境默认放在项目目录，Windows 程序和模型分别安装在 `%LOCALAPPDATA%\Programs\LectureDub-ZH` 和 `%LOCALAPPDATA%\LectureDub-ZH\Runtime`。上面的许可说明用于识别来源，使用者应按实际版本和用途核对相应条款。
