"""Independent Mandarin ASR for spot checks and conservative per-line re-generation."""

from __future__ import annotations

import re
import math
import time
from .reference import median_pitch
from .language import pronunciation, spoken
from .notation import UNITS, _DIGITS, number, technical_spans
from .semantics import math_key

from .common import MIN_TEMPO, DubError, Job, checked_audio, digest, progress, read, write
from . import speech_backend as speech
from .synthesize import load_take, pieces, recording, wav

VERSION = "whisper-v2-17a1b1d4-zh-7"
SENSE_VERSION = VERSION + "-sensevoice-c71f0ce0-1"
SENSE = "SenseVoiceSmall"
PROMPT = "以下是简体中文讲解。"
PADDING = (2560, 3200)
SHORT_FRAMES = 1600
FAST_TEMPO = 1.30

# The last 千 can belong to a number or to its unit (16 kHz / 16000 Hz).
# Count it in the amount, then compare the ordered unit names independently.
_MEASURES = sorted(
    {u.removeprefix("千") for u in UNITS.values() if not u.isascii()}, key=len, reverse=True
)
_MEASURE = re.compile(rf"(?<=[{_DIGITS}十百千万亿])(?:{'|'.join(_MEASURES)})")


def _normal(text):
    return (
        re.sub(r"\d+(?:\.\d+)?", lambda m: number(m[0]), text)
        .replace("两", "二")
        .replace("〇", "零")
    )


def _operators(value):
    value = re.sub("([大小]于)或等于", r"\1等于", math_key(value))
    operand = r"[零一二三四五六七八九十百千万亿a-zA-Z]"
    value = re.sub(rf"(?<={operand})乘(?={operand})", "乘以", value)
    value = value.replace("二次方", "平方").replace("三次方", "立方")
    return re.findall(
        r"不等于|[大小]于等于|[大小]于|等于|乘以|除以|分之|平方根|根号|平方|立方|"
        r"(?<=取)[正负](?![\u3400-\u9fff])|相反数|之[和差积商]|"
        rf"负(?=左括号|{operand})|(?<={operand})[加减](?={operand})",
        value,
    )


def _quantities(s):
    # Speech groups SI units by thousands, written Han numbers by ten
    # thousands. Only expand a coefficient that round-trips exactly.
    def metric(m):
        value = digit = 0
        for c in m[1]:
            if c in "百十":
                value += (digit or 1) * (100 if c == "百" else 10)
                digit = 0
            else:
                digit = _DIGITS.index(c)
        value += digit
        return _normal(str(value * 1000)) if _normal(str(value)) == m[1] else m[0]

    s = re.sub(rf"(?<![{_DIGITS}十百千万亿点])([{_DIGITS}十百]{{1,5}})千(?=赫兹|克|米)", metric, s)
    return re.findall(rf"[{_DIGITS}十百千万亿]+(?:点[{_DIGITS}]+)?", s)


def _negation_changed(a, b, edits):
    """Can the best syllable alignment keep every negation in place?"""
    from rapidfuzz.distance import Levenshtein

    pattern = r"(不|没|未|无需|并非|而非|禁止|别把|勿)"
    left, right = re.split(pattern, a), re.split(pattern, b)
    if left[1::2] != right[1::2]:
        return True
    if len(left) == 1 or not edits:
        return False
    # Constraining the alignment to identical anchors cannot increase its
    # cost unless a cheaper edit moves a marker across other syllables.
    anchored = sum(
        Levenshtein.distance(_tokens(x), _tokens(y))
        for x, y in zip(left[::2], right[::2], strict=True)
    )
    return anchored > edits


