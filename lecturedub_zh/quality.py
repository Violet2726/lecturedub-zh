"""Independent Mandarin ASR for spot checks and conservative per-line re-generation."""

from __future__ import annotations

import re
import math
from .reference import median_pitch
from .language import spoken
from .notation import number

from .common import MIN_TEMPO, Job, digest, progress, read, write
from . import speech_backend as speech
from .synthesize import metadata, wav

VERSION = "whisper-v2-17a1b1d4-zh-3"


def _normal(text):
    return (
        re.sub(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?![A-Za-z0-9]|\.\d)", lambda m: number(m[0]), text)
        .replace("两", "二")
        .replace("〇", "零")
    )


def _critical(text, transcript):
    """One short substitution can reverse a result even with a small edit rate."""
    a, b = (_normal(s) for s in (text, transcript))
    flags = []
    negation = r"不|没|未|无需|并非|而非|禁止|不能|别把|勿"
    if len(re.findall(negation, a)) != len(re.findall(negation, b)):
        flags.append("回听否定词有差异")

    def identifiers(s):
        return [m.casefold() for m in re.findall("[A-Za-z]", s)]

    if identifiers(a) != identifiers(b) and re.search("[A-Za-z]", a):
        flags.append("回听英文或变量有差异")

    def quantities(s):
        return re.findall(r"[零一二三四五六七八九十百千万亿]+(?:点[零一二三四五六七八九]+)?", s)

    left, right = quantities(a), quantities(b)
    if left != right and (
        any(x != "一" for x in left + right) or re.search(r"(?:等于|大于|小于|分之|负)一", a + b)
    ):
        flags.append("回听数字有差异")

    def operators(value):
        value = re.sub(r"\s+", "", value)
        value = re.sub("([大小]于)或等于", r"\1等于", value)
        value = value.replace("二次方", "平方").replace("三次方", "立方")
        return re.findall(
            r"不等于|[大小]于等于|[大小]于|等于|乘以|除以|分之|平方|立方|"
            r"负(?=[零一二三四五六七八九十百千万亿a-zA-Z])|"
            r"(?<=[零一二三四五六七八九十a-zA-Z])[加减](?=[零一二三四五六七八九十a-zA-Z])",
            value,
        )

    if operators(a) != operators(b):
        flags.append("回听数学运算有差异")
    return flags


def _tokens(text):
    from pypinyin import lazy_pinyin

    # Compare Mandarin pronunciation, ignoring punctuation, tones, homophones
    # and spaces in English identifiers. The score is a diagnostic, not WER.
    text = _normal(text).lower()
    pieces = re.findall(r"[\u3400-\u9fff]+|[a-z]+|[0-9]+", text)
    numbers = str.maketrans("0123456789", "零一二三四五六七八九")
    seq = []
    for value in pieces:
        if value.isascii() and value.isalpha():
            seq.extend("@" + c for c in value)
        else:
            seq.extend(lazy_pinyin(value.translate(numbers)))
    return seq


def compare(text, transcript):
    from rapidfuzz.distance import Levenshtein

    # The recognizer may return the written form of a formula or a filename.
    # Keep the unmodified response for review and normalize only for scoring.
    heard = re.sub(r"大\s*[欧噢哦]\s*(?=[A-Za-z])", "大 O ", transcript)
    heard = re.sub(r"(?i)python(?=[a-z]+\.py)", "python ", heard)
    heard = spoken(re.sub("(?i)pytorch", "PyTorch", heard))
    ref, hyp = _tokens(text), _tokens(heard)
    edits = Levenshtein.distance(ref, hyp)
    error = edits / max(1, len(ref))
    critical = _critical(text, heard)
    if "的幂" in text and not re.search("幂|次方", transcript):
        critical.append("回听未确认幂运算的读音")
    if any(sign in transcript and sign not in text for sign in ("µ", "μ")):
        critical.append("回听出现额外的数学符号")
    return {
        "critical": critical,
        "transcript": transcript,
        "edits": edits,
        "units": len(ref),
        "error": round(error, 4),
        "suspect": not hyp or bool(critical) or (edits >= 2 and error > 0.095) or error > 0.33,
    }


def transcribe(recognizer, audio):
    """Never reveal the expected phrase to the quality recognizer."""
    import numpy as np

    chunks, _ = recognizer.transcribe(
        np.pad(audio, (2560, 3200)),
        language="zh",
        beam_size=3,
        temperature=0,
        vad_filter=False,
        initial_prompt="以下是简体中文讲解。",
        condition_on_previous_text=False,
    )
    return "".join(chunk.text for chunk in chunks).strip()


