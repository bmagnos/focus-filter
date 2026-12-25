#!/usr/bin/env bash
# Runs on the rented machine (started by mega/remote.ps1): installs what's needed,
# proves the whole pipeline works in a couple of minutes, then does the real run.
#   bash mega/go.sh NAME PRESET [more sweep.py options]
set -euo pipefail
cd "$(dirname "$0")/.."
NAME=${1:-run1}; PRESET=${2:-mega}; shift $(( $# < 2 ? $# : 2 ))
mkdir -p mega/runs
say() { echo "[$(date +%H:%M:%S)] $*"; }
trap 'say "STOPPED: failed at line $LINENO (see above)"' ERR

exec 9> mega/runs/.lock
flock -n 9 || { say "A run is already going on this machine."; exit 1; }

say "Machine: $(nproc) CPU cores, $(free -g | awk '/Mem:/{print $2}') GB memory, $(df -BG --output=avail . | tail -1 | tr -d ' ') disk free"
command -v nvidia-smi > /dev/null || { say "No NVIDIA GPU driver here. Rent a machine with NVIDIA GPUs."; exit 1; }
nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv,noheader

if [ ! -x .venv/bin/python ] || ! cmp -s mega/requirements-mega.txt .venv/installed.txt; then
    say "Installing Python and PyTorch (a few GB, a few minutes)..."
    export UV_INSTALL_DIR="$PWD/.uv" UV_NO_MODIFY_PATH=1 UV_CACHE_DIR="$PWD/.uv/cache" UV_PYTHON_INSTALL_DIR="$PWD/.uv/python"
    UV=$(command -v uv || true)   # many images have it already
    [ -n "$UV" ] || { [ -x .uv/uv ] || curl -LsSf https://astral.sh/uv/0.14.0/install.sh | sh; UV=.uv/uv; }
    "$UV" venv --clear --python 3.13 .venv
    "$UV" pip install --python .venv/bin/python --only-binary :all: -r mega/requirements-mega.txt
    rm -rf .uv/cache
    cp mega/requirements-mega.txt .venv/installed.txt
fi
PY=.venv/bin/python
$PY - <<'PYEOF'
import sys, torch
if not torch.cuda.is_available():
    sys.exit(f"PyTorch {torch.__version__} can't use the GPU: the driver is probably too old for CUDA "
             f"{torch.version.cuda}. Pick a machine image with a newer driver.")
print(f"PyTorch {torch.__version__}, CUDA {torch.version.cuda}, {torch.cuda.device_count()} GPU(s) usable")
PYEOF

if [ ! -f mega/runs/.smoke-ok ]; then
    say "Quick test of every step before the real run..."
    rm -rf mega/runs/smoke
    $PY mega/sweep.py --name smoke --preset smoke --batch 32
    touch mega/runs/.smoke-ok
fi
say "Starting the real run: $NAME ($PRESET)"
$PY mega/sweep.py --name "$NAME" --preset "$PRESET" "$@"
say "Finished. Fetch the results, then shut this machine down so it stops costing money."
