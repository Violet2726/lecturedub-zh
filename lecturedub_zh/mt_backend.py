"""Register GGML backends separately from the Python bindings.

The Windows release dispatches among CPU variants at runtime. Linux loads
the CUDA plugin separately to keep its AVX2-compatible CPU library.
"""

from __future__ import annotations

import ctypes as ct
import os
from pathlib import Path

from .common import ROOT, DubError

CUDA_PLUGIN = ROOT / ".tools/llama-gpu/llama_cpp/lib/libggml-cuda.so"
CUDA_LIBS = ROOT / ".tools/mt-libs/nvidia/cu13/lib"
_handles = None


def present():
    if os.name == "nt":
        return (ROOT / "packages/llama_cpp/lib/ggml-cuda.dll").is_file()
    return CUDA_PLUGIN.is_file() and all(
        (CUDA_LIBS / name).is_file()
        for name in ("libcublas.so.13", "libcublasLt.so.13", "libcudart.so.13")
    )


def load_windows_backends():
    global _handles
    if _handles is not None:
        return
    lib = ROOT / "packages/llama_cpp/lib"
    directory = os.add_dll_directory(str(lib))
    try:
        ggml = ct.CDLL(str(lib / "ggml.dll"))
        ggml.ggml_backend_load_all_from_path.argtypes = [ct.c_char_p]
        ggml.ggml_backend_load_all_from_path.restype = None
        ggml.ggml_backend_load_all_from_path(bytes(lib))
        _handles = (ggml, directory)
    finally:
        if _handles is None:
            directory.close()


def register_cuda():
    global _handles
    if _handles is not None:
        return
    import llama_cpp

    if not present():
        raise DubError("翻译用 GPU 库未安装，可使用 --mt-device cpu。")
    ggml = ct.CDLL(str(Path(llama_cpp.__file__).parent / "lib/libggml.so"))
    cuda = ct.CDLL(str(CUDA_PLUGIN))
    cuda.ggml_backend_cuda_reg.argtypes = []
    cuda.ggml_backend_cuda_reg.restype = ct.c_void_p
    backend = cuda.ggml_backend_cuda_reg()
    if not backend:
        raise RuntimeError("未检测到可用的 ggml CUDA 设备。")
    ggml.ggml_backend_register.argtypes = [ct.c_void_p]
    ggml.ggml_backend_register.restype = None
    ggml.ggml_backend_register(backend)
    _handles = (ggml, cuda)


class Translator:
    """Generate and compare translations in one context with the same weights."""

    def __init__(self):
        cuda = os.environ.get("LECTUREDUB_ZH_MT_DEVICE") == "cuda"
        if cuda:
            from .gpu import load_cuda

            load_cuda()
        if os.name == "nt":
            load_windows_backends()
        from llama_cpp import Llama, llama_supports_gpu_offload
        from llama_cpp.llama_chat_format import Jinja2ChatFormatter

        from .common import THREADS, MODELS
        from .offline import checked_model

        if cuda:
            register_cuda()
            if not llama_supports_gpu_offload():
                raise RuntimeError("当前 llama.cpp 无法使用 CUDA。")

        self.model = model = Llama(
            model_path=str(checked_model(MODELS / "mt" / "Hy-MT3-1.8B-Q8_0.gguf")),
            n_ctx=2048,
            n_batch=192,
            n_threads=2 if cuda else THREADS,
            n_threads_batch=THREADS,
            n_gpu_layers=-1 if cuda else 0,
            seed=42,
            use_mmap=True,
            verbose=False,
        )
        formatter = Jinja2ChatFormatter(
            template=model.metadata["tokenizer.chat_template"],
            bos_token=model.detokenize([model.token_bos()], special=True).decode(),
            eos_token=model.detokenize([model.token_eos()], special=True).decode(),
        )
        # Recognize chat control tokens only in the trusted template. A lecture
        # can quite legitimately contain the model's own assistant delimiter.
        marker = "__LECTURE_BODY__"
        template = formatter(messages=[dict(role="user", content=marker)]).prompt
        before, after = template.split(marker)
        self.before = model.tokenize(before.encode(), add_bos=False, special=True)
        self.after = model.tokenize(after.encode(), add_bos=False, special=True)
        self.calls = self.scored = 0
        self._evaluated = []

    def _tokens(self, text):
        return self.model.tokenize(text.encode(), add_bos=False, special=False)

    def _prompt(self, body):
        return self.before + self._tokens(body) + self.after

    def generate(self, body, limit, *, temperature=0.12, penalty=1.04, seed=43):
        prompt = self._prompt(body)
        if len(prompt) >= self.model.n_ctx():
            raise DubError("文本和术语超过翻译上下文，请拆开较长的英文字幕。")
        self.calls += 1
        self._evaluated = []
        self.model.reset()
        output = self.model.create_completion(
            prompt=prompt,
            temperature=temperature,
            top_k=20,
            top_p=0.6,
            repeat_penalty=penalty,
            seed=seed,
            max_tokens=limit,
            stop=["<｜hy_place▁holder▁no▁2｜>"],
        )["choices"][0]
        return output["text"].strip() if output["finish_reason"] == "stop" else ""

    def source_loss(self, english, chinese, *, predict_chinese=False):
        """Mean surprisal of fixed reference tokens conditioned on the other language.

        Teacher forcing costs one prefill, without generating a back-translation.
        Use the pinned binding's batch to request logits only for target positions.
        Never keep a full context × vocabulary array for long passages.
        """
        import numpy as np

        model = self.model
        language, context, reference = (
            ("简体中文", english, chinese) if predict_chinese else ("英文", chinese, english)
        )
        prompt = self._prompt(
            f"将以下文本翻译为{language}，注意只需要输出翻译后的结果，不要额外解释：\n\n" + context
        )
        tokens = self._tokens(reference)
        if len(prompt) + len(tokens) > model.n_ctx():
            raise DubError("原句与译文超过复核上下文，请拆分英文字幕。")
        self.scored += 1
        # Reuse only exact prompt tokens from a successful score in this
        # context. Never reuse target tokens, including the EOS prediction.
        shared = 0
        for a, b in zip(self._evaluated, prompt[:-1]):
            if a != b:
                break
            shared += 1
        self._evaluated = []
        try:
            if shared and model._ctx.kv_cache_seq_rm(-1, shared, -1):
                model.n_tokens = shared
            else:
                shared = 0
                model.reset()
            model.eval(prompt[shared:-1])
            inputs = prompt[-1:] + tokens
            target = tokens + [model.token_eos()]
            loss = 0.0
            width = min(model.n_batch, 64)
            for i in range(0, len(inputs), width):
                chunk = inputs[i : i + width]
                model._batch.set_batch(chunk, len(prompt) - 1 + i, logits_all=True)
                model._ctx.decode(model._batch)
                logits = np.ctypeslib.as_array(
                    model._ctx.get_logits(), shape=(len(chunk), model.n_vocab())
                )
                actual = logits[np.arange(len(chunk)), target[i : i + width]]
                peak = logits.max(axis=1)
                values = peak - actual + np.log(np.exp(logits - peak[:, None]).sum(axis=1))
                if not np.isfinite(values).all():
                    raise DubError("翻译复核返回了非有限分数。", kind="inference")
                loss += float(values.sum(dtype="float64"))
            self._evaluated = prompt[:-1]
            return loss / len(target)
        except BaseException:
            model.reset()
            raise
