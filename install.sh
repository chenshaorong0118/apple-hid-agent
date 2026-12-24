#!/usr/bin/env bash
set -euo pipefail

die() { printf '%s\n' "$*" >&2; exit 1; }
checkout() { [[ -f "$1/pyproject.toml" && -d "$1/src/iphone_hub" ]]; }

main() {
    local dir='' extra=mcp tool
    unset CDPATH
    while (($#)); do
        case "$1" in
            --all) extra=all ;;
            --dir)
                [[ $# -ge 2 && -n ${2:-} && $2 != -* ]] || die 'Expected --dir <path>'
                dir=$2
                shift ;;
            *) die 'Usage: bash install.sh [--all] [--dir <path>]' ;;
        esac
        shift
    done

    local root=$PWD
    while [[ $root != / ]] && ! checkout "$root"; do
        root=$(dirname -- "$root")
    done
    if checkout "$root" && [[ -z $dir || $dir -ef $root ]]; then
        cd -- "$root"
    else
        dir=${dir:-"$HOME/apple-hid-agent"}
        command -v git >/dev/null || die 'Install git and retry.'
        if [[ -e $dir/.git ]]; then
            checkout "$dir" || die 'Target is not an apple-hid-agent checkout.'
            local changes
            changes=$(git -C "$dir" status --porcelain)
            [[ -z $changes ]] || die 'Target has uncommitted changes. Run bash install.sh inside it to use it as-is.'
            git -C "$dir" pull --ff-only
        else
            git clone https://github.com/chenshaorong0118/apple-hid-agent.git "$dir"
        fi
        cd -- "$dir"
    fi
    checkout . || die 'Missing apple-hid-agent sources.'

    if ! command -v uv >/dev/null; then
        command -v curl >/dev/null || die 'Install curl or uv and retry.'
        curl -fsSL https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
        export PATH="$HOME/.local/bin:$PATH"
        command -v uv >/dev/null || die 'Add uv to PATH and retry.'
    fi
    # The retired OCR extra installed both distributions into the same cv2/
    # directory. Removing opencv-python can unlink the retained wheel's files.
    local venv=${UV_PROJECT_ENVIRONMENT:-.venv} py
    py="$venv/bin/python"
    [[ -x $py ]] || py="$venv/Scripts/python.exe"
    if [[ -x $py ]] && "$py" -I -c '
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
try:
    version("opencv-python")
except PackageNotFoundError:
    version("opencv-python-headless")
    spec = find_spec("cv2")
    if spec is not None and spec.loader is not None:
        raise SystemExit(1)
' 2>/dev/null; then
        uv sync --locked --extra "$extra" --reinstall-package opencv-python-headless
    else
        uv sync --locked --extra "$extra"
    fi
    if [[ ! -e .env && ! -L .env && -f .env.example ]]; then
        (umask 077; set -C; cat .env.example > .env)
    fi

    for tool in uxplay gst-launch-1.0; do
        command -v "$tool" || printf 'Missing: %s\n' "$tool"
    done
    local ports=(/dev/serial/by-id/*)
    if [[ -e ${ports[0]} ]]; then
        printf 'Serial: %s\n' "${ports[@]}"
    else
        echo 'No serial device found under /dev/serial/by-id/'
    fi
    printf 'In two terminals, each from %q, run:\n' "$PWD"
    echo 'bash scripts/uxplay-runner.sh'
    echo 'uv run --no-sync hub serve'
    echo 'Open http://127.0.0.1:8765/ for Quick Setup.'
}

main "$@" </dev/null
