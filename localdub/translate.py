"""Translate locally, checkpoint each cue, and never discard a user correction."""

from __future__ import annotations

from pathlib import Path
import os
import re

from .common import THREADS, MODELS, DubError, Job, digest, progress, read, write
from .subtitles import Cue, compact, read_srt, srt

VERSION = "hy-mt3-02969629-q4-v7"
HAN = re.compile(r"[\u3400-\u9fff]")
WORDS = re.compile(r"[A-Za-z0-9]+(?:[-'’][a-zA-Z]+)*")


# A general computing glossary. Auto-enable only when several independent
# programming cues occur. Supplying --glossary replaces the automatic list.
def suggest_terms(cues):
    signals = (
        r"\bpython\b",
        r"\bprogramming\b",
        r"\b(?:writ\w*|debug\w*) code\b",
        r"\bVS code\b",
        r"\bsource code\b",
        r"\bterminal window\b",
        r"\bcommand line\b",
        r"\bsyntax error\b",
        r"\bdebugg\w*\b",
        r"\bcompil\w+\b",
        r"\b(?:javascript|typescript|golang|rust)\b",
        r"\btext editor\b",
        r"\b(?:arguments|parameters)\b",
        r"\bvariables\b",
        r"\bfunctions\b",
    )
    body = " ".join(c.text for c in cues)
    hints = {
        "take you literally": "按字面意思理解你的话",
        "take it literally": "按字面意思理解",
        "mental and technical": "思维和技术两方面",
        "by no means": "绝非",
        "don't have to": "不一定要",
        "not necessarily": "不一定",
        "feel free to": "尽管",
        "to a certain extent": "在一定程度上",
    }
    if sum(bool(re.search(pattern, body, re.I)) for pattern in signals) >= 3:
        hints.update(read(Path(__file__).with_name("programming.json")))
    return hints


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
        r"[【〖](?:背景信息|翻译任务|待翻译文本)[】〗]|翻译结果|<｜hy_|</?s\d+>", zh
    ):
        issues.append("重复或多余解释")
    identifiers = set(
        re.findall(r"\b[\w-]+\.(?:py|js|ts|rb|pl|php|csv|txt|sh|json|html)\b", en.lower())
    )
    if any(x not in zh.lower() for x in identifiers):
        issues.append("文件名需核对")
    if re.search(r"(?:而|因为|分为|翻译为|变得|因此|以及|以及其)[。…]+$", zh):
        issues.append("句末可能不完整")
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
    source = re.sub(r"(?i)\bgo ahead and\s+(?=\w)", "", source)
    source = re.sub(r"(?i)\b(you|we|they) need not\b", r"\1 are not required to", source)
    source = re.sub(
        r"(?i)\bat the end of the day\b(?= (?:just|really|simply|is|are|will|we|you))",
        "ultimately",
        source,
    )
    source = re.sub(r"(?i)\b(you|we),\s+the\s+([a-z]+),\s+to\b", r"\1 as a \2 to", source)
    # "Typed out" describes entering text, while "printed out" is output.
    source = re.sub(r"(?i)\btyped out\s+(?=\S)", "entered ", source)
    source = re.sub(r"(?i)\btyping out\s+(?=\S)", "entering ", source)
    # Render a spoken command as an unambiguous program + filename.
    source = re.sub(
        r"(?i)\b(python3?|node|ruby|bash|perl|php)(?: again)? of ([\w.-]+\.(?:py|js|ts|rb|sh|pl|php))\b",
        lambda m: "“" + m[1].lower() + " " + m[2] + "”",
        source,
    )
    source = re.sub(r"(?i)\b(ends? (?:in|with))\.(?=[a-z]{1,5}\b)", r"\1 .", source)
    return source


def _prefix(terms):
    return (
        ("参考下面的翻译：\n" + "\n".join(f"{s} 翻译成 {t}" for s, t in terms.items()) + "\n\n")
        if terms
        else ""
    )


