"""Offline post-installation checks. A separate invocation, never part of the controller."""

from . import mt_backend
from .common import TOOLS, DubError, command, sha
from .captions import Face
from .gpu import Gpu
from .offline import deny_ip, local_environment


def main():
    local_environment()
    deny_ip()
    print("离线保护已通过自检。")
    version = command([TOOLS / "ffmpeg", "-version"]).decode().splitlines()[0]
    print(version)
    command([TOOLS / "ffprobe", "-version"])
    from .voxcpm import LIBRARY

    if sha(LIBRARY) != "0a583920df313f703ed151563f2a7f24559aef27e61698eabd34fb18514a7326":
        raise SystemExit("audio.cpp 运行库校验失败。请运行 ./install.sh 恢复。")
    print("audio.cpp CUDA 运行库校验通过。")
    filters = command([TOOLS / "ffmpeg", "-hide_banner", "-filters"])
    if b" atempo " not in filters:
        raise SystemExit("FFmpeg 缺少 atempo 滤镜。")
    if b" ass " not in filters:
        raise SystemExit("FFmpeg 缺少双语字幕所需的 libass。请恢复项目内的 FFmpeg。")
    try:
        print("双语字幕字体", Face("zh").family, "/", Face("en").family)
    except DubError as exc:
        raise SystemExit(f"双语字幕暂不可用。{exc}") from exc
    print("翻译加速库", "已安装" if mt_backend.present() else "未安装，使用 CPU")
    import ctranslate2

    if "int8_float16" not in ctranslate2.get_supported_compute_types("cuda"):
        raise SystemExit("CTranslate2 无法使用 CUDA INT8。")
    print("Whisper large-v2 支持 CUDA INT8。")
    import torch

    if not torch.cuda.is_available():
        raise SystemExit("当前 PyTorch 无法使用 CUDA，请检查 WSL 中的 nvidia-smi。")
    gpu = Gpu()
    try:
        print(gpu.name, " | 整卡占用 MiB", gpu.used())
    finally:
        gpu.close()
    print("PyTorch", torch.__version__, "CUDA", torch.version.cuda)
    print("安装检查通过。运行 ./dub 输入视频.mp4")


if __name__ == "__main__":
    main()
