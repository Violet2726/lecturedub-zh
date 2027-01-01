"""Offline VoxCPM2 synthesis through the pinned audio.cpp 0.9.9 C ABI."""

from __future__ import annotations

import ctypes as ct
import os
import signal
import sys
from contextlib import ExitStack
from pathlib import Path

from .common import AUDIO_THREADS, ROOT, MODELS, SR, DubError

CPU_TREE = "82ff63fa22b0640d838e9eb66e574efc1be6f160ff5ae45ad16c9246fc2252b5"


def library_path(device):
    folder = ROOT / ".tools" / ("audio-cpu" if device == "cpu" else "audio")
    return folder / ("audiocpp.dll" if os.name == "nt" else "libaudiocpp.so")


MODEL = MODELS / "voxcpm2/voxcpm2-q8_0.gguf"
ABI = 0x0700
_P = ct.c_void_p
_S = ct.c_char_p
_I = ct.c_int
_F = ct.POINTER(ct.c_float)
_REF = ct.byref
_OUT = ct.POINTER(_P)


@ct.CFUNCTYPE(None, _I, _S, _P)
def _log(level, text, _):
    # Keep warnings and errors. Repeated CUDA graph warmup messages hide progress.
    if level in (3, 4) and text:
        print(text.decode("utf-8", "replace").rstrip(), file=sys.stderr)


class _ModelConfig(ct.Structure):
    _fields_ = [("family", _S), ("config", _S), ("weight", _S), ("spec", _S)]


class _Backend(ct.Structure):
    _fields_ = [("backend", _S), ("device", _I), ("threads", _I)]


def load_runtime(device):
    """Check the installed C ABI without loading a model or creating a session."""
    from .gpu import load_cuda
    from .offline import tree_hash

    path = library_path(device)
    if device == "cpu":
        # Portable ggml discovers plugins beside the library. Pin the whole directory.
        if not path.is_file() or tree_hash(path.parent) != CPU_TREE:
            raise DubError(
                "audio.cpp CPU 运行库校验失败，请运行 ./install.sh --cpu。", kind="dependency"
            )
    else:
        load_cuda()
    try:
        lib = ct.CDLL(str(path))
        lib.audiocpp_abi_version.argtypes = []
        lib.audiocpp_abi_version.restype = ct.c_uint32
        if lib.audiocpp_abi_version() != ABI:
            raise DubError("audio.cpp 接口版本不符，请重新运行安装器。", kind="dependency")
    except (AttributeError, OSError) as exc:
        raise DubError(
            f"无法加载 audio.cpp {device.upper()} 运行库。{exc}", kind="dependency"
        ) from exc
    return lib


def _library(device):
    """Bind only symbols present in the headers of the pinned build."""
    from .offline import checked_model

    checked_model(MODEL)
    lib = load_runtime(device)

    def bind(name, restype, *types):
        fn = getattr(lib, "audiocpp_" + name)
        fn.argtypes = types
        fn.restype = restype
        return fn

    bind("log_set", None, _P, _P)
    error = bind("last_error", _S)

    def checked(code, fn, args):
        if code:
            detail = (error() or b"").decode("utf-8", "replace")
            raise DubError(f"audio.cpp {fn.__name__} 失败 ({code}) {detail}")
        return code

    signatures = {
        "registry_create": (_S, _OUT),
        "model_load": (_P, _S, ct.POINTER(_ModelConfig), _P, _OUT),
        "options_set": (_P, _S, _S),
        "session_create": (_P, _S, _S, ct.POINTER(_Backend), _P, _OUT),
        "session_backend": (_P, ct.POINTER(_S), ct.POINTER(_I), ct.POINTER(_S), ct.POINTER(_S)),
        "request_set_text": (_P, _S, _S),
        "request_set_voice_audio": (_P, _F, ct.c_size_t, _I, _I),
        "request_set_option": (_P, _S, _S),
        "session_run": (_P, _P, _OUT),
        "result_audio": (
            _P,
            ct.POINTER(_F),
            ct.POINTER(ct.c_size_t),
            ct.POINTER(_I),
            ct.POINTER(_I),
        ),
    }
    for name, signature in signatures.items():
        bind(name, _I, *signature).errcheck = checked
    for name in ("request", "options"):
        bind(name + "_create", _P)
    for name in ("options", "registry", "model", "session", "request", "result"):
        bind(name + "_free", None, _P)
    return lib


