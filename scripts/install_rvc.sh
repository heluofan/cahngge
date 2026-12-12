#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3.12}"
RVC_DIR="${RVC_DIR:-$ROOT/third_party/rvc}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    echo "Run scripts/install.sh first to create the main Python environment." >&2
    exit 1
  fi
  echo "Python 3.12 not found; bootstrapping it with uv in the project environment."
  "$ROOT/.venv/bin/python" -m pip install --upgrade uv
  UV_BIN="$ROOT/.venv/bin/uv"
  "$UV_BIN" python install 3.12
  PYTHON_BIN="$("$UV_BIN" python find 3.12)"
  if [[ ! -x "$PYTHON_BIN" ]]; then
    echo "Could not locate the managed Python 3.12 runtime." >&2
    exit 1
  fi
fi

mkdir -p third_party
if [[ ! -d "$RVC_DIR/.git" ]]; then
  git clone --depth 1 https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI.git "$RVC_DIR"
else
  echo "RVC checkout already exists; leaving it unchanged."
fi

if [[ ! -d .venv-rvc ]]; then
  "$PYTHON_BIN" -m venv .venv-rvc
fi
source .venv-rvc/bin/activate
python -m pip install --upgrade pip setuptools wheel

python -m pip install \
  "torch==2.7.1+cu128" \
  "torchaudio==2.7.1+cu128" \
  --index-url https://download.pytorch.org/whl/cu128 \
  --extra-index-url https://pypi.org/simple

python -m pip install -r "$RVC_DIR/requirments_cu128_py312.txt"

python - <<'PY'
import torch
print("RVC PyTorch:", torch.__version__)
print("CUDA:", torch.version.cuda)
print("CUDA available:", torch.cuda.is_available())
if torch.cuda.is_available():
    print("GPU:", torch.cuda.get_device_name(0))
PY

echo
echo "RVC runtime installed."
echo "Then, if you have confirmed the community model's usage terms, run:"
echo "  source .venv/bin/activate"
echo "  python scripts/download_mutsumi_rvc.py --accept-unofficial-model-terms"
echo
echo "The main web app uses .venv-rvc/bin/python for the RVC engine."
