#!/usr/bin/env python3
"""Download the unofficial community Wakaba Mutsumi RVC v2 model.

The model card declares license=other and does not provide a standard license.
It also states that the model is not authorized or endorsed by the character,
performer, franchise, work, or related group. Review the model card and only
continue if you have independently confirmed that your intended use is lawful.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from huggingface_hub import hf_hub_download

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "data" / "models" / "wakaba-mutsumi"
REPO_ID = "TogetsuDo/mutsumi-rvc"
REVISION = "3b2640f10ba8a9774abf17c9f217df60f3e2b18b"
FILES = [
    (
        "mutsumi.pth",
        "988f7fddb83108d560c60993a6544062ac93c094934e3070a7a21650b22ceb9c",
        55223661,
    ),
    (
        "added_IVF345_Flat_nprobe_1_mutsumi_v2.index",
        "485866062b1ab31d3349fec176fc90fdb26ab07746151e7aaf3917f9c19dd28d",
        42553419,
    ),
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
for filename, expected_sha256, expected_size in FILES:
    print(f"Downloading {filename} ...")
    downloaded = Path(
        hf_hub_download(
            repo_id=REPO_ID,
            filename=filename,
            revision=REVISION,
            local_dir=str(DEST),
        )
    )
    if downloaded.stat().st_size != expected_size:
        downloaded.unlink(missing_ok=True)
        raise SystemExit(f"Unexpected file size for {filename}; refusing to use it.")
    hasher = hashlib.sha256()
    with downloaded.open("rb") as model_file:
        for chunk in iter(lambda: model_file.read(1024 * 1024), b""):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    if digest != expected_sha256:
        downloaded.unlink(missing_ok=True)
        raise SystemExit(f"SHA256 mismatch for {filename}; refusing to use it.")
    print(f"Verified SHA256: {digest}")
print(f"\nModel files saved under: {DEST}")
print("The web app will use this RVC model automatically after RVC runtime installation.")