def _critical(a, b, edits):
    """One short substitution can reverse a result even with a small edit rate."""
    flags = []

    def different_reading():
        # ASR spelling alone cannot distinguish homophones. Require agreement
        # including lexical tones over the entire line, not just one word.
        return edits or _tokens(a, tones=True) != _tokens(b, tones=True)

    if _negation_changed(a, b, edits) and different_reading():
        flags.append("回听否定词有差异")

    def identifiers(s):
        return [m.casefold() for m in re.findall("[A-Za-z]", s)]

    if identifiers(a) != identifiers(b) and re.search("[A-Za-z]", a):
        flags.append("回听英文或变量有差异")

    left, right = _quantities(a), _quantities(b)
    if left != right and (
        any(x != "一" for x in left + right) or re.search(r"(?:等于|大于|小于|分之|负)一", a + b)
    ):
        flags.append("回听数字有差异")

    if (
        _MEASURE.findall(a.replace(" ", "")) != _MEASURE.findall(b.replace(" ", ""))
        and different_reading()
    ):
        flags.append("回听单位有差异")
    if _operators(a) != _operators(b) and different_reading():
        flags.append("回听数学运算有差异")
    return flags


def _tokens(text, *, tones=False):
    from pypinyin import Style, lazy_pinyin

    # Ignore punctuation and spaces in identifiers. The overall distance
    # uses toneless syllables, with a stricter comparison for operations.
    text = text.lower()
    pieces = re.findall(r"[\u3400-\u9fff]+|[a-z]+", text)
    seq = []
    for value in pieces:
        if value.isascii():
            seq.extend("@" + c for c in value)
        else:
            seq.extend(lazy_pinyin(value, style=Style.TONE3 if tones else Style.NORMAL))
    return seq


def _readings(text, transcript):
    # The recognizer may return the written form of a formula or a filename.
    # Keep the unmodified response for review and normalize only for scoring.
    heard = re.sub(r"(?<=[a-zA-Z])(?=\d+\.\d)", " ", transcript)
    heard = re.sub(r"大\s*[欧噢哦]\s*(?=[A-Za-z])", "大 O ", heard)
    heard = re.sub(r"(?i)python(?=[a-z]+\.py)", "python ", heard)
    heard = pronunciation(re.sub("(?i)pytorch", "PyTorch", heard))
    return _normal(text), _normal(heard)


def compare(text, transcript):
    from rapidfuzz.distance import Levenshtein

    a, b = _readings(text, transcript)
    ref, hyp = _tokens(a), _tokens(b)
    edits = Levenshtein.distance(ref, hyp)
    error = edits / max(1, len(ref))
    critical = _critical(a, b, edits)
    if "的幂" in text and not re.search("幂|次方", transcript):
        critical.append("回听未确认幂运算的读音")
    if any(sign in transcript and sign not in text for sign in ("µ", "μ")):
        critical.append("回听出现额外的数学符号")
    mismatch = (edits >= 2 and error > 0.095) or error > 0.33
    if mismatch and not critical and any(s.kind == "formula" for s in technical_spans(transcript)):
        # Written x² does not tell us whether the speaker said x 平方 or
        # x 的平方. Keep the raw distance, compare the complete readings.
        mismatch = _tokens(math_key(a), tones=True) != _tokens(math_key(b), tones=True)
    return {
        "critical": critical,
        "transcript": transcript,
        "edits": edits,
        "units": len(ref),
        "error": round(error, 4),
        "suspect": not hyp or bool(critical) or mismatch,
    }


def transcribe(recognizer, audio):
    """Never reveal the expected phrase to the quality recognizer."""
    import numpy as np

    chunks, _ = recognizer.transcribe(
        np.pad(audio, PADDING),
        language="zh",
        beam_size=3,
        temperature=0,
        vad_filter=False,
        initial_prompt=PROMPT,
        condition_on_previous_text=False,
    )
    return "".join(chunk.text for chunk in chunks).strip()


def _wave(take):
    import soundfile as sf
    from scipy.signal import resample_poly

    x, sr = sf.read(recording(*take), dtype="float32")
    return resample_poly(x, 16000, sr).astype("float32")


def _batch_size():
    """Reserve room for the encoder, beam search, and the full-window safety pass."""
    if speech.device() != "cuda":
        return 1
    from .gpu import Gpu

    gpu = Gpu()
    try:
        free = gpu.free() or 0
    finally:
        gpu.close()
    if free >= 5600:
        return 8
    if free >= 3300:
        return 6
    if free >= 2850:
        return 4
    return 1