def _prompt(source, terms, variant, budget):
    prefix = _prefix(terms)
    if variant == 0:
        style = (
            "面向初学者的视频讲解，准确、简洁，中文自然流畅"
            if terms
            else "准确、简洁，中文自然流畅，适合直接朗读"
        )
        return (
            prefix
            + f"请将以下文本翻译为简体中文。\n注意翻译的风格要严格符合〖{style}〗\n\n"
            + source
        )
    if variant == 3:
        return (
            prefix
            + "将以下英文口语翻译成地道、简明易懂的简体中文口语，适合直接配音。保留原意、逻辑和数字。只输出译文：\n\n"
            + source
        )
    if variant == 1:
        return (
            prefix
            + f"〖待翻译文本〗\n{source}\n\n〖翻译任务〗\n1、用简洁自然的口语，适合直接配音，尽量在{budget}个汉字内。\n2、去掉无意义的口头禅和重复，保留重要信息、逻辑、否定、数字和专名。只输出译文。\n3、将〖待翻译文本〗翻译为简体中文。"
        )
    return (
        prefix + "将以下文本翻译为简体中文，注意只需要输出翻译后的结果，不要额外解释：\n\n" + source
    )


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


def _dictation(src, terms):
    """Preserve quoted code in lists of spoken punctuation in programming lessons."""
    if not terms or not re.search(
        r"\b(?:open|clos(?:e|ing)) (?:parenthesis|quote|bracket|brace)\b", src, re.I
    ):
        return None
    seq = re.split(r",\s*(?:and\s+)?", src.strip(" .,\t"))
    if len(seq) < 2:
        return None
    count = 0
    rendered = []
    for phrase in seq:
        token = phrase.strip().lower()
        if token in terms and re.fullmatch(
            r"(?:(?:open|clos(?:e|ing)) )?(?:parenthesis|quote|bracket|brace|semicolon)", token
        ):
            rendered.append(terms[token])
            count += 1
        elif re.fullmatch(r"[A-Za-z0-9_.]+(?: [A-Za-z0-9_.]+){0,2}", phrase):
            if token.startswith("comma ") and "comma" in terms:
                rendered.extend((terms["comma"], phrase.split(" ", 1)[1]))
            else:
                rendered.append(token if token == "print" else phrase)
        else:
            return None
    if count < 2:
        return None
    return "，".join(rendered) + ("，" if src.endswith(",") else "。")


def _infer(model, src, terms, grouped, target_time):
    literal = _dictation(src, terms)
    if literal:
        return dict(text=literal, notes=warnings(src, literal), attempts=0)
    choices = []
    if grouped:
        notes = warnings(src, grouped)
        rate = units(grouped) / max(0.5, target_time)
        if not notes and rate < 7.5:
            return dict(text=grouped, notes=[], attempts=1)
        if "重复或多余解释" not in notes:
            choices.append((15 * len(notes) + max(0, rate - 6.55), grouped, notes))
    for variant in range(3):
        style = 3 if variant == 1 and choices and "句末可能不完整" in choices[-1][2] else variant
        prompt = _prompt(_source_text(src), terms, style, max(7, round(target_time * 5.2)))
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
        if (
            out["finish_reason"] == "length"
            or not text
            or units(text) == 0
            or "重复或多余解释" in notes
        ):
            continue
        rate = units(text) / max(0.5, target_time)
        penalty = 15 * len(notes) + max(0, rate - 5.75) * 1.2 + variant * 0.25
        choices.append((penalty, text, notes))
        if not notes and (rate < 6.25 or variant == 1):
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
            if i + 1 < len(cues) and re.match(
                r"^(?:is|are|of|was|were|and|but|or|to|so|which|that)\b", cues[i + 1].text
            ):
                continue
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


