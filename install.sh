#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
unset PYTHONHOME PYTHONPATH
export PYTHONNOUSERSITE=1 PIP_CACHE_DIR="$PWD/work/cache/pip" UV_CACHE_DIR="$PWD/work/cache/uv"
export TMPDIR="$PWD/work/tmp" XDG_CACHE_HOME="$PWD/work/cache" UV_HTTP_TIMEOUT=180 UV_HTTP_RETRIES=5
mkdir -p "$TMPDIR" "$PIP_CACHE_DIR" "$UV_CACHE_DIR"
backend=cuda
mirror=()
usage() { echo '用法 ./install.sh [--cpu] [--cn] 或 ./install.sh --verify' >&2; exit 2; }
for arg in "$@"; do
    case "$arg" in
        --cpu) backend=cpu ;;
        --cn) mirror=(--cn) ;;
        --verify) [[ $# == 1 ]] || usage ;;
        *) usage ;;
    esac
done
if ! /usr/bin/setpriv --pdeathsig KILL -- /usr/bin/true; then
    echo '需要 util-linux 的 setpriv 支持父进程退出通知。' >&2
    exit 1
fi
exec 8>>work/dub.lock
if ! flock -n 8; then
    echo '项目正在运行任务或安装，请结束后再试。' >&2
    exit 1
fi
python3 - "$backend" <<'PY'
import platform,sys
if sys.version_info[:2] != (3, 12) or platform.machine() != "x86_64" or sys.platform != "linux":
    sys.exit("固定的运行库适用于 Linux x86_64 和 Python 3.12。")
if sys.argv[1] == "cpu":
    libc, version = platform.libc_ver()
    if libc != "glibc" or tuple(map(int, version.split(".")[:2])) < (2, 38):
        sys.exit("audio.cpp CPU 运行库需要 glibc 2.38 或更新版本。")
PY
if [[ "${1:-}" == "--verify" ]]; then
    if [[ ! -x .venv/bin/python || ! -x .venv/bin/uv ]]; then
        echo "项目环境不完整，请先运行 ./install.sh。" >&2
        exit 1
    fi
    .venv/bin/python scripts/assets.py --verify --groups models
    .venv/bin/uv pip check --offline --python .venv/bin/python
else
    if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
    idx=()
    if (( ${#mirror[@]} )); then idx=(--index-url https://pypi.tuna.tsinghua.edu.cn/simple); fi
    .venv/bin/python -m pip install --disable-pip-version-check "${idx[@]}" --require-hashes --no-deps --only-binary=:all: -r bootstrap.lock
    groups=(tools "$backend" models)
    if [[ ! -r /mnt/c/Windows/Fonts/msyhbd.ttc || ! -r /mnt/c/Windows/Fonts/seguisb.ttf || "${LECTUREDUB_ZH_OPEN_FONTS:-0}" == 1 ]]; then
        groups+=(fonts)
    fi
    if [[ "$backend" == cuda && "${LECTUREDUB_ZH_CPU_MT:-0}" != 1 ]]; then groups+=(mt-gpu); fi
    .venv/bin/python scripts/assets.py --install "${mirror[@]}" --groups "${groups[@]}"
fi
.venv/bin/python -m lecturedub_zh.doctor
