"""Offline post-installation checks. A separate invocation, never part of the controller."""

from . import mt_backend
from .common import TOOLS, DubError, command, sha
from .captions import Face
from .gpu import Gpu, engine_device
from .offline import deny_ip, local_environment


def main():
    local_environment()
    deny_ip()
    print("离线保护已通过自检。")
    version = command([TOOLS / "ffmpeg", "-version"]).decode().splitlines()[0]
    print(version)
    command([TOOLS / "ffprobe", "-version"])
    from .voxcpm import library_path, load_runtime

    device = engine_device()
    if device == "cpu":
        from .speech_backend import sensevoice

        try:
            load_runtime(device)
            sensevoice()
            print("SenseVoiceSmall CPU 回听模型校验和加载通过。")
        except DubError as exc:
            raise SystemExit(str(exc)) from exc
    elif (
        sha(library_path(device))
        != "0a583920df313f703ed151563f2a7f24559aef27e61698eabd34fb18514a7326"
    ):
        raise SystemExit("audio.cpp 运行库校验失败。请运行 ./install.sh 恢复。")
    print(f"audio.cpp {device.upper()} 运行库校验通过。")
    filters = command([TOOLS / "ffmpeg", "-hide_banner", "-filters"])
    if b" atempo " not in filters:
        raise SystemExit("FFmpeg 缺少 atempo 滤镜。")
    if b" ass " not in filters:
        raise SystemExit("FFmpeg 缺少双语字幕所需的 libass。请恢复项目内的 FFmpeg。")
    try:
        from rjieba import tokenize

        if not tokenize("双语字幕"):
            raise DubError("分词组件未返回词界。")
        print("双语字幕字体", Face("zh").family, "/", Face("en").family)
    except (DubError, ImportError) as exc:
        raise SystemExit(f"双语字幕暂不可用。{exc}") from exc
    print("翻译后端", "CUDA" if device == "cuda" and mt_backend.present() else "CPU")
    import ctranslate2
    import torch

    compute = "int8" if device == "cpu" else "int8_float16"
    if compute not in ctranslate2.get_supported_compute_types(device):
        raise SystemExit(f"CTranslate2 无法使用 {device.upper()} INT8。")
    print(f"Whisper large-v2 支持 {device.upper()} INT8。")
    if device == "cuda":
        if not torch.cuda.is_available():
            raise SystemExit("当前 PyTorch 无法使用 CUDA，请检查 WSL 中的 nvidia-smi。")
        gpu = Gpu()
        try:
            print(gpu.name, " | 整卡占用 MiB", gpu.used())
        finally:
            gpu.close()
    print("PyTorch", torch.__version__, "CPU" if device == "cpu" else f"CUDA {torch.version.cuda}")
    print("安装检查通过。运行 ./dub 输入视频.mp4")


if __name__ == "__main__":
    main()