def _group_candidate(model, cues, terms=None):
    import html

    body = "\n".join(
        f"<s{i + 1}>{html.escape(_source_text(c.text), quote=False)}</s{i + 1}>"
        for i, c in enumerate(cues)
    )
    prompt = _prefix(terms) + (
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


def _reflow(cues, anchors, paragraph):
    """Fit one fluent sentence across its original timed clauses, losslessly.

    Tagged translations act as semantic anchors. Each boundary must be at a
    punctuation mark. Fall back if a line loses its numbers, negation,
    identifiers or no longer resembles its tagged anchor.
    """
    from rapidfuzz.fuzz import ratio

    def norm(s):
        return re.sub(r"[^\w]", "", s.lower())

    if not anchors or len(anchors) != len(cues) or not paragraph:
        return None
    stops = [
        m.end()
        for m in re.finditer(r"[，。！？；：、,.?!;:][”’」]*\s*", paragraph)
        if not re.search(
            r"[a-z0-9]\.[a-z0-9]", paragraph[max(0, m.start() - 1) : m.end() + 1], re.I
        )
    ]
    stops = [p for p in stops if p < len(paragraph)]
    if len(stops) < len(cues) - 1 or len(stops) > 42:
        return None
    states = {0: (0, [])}
    for n, (c, hint) in enumerate(zip(cues, anchors)):
        new = {}
        for pos, (score, rows) in states.items():
            for end in [len(paragraph)] if n == len(cues) - 1 else stops:
                if end <= pos:
                    continue
                part = paragraph[pos:end].strip()
                length = units(part)
                if length < max(1, units(hint) * 0.50) or length > units(hint) * 1.65 + 2:
                    continue
                if warnings(c.text, part):
                    continue
                # Preserve technical identifiers shared by the source & anchor.
                markers = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_.-]+", hint.lower()))
                if any(x in c.text.lower() and x not in part.lower() for x in markers):
                    continue
                same = ratio(norm(hint), norm(part)) / 100
                if same < 0.30:
                    continue
                rate = length * 1000 / max(500, c.length)
                cost = (
                    score
                    + 5 * (1 - same)
                    + 0.7 * max(0, rate - 6.2) ** 2
                    + abs(1 - length / max(1, units(hint)))
                )
                if end not in new or cost < new[end][0]:
                    new[end] = (cost, rows + [part])
        states = new
    if len(paragraph) not in states:
        return None
    selected = states[len(paragraph)][1]

    def burden(rows):
        return sum(
            max(0, units(v) * 1000 / max(500, c.length) - 6.2) ** 2 for v, c in zip(rows, cues)
        )

    return selected if burden(selected) <= burden(anchors) + 2 else None


def _fluent_group(model, cues, terms, anchors):
    if not anchors:
        return None
    source = " ".join(_source_text(c.text) for c in cues)
    source = re.sub(
        r"(?<!\b[A-Z])\.\s+(?=(?:and|but|or|is|are|were|was|which|that|to|of)\b)", " ", source
    )
    prompt = (
        _prefix(terms)
        + "请将以下文本翻译为简体中文。\n注意翻译的风格要严格符合〖简洁、地道的视频讲解，口语自然流畅〗\n\n"
        + source
    )
    choice = model.create_chat_completion(
        messages=[dict(role="user", content=prompt)],
        temperature=0.12,
        top_p=0.6,
        top_k=20,
        repeat_penalty=1.04,
        seed=43,
        max_tokens=640,
        stop=["<｜hy_place▁holder▁no▁2｜>"],
    )["choices"][0]
    if choice["finish_reason"] == "length":
        return anchors
    paragraph = compact(choice["message"]["content"] or "")
    return _reflow(cues, anchors, paragraph) or anchors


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
            terms = terms_for(_source_text(cue.text), glossary)
            if (
                same_shape
                and cue.text == old["en"][idx]["text"]
                and terms_for(_source_text(cue.text), old.get("terms", {})) == terms
            ):
                rows[idx] = Cue(cue.start, cue.end, old["auto"][idx]["text"])
                continue
            key = digest(
                VERSION,
                cue.text,
                terms,
                source_group,
                idx - group[0],
                max(7, round(cue.length * 0.0052)),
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
        if len(todo) == len(group) > 1:
            hints = {k: v for _, _, terms in todo.values() for k, v in terms.items()}
            members = [cues[j] for j in group]
            anchors = _group_candidate(engine, members, hints)
            suggestions = _fluent_group(engine, members, hints, anchors)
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
    glossary = suggest_terms(en) if job.cfg.get("auto_glossary") else job.cfg["glossary"]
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
