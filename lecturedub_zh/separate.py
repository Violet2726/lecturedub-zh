"""Source audio extraction and bounded-memory Demucs separation."""

from __future__ import annotations

from contextlib import ExitStack

from .common import (
    MODELS,
    Job,
    DubError,
    atomic,
    checked_audio,
    cuda_stats,
    digest,
    ff,
    progress,
    read,
    record,
    valid,
    write,
)
from .offline import checked_model

RATE = 44100
BLOCK = 45 * RATE
PAD = 2 * RATE


def timing_filters(job):
    offset = job.info["offset"]
    chain = ["aresample=44100"]
    if offset < 0:
        chain.append(f"atrim=start={-offset / 1000:.3f}")
    chain.append("asetpts=PTS-STARTPTS")
    if offset > 0:
        chain.append(f"adelay={offset}:all=1")
    chain += ["apad", f"atrim=end={job.duration / 1000:.3f}"]
    return ",".join(chain)


def extract(job: Job):
    src = job.cache / "source.flac"
    tag = job.cache / "extract.json"
    key = digest("extract-v3", job.cfg["sha256"], job.info["audio"], timing_filters(job))
    old = read(tag, {})
    if old.get("key") == key and valid(src, old.get("source")):
        return dict(summary="已复用原音轨", cached=True)
    with atomic(src) as tmp:
        ff(
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            job.source,
            "-map",
            f"0:{job.info['audio']}",
            "-af",
            timing_filters(job),
            "-ac",
            "2",
            "-ar",
            RATE,
            "-sample_fmt",
            "s16",
            "-map_metadata",
            "-1",
            "-c:a",
            "flac",
            "-compression_level",
            "2",
            tmp,
        )
    write(tag, {"key": key, "source": record(src)})
    return dict(summary="44.1 kHz 双声道", cached=False)


def _split(model, clip, device):
    import torch
    from demucs.apply import apply_model

    x = torch.from_numpy(clip.T.copy())
    ref = x.mean(0)
    std, avg = ref.std(), ref.mean()
    if std < 1e-6:
        return clip.mean(axis=1), clip
    x = (x - avg) / std
    with torch.inference_mode():
        # Keep only a single trained-length window on the inference device.
        stems = (
            apply_model(
                model, x[None], shifts=0, overlap=0.25, device=device, num_workers=0, split=True
            )[0]
            * std
        )
        idx = model.sources.index("vocals")
        voice = stems[idx].mean(0)
        rest = stems.sum(0) - stems[idx] + avg
    return voice.numpy(), rest.T.numpy()


def _blocks(job, source, key):
    import soundfile as sf

    device = job.cfg.get("engine_device", "cuda")
    path = job.cache_dir("stems")
    chunks, new = {}, 0
    model = None
    with sf.SoundFile(source) as src:
        total = (len(src) + BLOCK - 1) // BLOCK
        for n, start in enumerate(range(0, len(src), BLOCK)):
            end = min(len(src), start + BLOCK)
            a, b = max(0, start - PAD), min(len(src), end + PAD)
            stem = path / f"{n:05d}.flac"
            tag = stem.with_suffix(".json")
            old = read(tag, {})
            block_key = digest(key, start, end, a, b)
            if old.get("key") != block_key or not valid(stem, old.get("data")):
                if model is None:
                    import torch
                    from demucs.hf import load_safetensors_model

                    if device == "cuda" and not torch.cuda.is_available():
                        raise DubError(
                            "当前环境未检测到 CUDA，请检查驱动和 nvidia-smi。", kind="device"
                        )
                    weights = checked_model(MODELS / "sep" / "955717e8.safetensors")
                    model = load_safetensors_model(weights).eval()
                    if device == "cuda":
                        torch.backends.cuda.matmul.allow_tf32 = True
                import numpy as np

                src.seek(a)
                voice, music = _split(
                    model, src.read(b - a, dtype="float32", always_2d=True), device
                )
                data = np.column_stack([voice[start - a : end - a], music[start - a : end - a]])
                if not np.isfinite(data).all():
                    raise DubError(f"分离块 {n + 1} 出现无效值。")
                # Independent channels: mono voice and stereo backing.
                with atomic(stem) as tmp:
                    sf.write(tmp, data, RATE, subtype="PCM_16")
                old = {"key": block_key, "data": record(stem)}
                write(tag, old)
                new += 1
            chunks[stem] = old["data"]
            progress("分离块", n + 1, total)
    return chunks, new, cuda_stats() if model is not None and device == "cuda" else {}


