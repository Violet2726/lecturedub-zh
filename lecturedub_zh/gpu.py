"""Device-wide WSL-compatible NVML samples without creating a CUDA context."""

import ctypes as ct
import os


_cuda = []


def engine_device():
    """The Linux installer pins Torch and audio.cpp together. Never probe CUDA in the controller."""
    if os.name != "nt":
        from importlib.metadata import PackageNotFoundError, version

        try:
            if version("torch").endswith("+cpu"):
                return "cpu"
        except PackageNotFoundError:
            # Allow import, editing and preview in a development environment.
            pass
    return "cuda"


def load_cuda():
    """Share the pinned Windows Torch CUDA libraries without importing Torch."""
    if os.name != "nt" or _cuda:
        return
    from .common import ROOT, DubError

    folder = ROOT / "packages/torch/lib"
    directory = None
    try:
        directory = os.add_dll_directory(str(folder))
        libraries = [
            ct.CDLL(str(folder / name))
            for name in ("cudart64_12.dll", "cublasLt64_12.dll", "cublas64_12.dll")
        ]
        _cuda.extend([directory, *libraries])
    except OSError as exc:
        raise DubError(f"无法加载本地 CUDA 库，请检查引擎资源。{exc}", kind="device") from exc
    finally:
        if directory is not None and not _cuda:
            directory.close()


class Memory(ct.Structure):
    _fields_ = [(name, ct.c_ulonglong) for name in ("total", "free", "used")]


class Gpu:
    def __init__(self, device="cuda"):
        self.lib = None
        self.name = "无 NVML 数据"
        self.handle = ct.c_void_p()
        if device == "cpu":
            self.name = "CPU"
            return
        try:
            lib = ct.CDLL("nvml.dll" if os.name == "nt" else "libnvidia-ml.so.1")
            if lib.nvmlInit_v2():
                return
            self.lib = lib
            if lib.nvmlDeviceGetHandleByIndex_v2(0, ct.byref(self.handle)):
                self.close()
                return
            name = ct.create_string_buffer(128)
            if not lib.nvmlDeviceGetName(self.handle, name, 128):
                self.name = name.value.decode("utf-8", "replace")
        except (OSError, AttributeError):
            self.close()

    def free(self):
        if self.lib:
            m = Memory()
            if not self.lib.nvmlDeviceGetMemoryInfo(self.handle, ct.byref(m)):
                return int(m.free // 2**20)
        return None

    def utilization(self):
        if self.lib and hasattr(self.lib, "nvmlDeviceGetUtilizationRates"):
            rates = (ct.c_uint * 2)()
            if not self.lib.nvmlDeviceGetUtilizationRates(self.handle, ct.byref(rates)):
                return int(rates[0])
        return None

    def temperature(self):
        value = ct.c_uint()
        if self.lib and hasattr(self.lib, "nvmlDeviceGetTemperature"):
            if not self.lib.nvmlDeviceGetTemperature(self.handle, 0, ct.byref(value)):
                return value.value
        return None

    def used(self):
        if self.lib:
            m = Memory()
            if not self.lib.nvmlDeviceGetMemoryInfo(self.handle, ct.byref(m)):
                return round(m.used / 2**20, 1)
        return None

    def close(self):
        if self.lib:
            self.lib.nvmlShutdown()
            self.lib = None
