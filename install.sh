#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
unset PYTHONHOME PYTHONPATH
export PYTHONNOUSERSITE=1 PIP_CACHE_DIR="$PWD/work/cache/pip" UV_CACHE_DIR="$PWD/work/cache/uv"
export TMPDIR="$PWD/work/tmp" XDG_CACHE_HOME="$PWD/work/cache" UV_HTTP_TIMEOUT=180 UV_HTTP_RETRIES=5
mkdir -p "$TMPDIR" "$PIP_CACHE_DIR" "$UV_CACHE_DIR"
python3 - <<'PY'
import platform,sys
if sys.version_info[:2] != (3, 12) or platform.machine() != "x86_64" or sys.platform != "linux":
    sys.exit("固定的 CUDA wheel 适用于 Linux x86_64 和 Python 3.12。")
PY
if [[ "${1:-}" == "--verify" ]]; then
    .venv/bin/python scripts/assets.py --verify --groups models
    .venv/bin/uv pip check --python .venv/bin/python
else
    if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--cn" ) ]]; then
        echo '用法 ./install.sh [--cn | --verify]' >&2
        exit 2
    fi
    if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
    if [[ ! -x .venv/bin/uv ]]; then
        idx=()
        if [[ "${1:-}" == "--cn" ]]; then idx=(--index-url https://pypi.tuna.tsinghua.edu.cn/simple); fi
        .venv/bin/python -m pip install --disable-pip-version-check "${idx[@]}" uv==0.14.0
    fi
    groups=(tools cuda models)
    if [[ "${LOCALDUB_CPU_MT:-0}" != 1 ]]; then groups+=(mt-gpu); fi
    if [[ "${LOCALDUB_CPU_SPEECH:-0}" != 1 ]]; then groups+=(asr-gpu); fi
    .venv/bin/python scripts/assets.py --install "$@" --groups "${groups[@]}"
fi
.venv/bin/python -m localdub.doctor