def _short_transcripts(recognizer, waves):
    """One independent beam per recording. No expected text enters the decoder.

    Shortening the zero padding saves attention work but can provoke repeated
    tokens. An uncertain or unfinished result is never used to score a take.
    """
    import numpy as np
    from faster_whisper.tokenizer import Tokenizer
    from faster_whisper.transcribe import get_suppressed_tokens

    tokenizer = Tokenizer(
        recognizer.hf_tokenizer, recognizer.model.is_multilingual, task="transcribe", language="zh"
    )
    prompt = recognizer.get_prompt(
        tokenizer, previous_tokens=tokenizer.encode(" " + PROMPT), without_timestamps=False
    )
    features = []
    for audio in waves:
        mel = recognizer.feature_extractor(np.pad(audio, PADDING))[:, :-1]
        if mel.shape[-1] > SHORT_FRAMES:
            raise DubError("回听批次超出短音频时间窗。", kind="internal")
        features.append(np.pad(mel, ((0, 0), (0, SHORT_FRAMES - mel.shape[-1]))))
    encoded = recognizer.encode(np.stack(features))
    limit = 148
    results = recognizer.model.generate(
        encoded,
        [prompt] * len(features),
        beam_size=3,
        patience=1,
        length_penalty=1,
        repetition_penalty=1,
        no_repeat_ngram_size=0,
        max_length=limit,
        return_scores=True,
        return_no_speech_prob=True,
        suppress_blank=True,
        suppress_tokens=get_suppressed_tokens(tokenizer, [-1]),
        max_initial_timestamp_index=50,
    )
    texts = []
    for result in results:
        tokens = result.sequences_ids[0]
        avg = result.scores[0] * len(tokens) / (len(tokens) + 1)
        if (
            not tokens
            or len(tokens) + len(prompt) >= limit - 1
            or result.no_speech_prob > 0.6
            or not math.isfinite(avg)
            or avg <= -1
        ):
            texts.append(None)
            continue
        # A pair of time stamps followed by an unfinished fragment requires a
        # seek and another decoding pass in faster-whisper's normal algorithm.
        boundary = tokenizer.timestamp_begin
        partial = any(a >= boundary and b >= boundary for a, b in zip(tokens, tokens[1:]))
        complete = len(tokens) >= 2 and tokens[-2] < boundary <= tokens[-1]
        texts.append(None if partial and not complete else tokenizer.decode(tokens).strip())
    if len(texts) != len(waves):
        raise DubError("回听返回的录音条数与输入不一致。", kind="inference")
    return texts


def _symbolic(script):
    return bool(_operators(_normal(script)) or re.search("的幂|次方|下标|为底", script))


def _exact(score):
    return bool(score and not score["suspect"] and not score["edits"])


def _matches_ctc(script, score):
    # Tones come from the written transcripts. This stricter gate can reject
    # a near-homophone but cannot verify the actual contours of the recording.
    if not _exact(score):
        return False
    ref, hyp = _readings(script, score["transcript"])
    return _tokens(ref, tones=True) == _tokens(hyp, tones=True)


def _ctc_candidate(script, ms):
    return ms * 16 <= SHORT_FRAMES * 160 - sum(PADDING) and not _symbolic(script)


def _ctc(recognizer, audio):
    """Unprompted Mandarin. Require observed speech near both ends of the take."""
    import numpy as np

    stream = recognizer.create_stream()
    stream.accept_waveform(16000, np.pad(audio, PADDING))
    recognizer.decode_stream(stream)
    result = stream.result
    stamps = result.timestamps
    # CTC timestamps are spike positions, not word boundaries. The last
    # spike precedes the final vowel. Allow for it and for the 60 ms stride.
    if (
        result.lang != "<|zh|>"
        or result.event != "<|Speech|>"
        or not stamps
        or len(stamps) != len(result.tokens)
        or not 0 <= stamps[0] <= stamps[-1] <= (len(audio) + sum(PADDING)) / 16000
        or not all(a <= b for a, b in zip(stamps, stamps[1:]))
        or stamps[0] - PADDING[0] / 16000 > 0.55
        or (len(audio) + PADDING[0]) / 16000 - stamps[-1] > 0.85
    ):
        return None
    return result.text.strip()


