"""Self-contained, serverless companion for the finished video and subtitles."""

import json
from pathlib import Path

from .common import Job, read, write_text


def make_page(job: Job):
    report = read(job.path / "review.json")
    data = {
        "name": job.source.name,
        "length": job.duration,
        "rows": [
            {
                "a": row["start"],
                "b": row["end"],
                "end": row["speech_end"],
                "en": row["english"],
                "zh": row["chinese"],
                "flags": row["notes"],
                "evidence": row.get("translation_checks", []),
                "spoken": row["spoken"],
                "heard": row["qc"].get("transcript", ""),
                "speed": row["speed"],
            }
            for row in report["lines"]
        ],
    }
    encoded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")
    template = Path(__file__).with_name("review.html").read_text(encoding="utf-8")
    formatter = Path(__file__).with_name("srt_export.js").read_text(encoding="utf-8")
    content = template.replace("/*LECTUREDUB_ZH_FORMAT*/", formatter).replace(
        "/*LECTUREDUB_ZH_DATA*/", encoded
    )
    dest = job.path / "review.html"
    if not dest.exists() or dest.read_bytes() != content.encode():
        write_text(dest, content)