_FFT = 2048


def _backing(audio):
    """Suppress quiet, centred speech residue without ducking the whole soundtrack.

    Apply the same correction to L and R. Where the estimated vocal dominates
    the mid signal by 24 dB in one time-frequency bin, attenuate the latter
    by about 5 dB. Smooth across neighbours and always leave a gain floor.
    """
    import numpy as np
    from scipy.ndimage import uniform_filter
    from scipy.signal import istft, stft

    if len(audio) < _FFT or not audio[:, 0].any():
        return audio[:, 1:]
    options = dict(fs=RATE, nperseg=_FFT, noverlap=3 * _FFT // 4)
    voice, left, right = audio.T.astype("float32") / 32768
    speech = abs(stft(voice, **options)[2]) ** 2
    mid = stft((left + right) / 2, **options)[2]
    mask = speech / (speech + (16 * abs(mid)) ** 2 + 1e-9)
    removed = istft(mid * (0.85 * uniform_filter(mask, 3)), **options)[1][: len(audio)]
    result = audio[:, 1:] - np.rint(removed[:, None] * 32768)
    return result.clip(-32768, 32767).astype("int16")


def _join(job, chunks):
    import soundfile as sf

    with ExitStack() as stack:
        vocal_path = stack.enter_context(atomic(job.voice))
        music_path = stack.enter_context(atomic(job.music))
        v = stack.enter_context(sf.SoundFile(vocal_path, "w", RATE, 1, subtype="PCM_16"))
        m = stack.enter_context(sf.SoundFile(music_path, "w", RATE, 2, subtype="PCM_16"))
        for path, expected in chunks.items():
            with sf.SoundFile(checked_audio(path, expected)) as block:
                # Align work blocks to the STFT hop. Discard the edges,
                # including the context for smoothing the spectral mask.
                step, pad = 128 * _FFT, 2 * _FFT
                for start in range(0, len(block), step):
                    a = max(0, start - pad)
                    block.seek(a)
                    audio = block.read(start - a + step + pad, dtype="int16")
                    keep = slice(start - a, start - a + step)
                    v.write(audio[keep, 0])
                    m.write(_backing(audio)[keep])


def separate(job: Job):
    src = job.cache / "source.flac"
    tag = job.cache / "separate.json"
    extraction = read(job.cache / "extract.json", {})
    key = digest("htdemucs-955717e8-v2", extraction, job.cfg["no_separate"], BLOCK, PAD)
    if not job.cfg["no_separate"] and job.cfg.get("engine_device") == "cpu":
        key = digest(key, "cpu")
    assembly = key if job.cfg["no_separate"] else digest(key, "mid-mask-v1")
    files = {"voice": job.voice, "speech16": job.asr_wav}
    if not job.cfg["no_separate"]:
        files["background"] = job.music
    old = read(tag, {})
    if old.get("key") == assembly and all(valid(p, old.get(k)) for k, p in files.items()):
        return dict(summary="已复用分离结果", cached=True)
    checked_audio(src, extraction.get("source"))
    stats = {}
    if job.cfg["no_separate"]:
        with atomic(job.voice) as tmp:
            ff("-i", src, "-ac", "1", "-ar", RATE, "-c:a", "pcm_s16le", tmp)
        summary = "干声模式，不混入原声"
    else:
        chunks, count, stats = _blocks(job, src, key)
        _join(job, chunks)
        summary = f"新分离 {count}/{len(chunks)} 块"
        stats.update(total=len(chunks), generated=count)
    with atomic(job.asr_wav) as tmp:
        ff("-i", job.voice, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", tmp)
    write(tag, {"key": assembly, **{k: record(p) for k, p in files.items()}})
    return dict(summary=summary, cached=False, **stats)
