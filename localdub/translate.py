"""Translate locally, checkpoint each cue, and never discard a user correction."""

from __future__ import annotations

import os
import re

from .common import THREADS, MODELS, DubError, Job, digest, progress, read, write
from .subtitles import Cue, compact, read_srt, srt

VERSION = "hy-mt3-02969629-q4-v3"
HAN = re.compile(r"[\u3400-\u9fff]")
WORDS = re.compile(r"[A-Za-z0-9]+(?:[-'’][a-zA-Z]+)*")


def terms_for(source, glossary):
    return {
        k: glossary[k]
        for k in sorted(glossary)
        if re.search(r"(?<![a-zA-Z0-9])" + re.escape(k) + r"(?![a-zA-Z0-9])", source, re.I)
    }


def units(text):
    """Approximate spoken syllables, including loan words and digit strings."""
    value = len(HAN.findall(text)) + len(re.findall(r"\d", text))
    for word in re.findall(r"[a-zA-Z]+", text):
        value += (
            len(word)
            if word.isupper() and len(word) <= 5
            else max(1, len(re.findall("[aeiouy]+", word.lower())))
        )
    return value


def warnings(en, zh):
    issues = []
    n = len(WORDS.findall(en))
    size = units(zh)
    if not zh or not size:
        issues.append("空译")
    if not HAN.search(zh) and n >= 3:
        issues.append("未见中文")
    if n >= 6 and size < n * 0.72:
        issues.append("可能过短")
    if size > max(14, n * 3.0 + 3):
        issues.append("可能过长")
    if re.search(r"(.{4,})\1{2,}", zh) or re.search(
        r"【(?:背景信息|待翻译文本)】|翻译结果|<｜hy_", zh
    ):
        issues.append("重复或多余解释")
    digits = set(re.findall(r"\d+(?:\.\d+)?", en.replace(",", "")))
    if digits - set(re.findall(r"\d+(?:\.\d+)?", zh.replace(",", ""))) and not re.search(
        "[一二三四五六七八九零百千万亿两十]", zh
    ):
        issues.append("数字需核对")
    if (
        re.search(r"\b(?:never|cannot|not|\w+n['’]t)\b", en, re.I)
        and not re.search(r"没|不|未|非|无|别|莫|勿|难以|免|不能|严禁|无需|禁止", zh)
        and not re.search("not only|not just", en, re.I)
    ):
        issues.append("否定含义需核对")
    return issues


def _source_text(source):
    # Light normalization for disfluencies. The verbatim ASR stays in en.srt.
    source = re.sub(r"\b(a|an|the|it|we|I|for|to)\s+\1\b", r"\1", source, flags=re.I)
    source = re.sub(r"(?i)\b(?:do not|don['’]t) have to\b", "need not", source)
    return source


def _prompt(source, terms, variant, budget):
    prefix = (
        ("参考下面的翻译：\n" + "\n".join(f"{s} 翻译成 {t}" for s, t in terms.items()) + "\n\n")
        if terms
        else ""
    )
    if variant == 0:
        return (
            prefix + "将以下文本翻译为简体中文，使用简洁自然的口语，"
            "保留原意、数字和专有名词。只输出译文，不要额外解释：\n\n" + source
        )
    if variant == 1:
        # The official personalization prompt works best on complete sentences.
        if not source.endswith((".", "!", "?")):
            return (
                prefix + f"将以下英文翻译成精炼、口语化的中文字幕，不超过{budget}字。"
                "注意只需要输出译文，不要额外解释：\n\n" + source
            )
        return (
            prefix + f"【待翻译文本】\n{source}\n\n【翻译任务】\n"
            f"1、译成简短、地道的中文视频解说，适合直接朗读，尽量在{budget}个汉字内。\n"
            "2、去掉口头禅和无意义的重复，保留全部关键信息、逻辑、否定、数字和专名。\n"
            "3、只输出译文。\n4、将【待翻译文本】翻译为简体中文。"
        )
    return prefix + "将以下文本翻译为中文，注意只需要输出翻译后的结果，不要额外解释：\n\n" + source