def _listen(recognizer, path, text):
    import soundfile as sf
    from scipy.signal import resample_poly

    x, sr = sf.read(path, dtype="float32")
    x = resample_poly(x, 16000, sr).astype("float32")
    return {**compare(text, transcribe(recognizer, x)), "pitch_hz": median_pitch(x, 16000)}


def _assess(job, rows):
    folder = job.cache_dir("listen")
    recognizer = None
    fresh = 0
    ref_pitch = None
    if job.reference.exists():
        import soundfile as sf

        ref_pitch = median_pitch(*sf.read(job.reference, dtype="float32"))
    for i, item in enumerate(rows, 1):
        info = metadata(job, item)
        key = digest(VERSION, info["audio"], item["spoken"], speech.device())
        path = folder / (key + ".json")
        result = read(path, {})
        # A prior automatic CPU fallback need not invalidate an identical recording.
        accepted_key = key
        if result.get("key") != key and job.cfg.get("speech_device") == "auto":
            other = "cuda" if speech.device() == "cpu" else "cpu"
            previous = digest(VERSION, info["audio"], item["spoken"], other)
            saved = read(folder / (previous + ".json"), {})
            if saved.get("key") == previous:
                result, accepted_key = saved, previous
        if result.get("key") != accepted_key:
            if recognizer is None:
                recognizer = speech.model()
            result = _listen(recognizer, wav(job, item), item["spoken"])
            result["key"] = key
            write(path, result)
            fresh += 1
            progress("回听", i, len(rows))
        item["qc"] = {**result, "limit": info["limit"]}
        item["raw_ms"] = info["ms"]
        pitch = result.get("pitch_hz")
        if pitch and ref_pitch and info["ms"] >= 1500:
            # Account for local intonation while retaining a stable speaker reference.
            expected = ref_pitch
            if not job.cfg.get("reference") and job.asr_wav.is_file():
                original, sr = sf.read(
                    job.asr_wav, start=item["start"] * 16, stop=item["end"] * 16, dtype="float32"
                )
                local = median_pitch(original, sr)
                if local and 0.64 * ref_pitch < local < 1.56 * ref_pitch:
                    expected = math.sqrt(local * ref_pitch)
            item["qc"]["pitch_deviation_st"] = round(abs(12 * math.log2(pitch / expected)), 2)
    return fresh


def _timing(item):
    """Estimate remaining dead air at the slowest normal playback speed."""
    window = max(1, item["end"] - item["start"])
    return item["raw_ms"] / window, max(0, window - item["raw_ms"] / MIN_TEMPO)


def _bad(item):
    ratio, gap = _timing(item)
    return (
        item["qc"]["suspect"]
        or item["qc"]["limit"]
        or ratio > 1.50
        or gap > 1250
        or (ratio < 0.52 and gap >= 650)
        or item["qc"].get("pitch_deviation_st", 0) > 5.5
    )


def _rank(item):
    ratio, gap = _timing(item)
    return (
        bool(item["qc"]["limit"]),
        bool(item["qc"]["suspect"]),
        len(item["qc"].get("critical", [])),
        item["qc"]["error"]
        + 0.08 * max(0, ratio - 1.3)
        + 0.04 * max(0, gap / 1000 - 0.65)
        + 0.011 * max(0, item["qc"].get("pitch_deviation_st", 0) - 3),
    )


def check(job: Job):
    rows = read(job.run / "plan.json")
    n = _assess(job, rows)
    retry = []
    for item in rows:
        if not _bad(item):
            continue
        retry.append({**item, "key": digest(item["key"], "reread"), "take": 1})
    write(job.run / "retry-lines.json", retry)
    write(job.run / "selected.json", rows)
    return dict(
        summary=f"新回听 {n} 条，提示核对 {len(retry)} 条",
        total=len(rows),
        generated=n,
        retry_count=len(retry),
        cached=not n,
    )


def recheck(job: Job):
    alternatives = read(job.run / "retry-lines.json")
    rows = read(job.run / "selected.json")
    n = _assess(job, alternatives)
    replaced = []
    for alt in alternatives:
        index = alt["index"] - 1
        if _rank(alt) < _rank(rows[index]):
            replaced.append(index + 1)
            rows[index] = alt
    write(job.run / "alternates.json", alternatives)
    write(job.run / "selected.json", rows)
    remaining = [r["index"] for r in rows if _bad(r)]
    return dict(
        summary=f"采用重读 {len(replaced)} 条，仍建议核对 {len(remaining)} 条",
        generated=n,
        replaced=replaced,
        review=remaining,
        cached=not n,
    )
