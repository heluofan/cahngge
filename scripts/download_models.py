#!/usr/bin/env python3
"""Prefetch the generic Seed-VC singing model and its inference dependencies.

This downloads only generic, publicly released model components. It does not
download character-specific voice data or reference recordings.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEEDVC_DIR = Path(os.getenv("SEEDVC_DIR", str(ROOT / "third_party" / "seed-vc"))).resolve()
if not (SEEDVC_DIR / "inference.py").is_file():
    raise SystemExit("Seed-VC is missing. Run bash scripts/install.sh first.")

os.environ["HF_HUB_CACHE"] = str(SEEDVC_DIR / "checkpoints" / "hf_cache")

from huggingface_hub import hf_hub_download, snapshot_download  # noqa: E402

downloads = [
    (
        "Plachta/Seed-VC",
        "DiT_seed_v2_uvit_whisper_base_f0_44k_bigvgan_pruned_ft_ema_v2.pth",
    ),
    (
        "Plachta/Seed-VC",
        "config_dit_mel_seed_uvit_whisper_base_f0_44k.yml",
    ),
    ("lj1995/VoiceConversionWebUI", "rmvpe.pt"),
    ("funasr/campplus", "campplus_cn_common.bin"),
]

print("Prefetching Seed-VC singing checkpoint and supporting files...")
for repo_id, filename in downloads:
    print(f"\n[{repo_id}] {filename}")
    hf_hub_download(repo_id=repo_id, filename=filename)

print("\nPrefetching Whisper-small encoder...")
snapshot_download(repo_id="openai/whisper-small")

print("\nPrefetching BigVGAN 44.1 kHz vocoder...")
snapshot_download(repo_id="nvidia/bigvgan_v2_44khz_128band_512x")

print("\nModel prefetch complete. The first conversion can now start without these initial downloads.")