def _engine():
    from llama_cpp import Llama

    cuda = os.environ.get("LOCALDUB_MT_DEVICE") == "cuda"
    if cuda:
        from .mt_backend import register_cuda

        register_cuda()

    return Llama(
        model_path=str(MODELS / "mt" / "Hy-MT3-1.8B-Q4_K_M.gguf"),
        n_ctx=2048,
        n_batch=192,
        n_threads=2 if cuda else THREADS,
        n_threads_batch=THREADS,
        n_gpu_layers=-1 if cuda else 0,
        seed=42,
        use_mmap=True,
        verbose=False,
    )


def _infer(model, src, terms, grouped, target_time):
    choices = []
    if grouped:
        notes = warnings(src, grouped)
        rate = units(grouped) / max(0.5, target_time)
        if not notes and rate < 6.30:
            return dict(text=grouped, notes=[], attempts=1)
        choices.append((15 * len(notes) + max(0, rate - 5.55), grouped, notes))
    for variant in range(3):
        prompt = _prompt(_source_text(src), terms, variant, max(7, round(target_time * 4.65)))
        response = model.create_chat_completion(
            messages=[dict(role="user", content=prompt)],
            temperature=0.12 if variant < 2 else 0.4,
            top_k=20,
            top_p=0.6,
            repeat_penalty=1.04,
            seed=43 if variant < 2 else 45,
            max_tokens=min(512, max(96, len(src) * 2)),
            stop=["<｜hy_place▁holder▁no▁2｜>"],
        )
        out = response["choices"][0]
        text = compact(out["message"]["content"] or "")
        text = re.sub(r"^(?:译文|翻译|简体中文|中文翻译)\s*[:：]\s*", "", text)
        notes = warnings(src, text)
        if out["finish_reason"] == "length" or not text or units(text) == 0:
            continue
        rate = units(text) / max(0.5, target_time)
        penalty = (
            15 * len(notes)
            + 8 * int("重复或多余解释" in notes)
            + max(0, rate - 4.95) * 1.2
            + variant * 0.25
        )
        choices.append((penalty, text, notes))
        if not notes and (rate < 5.55 or variant == 1):
            break
    if not choices:
        raise DubError(f"译文为空或超过长度限制，未跳过该句。请拆分英文字幕 {src[:80]}")
    _, text, notes = min(choices)
    return dict(text=text, notes=notes, attempts=len(choices))


def _sentence_groups(cues):
    """Translate incomplete clauses together, stopping before a long gap."""
    group = []
    for i, cue in enumerate(cues):
        if group and (
            cue.start - cues[i - 1].end > 1350
            or len(group) >= 5
            or sum(len(cues[j].text) for j in group) + len(cue.text) > 610
        ):
            yield group
            group = []
        group.append(i)
        if re.search(r"[.?!][\"’”']?$", cue.text):
            yield group
            group = []
    if group:
        yield group


def _parse_group(text, count):
    """Reject merged, reordered or missing spans. Never zip a partial response."""
    import html

    text = text.strip()
    items = re.findall(r"<s([0-9]+)>(.*?)</s\1>", text, re.S)
    if [k for k, _ in items] != [str(k + 1) for k in range(count)]:
        return None
    residue = re.sub(r"<s([0-9]+)>.*?</s\1>", "", text, flags=re.S).strip()
    if residue or any(re.search(r"</?s\d+>", v) or not units(v) for _, v in items):
        return None
    return [compact(html.unescape(v)) for _, v in items]


