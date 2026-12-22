# 模型来源与选型

LocalDub 的推理只读取本机文件。以下链接便于核对项目、权重和许可。实际下载地址、镜像、固定版本、字节数和 SHA-256 见 [assets.lock.json](assets.lock.json)。软件、权重和样例有各自条款，发布或商业使用前应分别核对。源码压缩包不含第三方权重和运行库。

| 用途 | 来源 | 采用方式 |
| --- | --- | --- |
| 工作流评估 | [pyVideoTrans 4.21 源码](https://github.com/jianchang512/pyvideotrans/tree/02f20dc70299b41b946b099c6324d42672d14ddc) | 先审阅命令行、缓存和提供方实现。没有安装或实测整套软件。独立调度便于逐进程收回显存，避免常驻翻译服务和运行时补下载。 |
| 分离人声 | [HTDemucs 权重](https://huggingface.co/adefossez/HTDemucs)、[Demucs](https://github.com/facebookresearch/demucs) | 用本地 safetensors。保留其余声部分轨作背景，长音轨按块存盘。 |
| 英文转录 | [NVIDIA Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3)、[INT8 导出](https://modelscope.cn/models/baoguoqiang/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8) | NVIDIA 模型卡标为 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。使用社区导出，另在本机转换编码器以启用 GPU。保留 token 时间和长度，不依赖完整 NeMo 环境。 |
| 翻译 | [腾讯 Hy-MT3 1.8B GGUF](https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF)、[llama.cpp](https://github.com/ggml-org/llama.cpp) | 选择 Q4_K_M，在本地加载。按模型卡格式提示术语和风格。为长句先做分句译文，再用标点和相似度把连贯的整句译文分配到原时间段。缺失标记、次序异常、内容不完整时改用分句版本。 |
| 克隆配音 | [Qwen3-TTS 12Hz 0.6B Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base)、[faster-qwen3-tts 0.5.4](https://pypi.org/project/faster-qwen3-tts/0.5.4/) | Base 支持参考音色。单句生成，缩小声码器每个解码窗口。已在目标 GPU 运行，无需再拉取备选 GSV-TTS-Lite。未对 GSV 做性能比较。 |
| 回听 | [ASLP-lab/WSYue-ASR 的 SenseVoice Small 变体](https://huggingface.co/ASLP-lab/WSYue-ASR/tree/main/sensevoice_small_yue)、[实际 INT8 导出及说明](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09) | 使用 2025-09-09 的 sherpa 多语言导出，指定普通话模式。在配音进程退出后独立转录中文。比较拼音和拉丁字母，辅助决定是否重读。它无法验证语义，也可能把同音字当成正确。 |
| 语音运行库 | [sherpa-onnx v2.0.4](https://github.com/k2-fsa/sherpa-onnx/releases/tag/v2.0.4)、[ONNX Runtime CUDA 文档](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html) | 只给相应子进程加载 CUDA 12 / cuDNN 9 构建。与 CPU 版保持同一 ORT 接口版本。 |
| 合成 | [FFmpeg](https://ffmpeg.org/ffmpeg-filters.html#rubberband)、[FFmpeg-Builds 构建](https://github.com/FFmpeg-Builds/FFmpeg-Builds) | 使用带 Rubber Band 的本地构建，调速时保持音高。FFmpeg 构建的许可文件在 `.tools/LICENSE.txt`。 |
| 可选验收 | [sherpa-onnx 说话人模型发布页](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models)、[3D-Speaker](https://github.com/modelscope/3D-Speaker) | 使用 CAM++ 中英双语声纹，比较原片与成片对应片段。只做相对参考，不判断身份，不把余弦值换成相似度百分比。 |

## 转换和后端隔离

- `scripts/prepare_speech.py` 只接受清单中 SHA-256 一致的两个模型，用 ONNX 读取常量，将量化值减去零点再乘以缩放因子。约 294 个 Parakeet 矩阵乘法或卷积权重和 279 个回听模型矩阵权重被改成半精度常量。仅这些计算改用 FP16，原有归一化与残差路径保留精度。原 INT8 权重仍在。这个过程无法恢复之前量化损失的细节。
- 再生成的两套计算图及数据共约 1.73 GB。用临时目录写入并校验，安装中断可重试。`localdub/speech_backend.py` 固定了转换产物与语音运行库的长度和哈希。运行时不做转换。
- `localdub/mt_backend.py` 保留支持本机 AVX2 的 llama.cpp 主库，从另一个固定 wheel 仅通过 ggml API 注册 CUDA 后端。未把有额外 CPU 指令要求的另一整套 Python 库放进导入路径。本次搭配通过实测。更换 llama.cpp 或 ggml 单个组件不保证接口兼容，请按锁文件成套安装。
- 语音和翻译加速可独立跳过。GPU 模式出现库或设备错误时，默认先等待原进程退出，再新开 CPU 进程继续。模型、输入、字幕本身的错误会直接提示。HTDemucs 和配音在当前实现中需要 CUDA。
- 以上工作均限制在项目目录内，无需修改系统驱动、全局 CUDA 或系统 Python。样例的来源、署名、变更和同许可说明见 [样例说明](examples/README.md)。
