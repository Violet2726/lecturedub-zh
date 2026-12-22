"""Offline post-installation checks. A separate invocation, never part of the controller."""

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
