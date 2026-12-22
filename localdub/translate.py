"""Translate locally, checkpoint each cue, and never discard a user correction."""
from __future__ import annotations

import re

from .common import MODELS, DubError, Job, digest, progress, read, write
from .subtitles import Cue, compact, read_srt, srt

VERSION = "hy-mt3-02969629-q4-v1"
HAN = re.compile(r"[\u3400-\u9fff]")
WORDS = re.compile(r"[A-Za-z0-9]+(?:[-'’][a-zA-Z]+)*")


def terms_for(source, glossary):
    return {k: glossary[k] for k in sorted(glossary)
            if re.search(r"(?<![a-zA-Z0-9])"+re.escape(k)+r"(?![a-zA-Z0-9])", source, re.I)}


def units(text):
    """Approximate spoken syllables, including loan words and digit strings."""
    value = len(HAN.findall(text)) + len(re.findall(r"\d", text))
    for word in re.findall(r"[a-zA-Z]+", text):
        value += (len(word) if word.isupper() and len(word) <= 5
                  else max(1, len(re.findall("[aeiouy]+", word.lower()))))
    return value


def warnings(en, zh):
    issues = []
    n = len(WORDS.findall(en))
    size = units(zh)
    if not zh or not size:
        issues.append("空译")
    if not HAN.search(zh) and n >= 3:
        issues.append("未见中文")
    if n >= 6 and size < n * .72:
        issues.append("可能过短")
    if size > max(14, n*3.0 + 3):
        issues.append("可能过长")
    if re.search(r"(.{4,})\1{2,}", zh) or re.search(r"【(?:背景信息|待翻译文本)】|翻译结果|<｜hy_", zh):
        issues.append("重复或多余解释")
    digits = set(re.findall(r"\d+(?:\.\d+)?", en.replace(",", "")))
    if digits - set(re.findall(r"\d+(?:\.\d+)?", zh.replace(",", ""))) and not re.search(
            "[一二三四五六七八九零百千万亿两十]", zh):
        issues.append("数字需核对")
    return issues


def _prompt(source, terms, background, variant):
    prefix = ("参考下面的翻译：\n" + "\n".join(f"{s} 翻译成 {t}" for s, t in terms.items())
              + "\n\n") if terms else ""
    if variant == 0:
        context = ("【背景信息】\n" + background + "\n\n") if background else ""
        return (prefix + context + "将以下文本翻译为简体中文，使用简洁自然的口语，"
                "保留原意、数字和专有名词。只输出译文，不要额外解释：\n\n" + source)
    if variant == 1:
        return prefix + "将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：\n\n" + source
    return (prefix + "请将以下文本翻译为简体中文。\n注意翻译的风格要严格符合【"
            "精炼流畅的中文配音台词，完整准确，不添加解释】\n\n" + source)


def _engine():
    from llama_cpp import Llama
    return Llama(model_path=str(MODELS/"mt"/"Hy-MT3-1.8B-Q4_K_M.gguf"),
                 n_ctx=2048, n_batch=192, n_threads=6, n_threads_batch=8,
                 n_gpu_layers=0, seed=42, use_mmap=True, verbose=False)


def _infer(model, src, terms, background, target_time):
    choices = []
    for variant in range(3):
        prompt = _prompt(src, terms, background, variant)
        response = model.create_chat_completion(
            messages=[dict(role="user", content=prompt)],
            temperature=0.12 if not variant else 0.45,
            top_k=20, top_p=.6, repeat_penalty=1.04, seed=43+variant,
            max_tokens=min(512, max(96, len(src)*2)), stop=["<｜hy_place▁holder▁no▁2｜>"])
        out = response["choices"][0]
        text = compact(out["message"]["content"] or "")
        text = re.sub(r"^(?:译文|翻译|简体中文|中文翻译)\s*[:：]\s*", "", text)
        notes = warnings(src, text)
        if out["finish_reason"] == "length" or not text or units(text) == 0:
            continue
        rate = units(text)/max(.5, target_time)
        penalty = (15*len(notes) + 8*int("重复或多余解释" in notes) +
                   max(0, rate-6.1)*1.2 + variant*.25)
        choices.append((penalty, text, notes))
        if not notes and rate < 7.25:
            break
    if not choices:
        raise DubError(f"译文为空或超过长度限制，未跳过该句。请拆分英文字幕 {src[:80]}")
    _, text, notes = min(choices)
    return dict(text=text, notes=notes, attempts=len(choices))