def _listen_batch(recognizer, batch, stats, *, full=False):
    waves = [_wave(take) for take, _ in batch]
    candidates = [None] * len(batch)
    # Very short cues and symbolic readings are sensitive to the padding length
    # (e.g. Whisper can write spoken negation as the sign of an exponent).
    short = [
        i
        for i, (audio, (_, script)) in enumerate(zip(waves, batch, strict=True))
        if not full
        and 2 * 16000 <= len(audio) <= SHORT_FRAMES * 160 - sum(PADDING)
        and not _symbolic(script)
    ]
    # A lone miss (after an edit or interruption) follows the same route as
    # the identical recording in a full batch. Batch size is not a cache key.
    if short:
        texts = _short_transcripts(recognizer, [waves[i] for i in short])
        for i, text in zip(short, texts, strict=True):
            candidates[i] = text
        stats["batched"] += len(short)
    for (_, script), audio, text in zip(batch, waves, candidates, strict=True):
        qc = compare(script, text) if text else None
        # Accept the shorter window only for an exact pronunciation match.
        # Any discrepancy, including a single syllable, gets the original pass.
        short_frames = SHORT_FRAMES if _exact(qc) else 0
        if not short_frames:
            stats["full_window"] += 1
            qc = compare(script, transcribe(recognizer, audio))
        yield {**qc, "pitch_hz": median_pitch(audio, 16000), "short_frames": short_frames}


def _recognize(pending, stats, *, ctc):
    """Stream exact matches, then release the small model before loading Whisper."""

    def load(factory):
        start = time.monotonic()
        model = factory()
        stats["load_seconds"] += time.monotonic() - start
        return model

    remaining = []
    small = None
    for key, (take, script, candidate) in pending.items():
        if ctc and candidate:
            if small is None:
                small = load(speech.sensevoice)
            audio = _wave(take)
            stats["ctc"] += 1
            text = _ctc(small, audio)
            score = compare(script, text) if text else None
            if _matches_ctc(script, score):
                stats["ctc_accepted"] += 1
                yield key, {**score, "pitch_hz": median_pitch(audio, 16000), "recognizer": SENSE}
                continue
        remaining.append(key)
    del small
    if not remaining:
        return
    recognizer = load(speech.model)
    width = min(len(remaining), _batch_size())
    stats["batch_size"] = width
    for i in range(0, len(remaining), width):
        ids = remaining[i : i + width]
        # Re-read and verify the exact bytes after model loading. A mismatch
        # with CTC always gets a full Whisper pass, including a single edit.
        batch = [pending[key][:2] for key in ids]
        yield from zip(ids, _listen_batch(recognizer, batch, stats, full=ctc), strict=True)


def _saved(folder, key, script, *, ctc=False):
    entry = read(folder / (key + ".json"), {})
    data = entry.get("result")
    if not (
        isinstance(data, dict)
        and isinstance(data.get("transcript"), str)
        and "pitch_hz" in data
        and entry.get("digest") == digest(key, data)
    ):
        return None
    # Always rescore evidence. If the current checks disallow the shortcut,
    # the recording needs a new full pass.
    score = compare(script, data["transcript"])
    if data.get("recognizer") == SENSE:
        if not ctc or _symbolic(script) or not _matches_ctc(script, score):
            return None
        return {**score, "pitch_hz": data["pitch_hz"], "recognizer": SENSE}
    frames = data.get("short_frames")
    if frames == SHORT_FRAMES:
        if ctc or _symbolic(script) or not _exact(score):
            return None
    elif frames != 0:
        return None
    return {**score, "short_frames": frames, "pitch_hz": data["pitch_hz"]}


