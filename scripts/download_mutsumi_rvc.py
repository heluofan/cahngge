#!/usr/bin/env python3
"""Download the unofficial community Wakaba Mutsumi RVC v2 model.

The model card declares license=other and does not provide a standard license.
It also states that the model is not authorized or endorsed by the character,
performer, franchise, work, or related group. Review the model card and only
continue if you have independently confirmed that your intended use is lawful.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from huggingface_hub import hf_hub_download

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "data" / "models" / "wakaba-mutsumi"
REPO_ID = "TogetsuDo/mutsumi-rvc"
FILES = [
    "mutsumi.pth",
    "added_IVF345_Flat_nprobe_1_mutsumi_v2.index",
]

parser = argparse.ArgumentParser()
parser.add_argument(
    "--accept-unofficial-model-terms",
    action="store_true",
    help="Acknowledge that this is an unofficial community model with license=other.",
)
args = parser.parse_args()

if not args.accept_unofficial_model_terms:
    raise SystemExit(
        "Not downloaded. Review https://huggingface.co/TogetsuDo/mutsumi-rvc "
        "and rerun with --accept-unofficial-model-terms only if you have confirmed "
        "your intended use is lawful."
    )

DEST.mkdir(parents=True, exist_ok=True)
print("WARNING: unofficial community model; license is listed as 'other'.")
print("Do not redistribute it or present generated audio as an official performance.")
for filename in FILES:
    print(f"Downloading {filename} ...")
    hf_hub_download(repo_id=REPO_ID, filename=filename, local_dir=str(DEST))
print(f"\nModel files saved under: {DEST}")
print("The web app will use this RVC model automatically after RVC runtime installation.")
