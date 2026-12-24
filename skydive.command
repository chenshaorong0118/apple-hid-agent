#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
root=$PWD
dir="$root/tools/skydive"
command -v uv >/dev/null || { echo "Install uv first / 请先安装 uv (https://docs.astral.sh/uv/)"; exit 1; }
runner=(uv run --no-project --python 3.12 --with-requirements "$dir/requirements.txt")

case "${1:-}" in
  --login|--logout|--account)
    op=${1#--}
    if [[ "$op" == account ]]; then op=status; fi
    exec "${runner[@]}" openai-skydive "$op" ;;
  --offline-test)
    py=${HUB_PYTHON:-"$root/.venv/bin/python"}
    [[ -x "$py" ]] || { echo 'Run uv sync first, or set HUB_PYTHON to an existing Hub interpreter.'; exit 1; }
    "${runner[@]}" python -B "$dir/verify_bundle.py"
    exec "${runner[@]}" python -B "$dir/verify.py" "$py" "$root/src" ;;
  --remote-voice)
    shift
    exec "${runner[@]}" python -B "$dir/linux_live.py" "$@" ;;
esac

if [[ "${1:-}" == --voice ]]; then
  for arg in "${@:2}"; do
    if [[ "$arg" == --relay ]]; then
      echo "Use ./skydive.command --remote-voice for split SSH relay mode." >&2
      exit 2
    fi
  done
fi

# Extract optional --port for SSH loopback forwarding (default 8765).
port=8765
prev=""
for arg in "$@"; do
  if [[ "$prev" == --port ]]; then
    port=$arg
    prev=""
  elif [[ "$arg" == --port ]]; then
    prev="--port"
  elif [[ "$arg" == --port=* ]]; then
    port=${arg#--port=}
  fi
done
if [[ ! "$port" =~ ^[0-9]+$ ]] || (( port < 1 || port > 65535 )); then
  echo "Invalid --port: $port" >&2
  exit 2
fi

# Optional existing SSH access. The local endpoint remains loopback-only.
target=${IPHONE_HUB_SSH:-}
if [[ -n "$target" && "${1:-}" != "--help" && "${1:-}" != "-h" ]]; then
  [[ "$target" != -* && "$target" != *[[:space:]]* ]] || exit 2
  tmp=$(mktemp -d /tmp/iphone-skydive.XXXXXXXX)
  sock=$tmp/ctrl
  cleanup() {
    ssh -S "$sock" -O exit "$target" 2>/dev/null || true
    rmdir "$tmp" 2>/dev/null || true
  }
  trap cleanup EXIT
  ssh -M -S "$sock" -fNT -o StrictHostKeyChecking=yes -o BatchMode=yes \
      -o ExitOnForwardFailure=yes -o ConnectTimeout=8 -o ServerAliveInterval=10 \
      -L "127.0.0.1:${port}:127.0.0.1:${port}" "$target"
fi

if [[ "${1:-}" == --voice ]]; then
  shift
  "${runner[@]}" python -B "$dir/live.py" "$@"
  exit 0
fi

if [[ $# == 0 ]]; then set -- --interactive; fi
"${runner[@]}" python -B "$dir/bridge.py" "$@"