def _assess(job, rows, stats=None, *, timeline=None):
    folder = job.cache_dir("listen")
    if stats is None:
        stats = {}
    stats.update(full_window=0, batched=0, batch_size=0, load_seconds=0, ctc=0, ctc_accepted=0)
    device = speech.device()
    ctc = speech.use_sensevoice(device)
    other = "cpu" if device == "cuda" else "cuda"
    alternate = job.cfg.get("speech_device") == "auto"
    other_ctc = alternate and speech.use_sensevoice(other)
    pending, results, links = {}, {}, []
    for item in rows:
        take = load_take(job, item)
        if not take:
            raise DubError(f"第 {item['index']} 句录音与朗读稿不符，请重新生成。", kind="cache")
        info, pcm = take
        timing = None
        if timeline:
            from .render import projected_timing

            # A retry list is sparse. Always use the full edit to find the next cue.
            i = item["index"]
            following = timeline[i]["start"] if i < len(timeline) else job.duration
            timing = projected_timing(item, pcm, following)
        del pcm, take
        # A full-window formula or long utterance keeps its verified cache
        # across CPU upgrades, even when a second recognizer was installed.
        candidate = (
            (ctc or other_ctc)
            and not info.get("abrupt")
            and _ctc_candidate(item["spoken"], info["ms"])
        )
        version = SENSE_VERSION if ctc and candidate else VERSION
        key = digest(version, info["audio"], item["spoken"], device)
        links.append((key, info, timing))
        if key in results or key in pending:
            continue
        result = _saved(folder, key, item["spoken"], ctc=ctc and candidate)
        if result is None and alternate:
            version = SENSE_VERSION if other_ctc and candidate else VERSION
            other_key = digest(version, info["audio"], item["spoken"], other)
            result = _saved(folder, other_key, item["spoken"], ctc=other_ctc and candidate)
        if result is None:
            # Model loading or an earlier batch can leave minutes between
            # cache lookup and decoding. Carry the expected bytes to the reader.
            pending[key] = ((wav(job, item), info["audio"]), item["spoken"], candidate)
        else:
            results[key] = result
    if pending:
        start = time.monotonic()
        for j, (key, result) in enumerate(_recognize(pending, stats, ctc=ctc), 1):
            results[key] = result
            evidence = {
                k: result[k]
                for k in ("transcript", "pitch_hz", "short_frames", "recognizer")
                if k in result
            }
            write(folder / (key + ".json"), dict(result=evidence, digest=digest(key, evidence)))
            progress("回听", j, len(pending))
        stats["listen_seconds"] = round(time.monotonic() - start - stats["load_seconds"], 3)
        stats["load_seconds"] = round(stats["load_seconds"], 3)

    ref_pitch = None
    if job.reference.is_file():
        import soundfile as sf

        checked_audio(job.reference, read(job.cache / "reference.json", {}).get("file"))
        ref_pitch = median_pitch(*sf.read(job.reference, dtype="float32"))
    use_source = ref_pitch and not job.cfg.get("reference") and job.asr_wav.is_file()
    if use_source:
        checked_audio(job.asr_wav, read(job.cache / "separate.json", {}).get("speech16"))
    for item, (key, info, timing) in zip(rows, links, strict=True):
        result = results[key]
        item["qc"] = {
            "recognizer": "Whisper large-v2",
            **result,
            "limit": info["limit"],
            "recording": info["audio"]["sha256"],
        }
        item["raw_ms"] = info["ms"]
        if info.get("abrupt"):
            item["qc"]["critical"] = [*result["critical"], "录音起止处音量偏高，可能截断发音"]
            item["qc"]["suspect"] = True
        if timing:
            item["qc"]["timing"] = timing
        pitch = result.get("pitch_hz")
        # median_pitch already requires enough voiced frames. A duration
        # threshold would let a faster rendition evade the comparison.
        if pitch and ref_pitch:
            # Pitch depends on the edited timeline, transcription on the audio alone.
            expected = ref_pitch
            if use_source:
                original, sr = sf.read(
                    job.asr_wav, start=item["start"] * 16, stop=item["end"] * 16, dtype="float32"
                )
                local = median_pitch(original, sr)
                if local and 0.64 * ref_pitch < local < 1.56 * ref_pitch:
                    expected = math.sqrt(local * ref_pitch)
            item["qc"]["pitch_deviation_st"] = round(abs(12 * math.log2(pitch / expected)), 2)
    return len(pending)