def _context(cues, i):
    if not i:
        return ""
    previous = cues[i-1]
    if cues[i].start-previous.end > 1800 or re.search(r"[.?!][\"’”']?$", previous.text):
        return ""
    return previous.text[-190:]


def _load(cues, glossary, folder, old=None):
    """Lazy model initialization. An English timeline edit reuses the old translation."""
    old = old or {}
    same_shape = (len(old.get("en", [])) == len(cues) == len(old.get("auto", [])))
    engine = None
    generated = 0
    rows = []
    for idx, cue in enumerate(cues):
        terms = terms_for(cue.text, glossary)
        if (same_shape and cue.text == old["en"][idx]["text"] and
                terms_for(cue.text, old.get("terms", {})) == terms):
            rows.append(Cue(cue.start, cue.end, old["auto"][idx]["text"]))
            continue
        context = _context(cues, idx)
        key = digest(VERSION, cue.text, terms, context)
        tag = folder / (key + ".json")
        info = read(tag, {})
        if not info.get("text") or info.get("key") != key:
            if engine is None:
                engine = _engine()
            info = _infer(engine, cue.text, terms, context, cue.length/1000)
            info.update(key=key, source=cue.text, terms=terms)
            write(tag, info)
            generated += 1
            progress("翻译", idx+1, len(cues))
        rows.append(Cue(cue.start, cue.end, info["text"]))
    return rows, generated


def _merge(previous, current, new, source, old_source):
    """Three-way merge. Chinese edits always take precedence over model output."""
    if previous == current:
        return new, 0
    if len(previous) != len(current) or len(current) != len(new) or len(source) != len(old_source):
        raise DubError("中英文字幕都已更改且条数不同。请先恢复英文字幕的条数或把手改的 "
                       "zh.srt 另存后移出任务目录，再运行翻译。")
    rows, kept = [], 0
    for base, edit, candidate in zip(previous, current, new):
        keep_text = edit.text != base.text
        keep_time = (edit.start, edit.end) != (base.start, base.end)
        kept += keep_text or keep_time
        timing = edit if keep_time else candidate
        rows.append(Cue(timing.start, timing.end, edit.text if keep_text else candidate.text))
    return rows, kept


def translate(job: Job):
    from .subtitles import parse_srt
    en = read_srt(job.en, job.duration)
    target = read_srt(job.zh, job.duration) if job.zh.exists() else []
    glossary = job.cfg["glossary"]
    tag = job.cache / "translation.json"
    old = read(tag, {})
    sources = [c.json() for c in en]
    if target and (not old or (old.get("en") == sources and old.get("terms") == glossary)):
        if not old:
            write(tag, dict(en=sources, auto=[x.json() for x in target], terms=glossary))
        return dict(summary=f"复用可编辑中文字幕 {len(target)} 条", total=len(target),
                    generated=0, cached=True)
    automatic, n = _load(en, glossary, job.cache_dir("translations"), old)
    final, kept = automatic, 0
    if target:
        final, kept = _merge([Cue(**x) for x in old["auto"]], target, automatic, en, old["en"])
    data = srt(final)
    parse_srt(data, job.duration)
    job.save_user_file(job.zh, data)
    write(tag, dict(en=sources, auto=[x.json() for x in automatic], terms=glossary))
    flags = [{"line": i+1, "notes": warnings(a.text, b.text)}
             for i, (a, b) in enumerate(zip(en, final)) if warnings(a.text, b.text)]
    return dict(summary=f"新翻译 {n}/{len(en)} 条，保留手改 {kept} 条，提示核对 {len(flags)} 条",
                total=len(final), generated=n, manual=kept, flags=flags, cached=False)
