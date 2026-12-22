"""Offline post-installation checks. A separate invocation, never part of the controller."""

from . import speech_backend, mt_backend
from .common import TOOLS, command
from .gpu import Gpu
from .offline import deny_ip, local_environment


def main():
    local_environment()
    deny_ip()
    print("离线保护已通过自检。")
    version = command([TOOLS / "ffmpeg", "-version"]).decode().splitlines()[0]
    print(version)
    command([TOOLS / "ffprobe", "-version"])
    print(command(["sox", "--version"]).decode().strip())
    filters = command([TOOLS / "ffmpeg", "-hide_banner", "-filters"])
    if b"rubberband" not in filters:
        raise SystemExit("FFmpeg 缺少 rubberband 滤镜。")
    if speech_backend.GRAPHS.exists():
        if not speech_backend.present(full=True):
            raise SystemExit("语音 GPU 组件校验未通过，请重新执行 ./install.sh。")
        print("Parakeet、SenseVoice 混合精度图与 GPU 运行库校验通过。")
    else:
        print("未安装 GPU 语音组件，使用 CPU INT8。")
    print("翻译加速库", "已安装" if mt_backend.present() else "未安装，使用 CPU")
    import torch

    if not torch.cuda.is_available():
        raise SystemExit("当前 PyTorch 无法使用 CUDA，请检查 WSL 中的 nvidia-smi。")
    gpu = Gpu()
    print(gpu.name, " | 整卡占用 MiB", gpu.used())
    gpu.close()
    print("PyTorch", torch.__version__, "CUDA", torch.version.cuda)
    print("安装检查通过。运行 ./dub 输入视频.mp4")


if __name__ == "__main__":
    main()