def _group_candidate(model, cues):
    import html

    body = "\n".join(
        f"<s{i + 1}>{html.escape(_source_text(c.text), quote=False)}</s{i + 1}>"
        for i, c in enumerate(cues)
    )
    prompt = (
        f"【待翻译文本】\n{body}\n\n【翻译任务】\n"
        "1、逐句翻译为地道、简练的中文视频字幕，适合直接朗读。\n"
        "2、保留原意、专名、否定、数字与所有标签，绝不能遗漏、重复或移动内容。\n"
        "3、将【待翻译文本】翻译为简体中文，直接输出译文。"
    )
    response = model.create_chat_completion(
        messages=[dict(role="user", content=prompt)],
        temperature=0.1,
        top_k=20,
        top_p=0.6,
        repeat_penalty=1.03,
        seed=43,
        max_tokens=640,
        stop=["<｜hy_place▁holder▁no▁2｜>"],
    )
    out = response["choices"][0]
    if out["finish_reason"] == "length":
        return None
    translations = _parse_group(out["message"]["content"] or "", len(cues))
    if translations and any(
        translations[i] == translations[i - 1] and cues[i].text != cues[i - 1].text
        for i in range(1, len(cues))
    ):
        return None
    return translations


def _load(cues, glossary, folder, old=None):
    """Only synthesize translations for uncached or edited source text."""
    old = old or {}
    same_shape = len(old.get("en", [])) == len(cues) == len(old.get("auto", []))
    engine = None
    generated = 0
    rows = [None] * len(cues)
    for group in _sentence_groups(cues):
        todo = {}
        source_group = [cues[j].text for j in group]
        for idx in group:
            cue = cues[idx]
            terms = terms_for(cue.text, glossary)
            if (
                same_shape
                and cue.text == old["en"][idx]["text"]
                and terms_for(cue.text, old.get("terms", {})) == terms
            ):
                rows[idx] = Cue(cue.start, cue.end, old["auto"][idx]["text"])
                continue
            key = digest(
                VERSION,
                cue.text,
                terms,
                source_group,
                idx - group[0],
                max(7, round(cue.length * 0.00465)),
            )
            tag = folder / (key + ".json")
            info = read(tag, {})
            if info.get("text") and info.get("key") == key:
                rows[idx] = Cue(cue.start, cue.end, info["text"])
            else:
                todo[idx] = (key, tag, terms)
        if not todo:
            continue
        if engine is None:
            engine = _engine()
        suggestions = None
        if len(todo) == len(group) > 1 and not any(v[2] for v in todo.values()):
            suggestions = _group_candidate(engine, [cues[j] for j in group])
        for idx, (key, tag, terms) in todo.items():
            cue = cues[idx]
            grouped = suggestions[idx - group[0]] if suggestions else None
            info = _infer(engine, cue.text, terms, grouped, cue.length / 1000)
            info.update(key=key, source=cue.text, terms=terms, grouped=bool(grouped))
            write(tag, info)
            rows[idx] = Cue(cue.start, cue.end, info["text"])
            generated += 1
            progress("翻译", idx + 1, len(cues))
    return rows, generated


def _merge(previous, current, new, source, old_source):
    """Three-way merge. Chinese edits always take precedence over model output."""
    if previous == current:
        return new, 0
    if len(previous) != len(current) or len(current) != len(new) or len(source) != len(old_source):
        raise DubError(
            "中英文字幕都已更改且条数不同。请先恢复英文字幕的条数或把手改的 "
            "zh.srt 另存后移出任务目录，再运行翻译。"
        )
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
        return dict(
            summary=f"复用可编辑中文字幕 {len(target)} 条",
            total=len(target),
            generated=0,
            cached=True,
        )
    automatic, n = _load(en, glossary, job.cache_dir("translations"), old)
    final, kept = automatic, 0
    if target:
        final, kept = _merge([Cue(**x) for x in old["auto"]], target, automatic, en, old["en"])
    data = srt(final)
    parse_srt(data, job.duration)
    job.save_user_file(job.zh, data)
    write(tag, dict(en=sources, auto=[x.json() for x in automatic], terms=glossary))
    flags = [
        {"line": i + 1, "notes": warnings(a.text, b.text)}
        for i, (a, b) in enumerate(zip(en, final))
        if warnings(a.text, b.text)
    ]
    return dict(
        summary=f"新翻译 {n}/{len(en)} 条，保留手改 {kept} 条，提示核对 {len(flags)} 条",
        total=len(final),
        generated=n,
        manual=kept,
        flags=flags,
        cached=False,
    )
