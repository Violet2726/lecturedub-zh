"""Device-wide WSL-compatible NVML samples without creating a CUDA context."""

import ctypes as ct


class Memory(ct.Structure):
    _fields_ = [(name, ct.c_ulonglong) for name in ("total", "free", "used")]


class Gpu:
    def __init__(self):
        self.lib = None
        self.name = "无 NVML 数据"
        self.handle = ct.c_void_p()
        try:
            lib = ct.CDLL("libnvidia-ml.so.1")
            if lib.nvmlInit_v2() or lib.nvmlDeviceGetHandleByIndex_v2(0, ct.byref(self.handle)):
                return
            self.lib = lib
            name = ct.create_string_buffer(128)
            if not lib.nvmlDeviceGetName(self.handle, name, 128):
                self.name = name.value.decode("utf-8", "replace")
        except (OSError, AttributeError):
            self.lib = None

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
