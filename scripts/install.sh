#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v git >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    SUDO=""
    if [[ "${EUID}" -ne 0 ]]; then SUDO="sudo"; fi
    $SUDO apt-get update
    $SUDO apt-get install -y ffmpeg git build-essential libsndfile1 python3-venv python3-dev
  else
    echo "Please install FFmpeg, Git, build-essential and libsndfile manually." >&2
    exit 1
  fi
fi

PYTHON_BIN="${PYTHON_BIN:-}"
if [[ -z "$PYTHON_BIN" ]]; then
  for candidate in python3.10 python3.11 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      version="$("$candidate" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
      if [[ "$version" == "3.10" || "$version" == "3.11" || "$version" == "3.12" ]]; then
        PYTHON_BIN="$candidate"
        break
      fi
    fi
  done
fi

if [[ -z "$PYTHON_BIN" ]]; then
  echo "Python 3.10, 3.11 or 3.12 is required. Set PYTHON_BIN to its executable." >&2
  exit 1
fi

echo "Using $("$PYTHON_BIN" --version)"
if [[ ! -d .venv ]]; then
  "$PYTHON_BIN" -m venv .venv
fi
source .venv/bin/activate
python -m pip install --upgrade pip setuptools wheel

TORCH_INDEX_URL="${TORCH_INDEX_URL:-https://download.pytorch.org/whl/cu128}"
TORCH_VERSION="${TORCH_VERSION:-2.7.1}"
VISION_VERSION="${VISION_VERSION:-0.22.1}"

python -m pip install \
  "torch==${TORCH_VERSION}" \
  "torchvision==${VISION_VERSION}" \
  "torchaudio==${TORCH_VERSION}" \
  --index-url "$TORCH_INDEX_URL"

python -m pip install -r requirements.txt

mkdir -p third_party data/profiles/wakaba-mutsumi data/jobs data/tmp data/workspace/outputs

touch .env
if ! grep -q '^API_TOKEN=.' .env; then
  API_TOKEN_VALUE="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
  printf 'API_TOKEN=%s\\n' "$API_TOKEN_VALUE" >> .env
  echo "Generated a new private API token."
fi
if ! grep -q '^WORKSPACE_ROOT=' .env; then
  printf 'WORKSPACE_ROOT=%s\\n' "$ROOT/data/workspace" >> .env
fi
if ! grep -q '^CORS_ORIGINS=' .env; then
  printf 'CORS_ORIGINS=https://heluofan.github.io,http://localhost:8080,http://127.0.0.1:8080\\n' >> .env
fi
chmod 600 .env
echo "Private .env configuration is ready; existing values are preserved."

if [[ ! -d third_party/seed-vc/.git ]]; then
  git clone --depth 1 https://github.com/Plachtaa/seed-vc.git third_party/seed-vc
else
  echo "Seed-VC checkout already exists; leaving it unchanged."
fi

grep -Ev '^(torch|torchvision|torchaudio|gradio|FreeSimpleGUI|sounddevice|modelscope|funasr)([[:space:]=<>!]|$)' \
  third_party/seed-vc/requirements.txt > /tmp/cahngge-seedvc-requirements.txt
python -m pip install -r /tmp/cahngge-seedvc-requirements.txt
python -m pip install demucs

echo
echo "=== Runtime check ==="
python - <<'PY'
import torch
print("PyTorch:", torch.__version__)
print("CUDA build:", torch.version.cuda)
print("CUDA available:", torch.cuda.is_available())
if torch.cuda.is_available():
    for i in range(torch.cuda.device_count()):
        print(f"GPU {i}: {torch.cuda.get_device_name(i)}")
else:
    print("WARNING: CUDA is not available; conversion will be very slow on CPU.")
PY

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "FFmpeg was not found after installation." >&2
  exit 1
fi

echo
echo "Install complete."
echo "Start the protected GPU API with:"
echo "  bash scripts/start_server.sh"
echo
echo "Copy this API token into the web app's Server Settings:"
echo "--------------------------------------------------------"
sed -n 's/^API_TOKEN=//p' .env
echo "--------------------------------------------------------"
echo
echo "IMPORTANT: expose the API through HTTPS (reverse proxy); do not publish port 8088 directly."
echo
echo "The generic Seed-VC SVC checkpoint and its encoder/vocoder assets are fetched"
echo "from their upstream model repositories on the first conversion. No character"
echo "voice sample or identity-specific model is bundled."
