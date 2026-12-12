#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3.12}"
RVC_DIR="${RVC_DIR:-$ROOT/third_party/rvc}"
# The Mutsumi model card names Pallas-Bot-AI as its prepared runtime.
# Pin the same RVC submodule revision used by that runtime.
RVC_COMMIT="4338f12c3c28c80b3ac015e2d0df66c41592746d"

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
  # shellcheck source=scripts/lib_git.sh
  source "$ROOT/scripts/lib_git.sh"
  clone_with_mirror https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI.git "$RVC_DIR"
fi

if [[ -n "$(git -C "$RVC_DIR" status --porcelain --untracked-files=no)" ]]; then
  echo "RVC checkout has tracked local modifications; refusing to overwrite them." >&2
  echo "Review $RVC_DIR, commit or back up local changes, then rerun this installer." >&2
  exit 1
fi

echo "Pinning RVC runtime to Pallas-compatible commit $RVC_COMMIT ..."
git -C "$RVC_DIR" fetch --depth 1 origin "$RVC_COMMIT"
git -C "$RVC_DIR" checkout --detach "$RVC_COMMIT"

for required in infer/module/models.py infer/vc/pipeline.py infer/hubert.py requirments_cu128_py312.txt; do
  if [[ ! -f "$RVC_DIR/$required" ]]; then
    echo "Pinned RVC runtime is incomplete: $required" >&2
    exit 1
  fi
done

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

# RVC 推理入口从仓库根目录导入 infer.*；将其加入独立 Python 环境的 sys.path。
RVC_SITE="$("$ROOT/.venv-rvc/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
printf '%s\n' "$RVC_DIR" > "$RVC_SITE/cahngge_rvc.pth"

# HuBERT 与 RMVPE 是推理必需资产；不允许下载失败后仍把部署标记为成功。
if [[ ! -f "$RVC_DIR/assets/hubert_base/config.json" \
   || ! -f "$RVC_DIR/assets/hubert_base/preprocessor_config.json" \
   || ! -f "$RVC_DIR/assets/hubert_base/pytorch_model.bin" \
   || ! -f "$RVC_DIR/assets/rmvpe/rmvpe.pt" ]]; then
  echo "Downloading RVC runtime assets (HuBERT + RMVPE) via HuggingFace mirror..."
  mkdir -p "$RVC_DIR/assets/hubert_base" "$RVC_DIR/assets/rmvpe"
  HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}" "$ROOT/.venv-rvc/bin/python" - "$RVC_DIR/assets" <<'PY'
import os, sys
from huggingface_hub import hf_hub_download, snapshot_download

root = sys.argv[1]
snapshot_download(
    "facebook/hubert-base-ls960",
    local_dir=os.path.join(root, "hubert_base"),
    allow_patterns=["config.json", "preprocessor_config.json", "pytorch_model.bin"],
)
print("rmvpe:", hf_hub_download("lj1995/VoiceConversionWebUI", "rmvpe.pt", local_dir=os.path.join(root, "rmvpe")))
PY
fi

for required in \
  "$RVC_DIR/assets/hubert_base/config.json" \
  "$RVC_DIR/assets/hubert_base/preprocessor_config.json" \
  "$RVC_DIR/assets/hubert_base/pytorch_model.bin" \
  "$RVC_DIR/assets/rmvpe/rmvpe.pt"; do
  if [[ ! -s "$required" ]]; then
    echo "Required RVC inference asset is missing or empty: $required" >&2
    exit 1
  fi
done

echo
echo "RVC runtime installed."
echo "Then, if you have confirmed the community model's usage terms, run:"
echo "  source .venv/bin/activate"
echo "  python scripts/download_mutsumi_rvc.py --accept-unofficial-model-terms"
echo
echo "The web app uses scripts/infer_mutsumi_rvc.py with the pinned Pallas-compatible RVC runtime."
echo "Default vocal separation uses Demucs hdemucs_mmi to match Pallas-Bot-AI."
echo "Optional PyMSS separation can be enabled with RVC_SEPARATOR=pymss."
