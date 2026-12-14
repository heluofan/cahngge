#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ ! -f .env ]]; then
  echo "Missing .env. Run bash scripts/install.sh first." >&2
  exit 1
fi
if [[ ! -d .venv ]]; then
  echo "Missing .venv. Run bash scripts/install.sh first." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a
source .venv/bin/activate

BIND_HOST="${BIND_HOST:-127.0.0.1}"
PORT="${PORT:-8088}"
GPU_ID="${GPU_ID:-2}"
if [[ ! "$GPU_ID" =~ ^[0-9]+$ ]]; then
  echo "GPU_ID must be a physical NVIDIA GPU index (for example 2)." >&2
  exit 1
fi
export CUDA_VISIBLE_DEVICES="$GPU_ID"

echo "Starting Anime Voice Cover API on ${BIND_HOST}:${PORT}"
echo "Physical GPU: ${GPU_ID} (visible to the app as cuda:0)"
echo "Workspace: ${WORKSPACE_ROOT:-$ROOT/data/workspace}"
exec uvicorn backend.app:app --host "$BIND_HOST" --port "$PORT" --workers 1
