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

# HuBERT is not interchangeable with Facebook's generic HuBERT Base.
# RVC v2 expects the RVC-provided ContentVec 500-class checkpoint.
HUBERT_REPO="lj1995/VoiceConversionWebUI"
HUBERT_REVISION="1be9d36ece685661920e1a7cb36eb0437c1e5581"
HUBERT_DIR="$RVC_DIR/assets/hubert_base"
HUBERT_MARKER="$HUBERT_DIR/.cahngge-source-revision"

hubert_asset_is_valid() {
  [[ -f "$HUBERT_MARKER" ]] || return 1
  [[ "$(cat "$HUBERT_MARKER")" == "$HUBERT_REVISION" ]] || return 1
  [[ -s "$HUBERT_DIR/preprocessor_config.json" ]] || return 1
  [[ -s "$HUBERT_DIR/pytorch_model.bin" ]] || return 1
  "$ROOT/.venv-rvc/bin/python" - "$HUBERT_DIR/config.json" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
if not p.is_file():
    raise SystemExit(1)
try:
    c = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(1)
ok = (
    "HubertModelWithFinalProj" in c.get("architectures", [])
    and c.get("model_type") == "hubert"
    and c.get("hidden_size") == 768
    and c.get("num_hidden_layers") == 12
    and c.get("classifier_proj_size") == 256
)
raise SystemExit(0 if ok else 1)
PY
}

if ! hubert_asset_is_valid; then
  echo "Installing the RVC-specific ContentVec 500-class HuBERT checkpoint..."
  # Remove the previously downloaded generic Facebook HuBERT so it cannot be
  # silently reused. Download the exact RVC asset revision into assets/.
  rm -rf "$HUBERT_DIR"
  mkdir -p "$RVC_DIR/assets"
  HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}" "$ROOT/.venv-rvc/bin/python" - "$RVC_DIR/assets" "$HUBERT_REPO" "$HUBERT_REVISION" <<'PY'
import json, sys
from pathlib import Path
from huggingface_hub import snapshot_download

assets = Path(sys.argv[1])
repo_id = sys.argv[2]
revision = sys.argv[3]
snapshot_download(
    repo_id=repo_id,
    revision=revision,
    local_dir=str(assets),
    allow_patterns=[
        "hubert_base/config.json",
        "hubert_base/preprocessor_config.json",
        "hubert_base/pytorch_model.bin",
    ],
)
hubert = assets / "hubert_base"
config = json.loads((hubert / "config.json").read_text(encoding="utf-8"))
if (
    "HubertModelWithFinalProj" not in config.get("architectures", [])
    or config.get("model_type") != "hubert"
    or config.get("hidden_size") != 768
    or config.get("num_hidden_layers") != 12
    or config.get("classifier_proj_size") != 256
):
    raise SystemExit("Downloaded HuBERT config is not the expected RVC ContentVec 500-class checkpoint.")
for name in ("config.json", "preprocessor_config.json", "pytorch_model.bin"):
    path = hubert / name
    if not path.is_file() or path.stat().st_size == 0:
        raise SystemExit(f"Required RVC ContentVec asset missing or empty: {path}")
(hubert / ".cahngge-source-revision").write_text(revision + "\n", encoding="utf-8")
print(f"Verified RVC ContentVec checkpoint: {repo_id}@{revision}")
PY
fi

if [[ ! -s "$RVC_DIR/assets/rmvpe/rmvpe.pt" ]]; then
  echo "Downloading RMVPE weights..."
  mkdir -p "$RVC_DIR/assets/rmvpe"
  HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}" "$ROOT/.venv-rvc/bin/python" - "$RVC_DIR/assets/rmvpe" <<'PY'
import sys
from huggingface_hub import hf_hub_download
print(hf_hub_download(
    "lj1995/VoiceConversionWebUI",
    "rmvpe.pt",
    local_dir=sys.argv[1],
))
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

"$ROOT/.venv-rvc/bin/python" - "$RVC_DIR/assets/hubert_base/config.json" <<'PY'
import json, sys
from pathlib import Path
c = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if "HubertModelWithFinalProj" not in c.get("architectures", []) or c.get("classifier_proj_size") != 256:
    raise SystemExit("Invalid HuBERT: RVC requires ContentVec 500-class, not generic Facebook HuBERT.")
print("RVC HuBERT validated: ContentVec 500-class / 768-dim / 12-layer.")
PY

echo
echo "RVC runtime installed."
echo "Then, if you have confirmed the community model's usage terms, run:"
echo "  source .venv/bin/activate"
echo "  python scripts/download_mutsumi_rvc.py --accept-unofficial-model-terms"
echo
echo "The web app uses scripts/infer_mutsumi_rvc.py with the pinned Pallas-compatible RVC runtime."
echo "Default vocal separation uses Demucs hdemucs_mmi to match Pallas-Bot-AI."
echo "Optional PyMSS separation can be enabled with RVC_SEPARATOR=pymss."