class VoxCPM:
    """Keep the English reference and decoder fixed for the whole batch."""

    def __init__(self, path: Path, device="cuda"):
        import numpy as np
        import soundfile as sf

        audio, self.rate = sf.read(path, dtype="float32")
        if (
            self.rate != 16000
            or audio.ndim != 1
            or not 0.6 <= audio.size / self.rate <= 10.4
            or not np.isfinite(audio).all()
        ):
            raise DubError("参考录音必须为 0.6–10 秒的 16 kHz 单声道人声。")
        self.voice = np.ascontiguousarray(audio)
        self.device = device
        self.lib = _library(device)
        self.session = _P()
        self.stack = ExitStack()
        self.cancelled = False

    def _cancel(self, *_):
        self.cancelled = True

    def __enter__(self):
        lib = self.lib
        registry, model = _P(), _P()
        try:
            # A KeyboardInterrupt raised inside a ctypes logging callback is discarded
            # by Python. Remember the signal and raise at the next safe boundary.
            previous = signal.signal(signal.SIGINT, self._cancel)
            self.stack.callback(signal.signal, signal.SIGINT, previous)
            lib.audiocpp_log_set(_log, None)
            self.stack.callback(lib.audiocpp_log_set, None, None)
            lib.audiocpp_registry_create(None, _REF(registry))
            self.stack.callback(lib.audiocpp_registry_free, registry)
            cfg = _ModelConfig(b"voxcpm2", None, None, None)
            lib.audiocpp_model_load(registry, bytes(MODEL), _REF(cfg), None, _REF(model))
            self.stack.callback(lib.audiocpp_model_free, model)
            backend = _Backend(self.device.encode(), 0, AUDIO_THREADS)
            opts = lib.audiocpp_options_create()
            if not opts:
                raise DubError("无法分配 audio.cpp 会话参数。")
            try:
                # The pinned GGUF encodes four frames per patch with strides
                # 2×5×8×8. The reference is fixed for the lifetime of a session.
                patch = 4 * 2 * 5 * 8 * 8
                capacity = (self.voice.size + patch - 1) // patch * patch
                lib.audiocpp_options_set(
                    opts, b"voxcpm2.audiovae_encoder_sample_capacity", str(capacity).encode()
                )
                # 40 ms per frame. Above the threshold audio.cpp computes full
                # tiles plus 24 history frames, even for the last partial tile.
                # Decode ordinary CPU takes in one pass, keep the small VRAM cap.
                tile = b"192" if self.device == "cpu" else b"48"
                lib.audiocpp_options_set(opts, b"voxcpm2.audiovae_tile_frames", tile)
                lib.audiocpp_session_create(
                    model, b"tts", b"offline", _REF(backend), opts, _REF(self.session)
                )
            finally:
                lib.audiocpp_options_free(opts)
            self.stack.callback(lib.audiocpp_session_free, self.session)
            actual, name, description, device = _S(), _S(), _S(), _I()
            lib.audiocpp_session_backend(
                self.session, _REF(actual), _REF(device), _REF(name), _REF(description)
            )
            if actual.value != self.device.encode() or device.value != 0:
                raise DubError(f"配音未获得预期的 {self.device.upper()} 设备。", kind="device")
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *_):
        self.stack.close()

    def speak(self, text, seed, limit):
        import numpy as np

        if self.cancelled:
            raise KeyboardInterrupt
        lib = self.lib
        result = _P()
        with ExitStack() as stack:
            req = lib.audiocpp_request_create()
            if not req:
                raise DubError("无法创建配音请求。")
            stack.callback(lib.audiocpp_request_free, req)
            lib.audiocpp_request_set_text(req, text.encode(), None)
            lib.audiocpp_request_set_voice_audio(
                req, self.voice.ctypes.data_as(_F), self.voice.size, self.rate, 1
            )
            for name, value in (
                (b"seed", seed),
                (b"max_tokens", limit),
                (b"num_inference_steps", 10),
                (b"retry_badcase", "false"),
            ):
                lib.audiocpp_request_set_option(req, name, str(value).encode())
            lib.audiocpp_session_run(self.session, req, _REF(result))
            stack.callback(lib.audiocpp_result_free, result)
            if self.cancelled:
                raise KeyboardInterrupt
            buf, frames, rate, channels = _F(), ct.c_size_t(), _I(), _I()
            lib.audiocpp_result_audio(result, _REF(buf), _REF(frames), _REF(rate), _REF(channels))
            if (
                rate.value != SR
                or channels.value != 1
                or not buf
                or not 0 < frames.value <= SR * 45
            ):
                raise DubError("VoxCPM2 返回的音频格式或长度异常。")
            # Result storage belongs to audio.cpp. Copy before leaving the scope.
            return np.ctypeslib.as_array(buf, shape=(frames.value,)).copy()