def _timing(item):
    """Estimate remaining dead air at the slowest normal playback speed."""
    window = max(1, item["end"] - item["start"])
    timing = item["qc"].get("timing", {})
    length = timing.get("prepared_ms", item["raw_ms"])
    return length / max(1, timing.get("budget_ms", window)), max(0, window - length / MIN_TEMPO)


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


def _rank(item, *, compare_pitch=True):
    ratio, gap = _timing(item)
    return (
        bool(item["qc"]["limit"]),
        bool(item["qc"]["suspect"]),
        len(item["qc"].get("critical", [])),
        item["qc"]["error"]
        + 0.08 * max(0, ratio - FAST_TEMPO)
        + 0.04 * max(0, gap / 1000 - 0.65)
        + (0.011 * max(0, item["qc"].get("pitch_deviation_st", 0) - 3) if compare_pitch else 0),
    )


def _alternate(item):
    """Change rhythm only for an accurately read, underfilled expression."""
    alt = dict(item, take=1, key=digest(item["key"], "reread"))
    if (
        not item.get("raw_ms")
        or _timing(item)[1] <= 1250
        or item["qc"]["limit"]
        or not _exact(item["qc"])
        or item.get("custom_reading")
    ):
        return alt
    text = item["text"]
    if item["spoken"] != spoken(text):
        return alt
    # In a flat sum, pause *before* each new term. This keeps the factors
    # together. A parenthesized signed scalar is still a single operand,
    # unlike a denominator or a group containing a sum.
    text = text.replace(" 等于 ", " = ")
    spans = technical_spans(text)
    if len(spans) != 1 or spans[0].kind != "formula":
        return alt
    span = spans[0]
    # An unparsed integral, bracket or other operator can govern this sum.
    if re.search(r"[^\w\s，。！？；：、,.!?:;'’]", text[: span.start] + text[span.end :]):
        return alt
    flat = re.sub(r"\(\s*([−+-]\s*\d+(?:\.\d+)?)\s*\)", r"\1", span.text)
    if not re.fullmatch(r"[\w.+−*× -]+(?:=[\w.+−*× -]+)?", flat):
        return alt
    expr = spoken(span.text).removesuffix("。")
    spaced, count = re.subn(r"(?<=\w)\s*(加|减|等于)", r"……\1", expr)
    if not 2 <= count <= 3 or item["spoken"].count(expr) != 1:
        return alt
    delivery = item["spoken"].replace(expr, spaced)
    if list(pieces(delivery)) == [delivery]:
        alt.update(delivery=delivery, key=digest(item["key"], "equation-pauses", delivery))
    return alt


def check(job: Job):
    rows = read(job.run / "plan.json")
    stats = {}
    n = _assess(job, rows, stats, timeline=rows)
    retry = []
    for item in rows:
        if not _bad(item):
            continue
        retry.append(_alternate(item))
    write(job.run / "retry-lines.json", retry)
    write(job.run / "selected.json", rows)
    return dict(
        summary=f"新回听 {n} 条，提示核对 {len(retry)} 条",
        total=len(rows),
        generated=n,
        retry_count=len(retry),
        cached=not n,
        **stats,
    )


def recheck(job: Job):
    alternatives = read(job.run / "retry-lines.json")
    rows = read(job.run / "selected.json")
    for alt in alternatives:
        pos = alt["index"] - 1
        if not 0 <= pos < len(rows):
            raise DubError("重读记录的句号越界。请重新运行。", kind="cache")
        original = rows[pos]
        expected = _alternate(original)
        if any(
            alt.get(k) != expected.get(k)
            for k in ("index", "start", "end", "text", "spoken", "take", "key", "delivery")
        ):
            raise DubError("重读记录与本次配音稿不一致。请重新运行。", kind="cache")
    stats = {}
    n = _assess(job, alternatives, stats, timeline=rows)
    replaced = []
    for alt in alternatives:
        index = alt["index"] - 1
        first = rows[index]
        # Compare pitch only when both takes have enough voiced frames.
        comparable = all("pitch_deviation_st" in v["qc"] for v in (first, alt))
        if _rank(alt, compare_pitch=comparable) < _rank(first, compare_pitch=comparable):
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
        **stats,
    )
