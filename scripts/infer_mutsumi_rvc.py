#!/usr/bin/env python3
"""Pallas-compatible offline inference for the Wakaba Mutsumi RVC v2 40k model.

The model card names Pallas-Bot-AI as its prepared runtime. This entry point follows
that runtime's loading path and validates the checkpoint/index before synthesis.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from backend.rvc_assets import validate_rvc_hubert_config

RVC_ROOT = Path(os.getenv("RVC_DIR", str(ROOT / "third_party" / "rvc"))).expanduser().resolve()


@dataclass
class InferConfig:
    device: str
    is_half: bool
    x_pad: int = 3
    x_query: int = 10
    x_center: int = 60
    x_max: int = 65
    cuda_graph: bool = False


def build_config() -> InferConfig:
    import torch

    if torch.cuda.is_available():
        memory_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
        return InferConfig(device="cuda:0", is_half=memory_gb >= 5.5)
    return InferConfig(
        device="cpu",
        is_half=False,
        x_pad=1,
        x_query=6,
        x_center=38,
        x_max=41,
    )


def prepare_runtime_assets() -> None:
    if not (RVC_ROOT / "infer" / "module" / "models.py").is_file():
        raise FileNotFoundError(
            f"RVC runtime is not the pinned Pallas-compatible checkout: {RVC_ROOT}"
        )
    hubert_dir = RVC_ROOT / "assets" / "hubert_base"
    rmvpe_file = RVC_ROOT / "assets" / "rmvpe" / "rmvpe.pt"
    required_hubert = ("config.json", "preprocessor_config.json", "pytorch_model.bin")
    missing = [name for name in required_hubert if not (hubert_dir / name).is_file()]
    if missing:
        raise FileNotFoundError(
            "HuBERT assets are incomplete: "
            + ", ".join(missing)
            + f" (expected under {hubert_dir})"
        )
    try:
        validate_rvc_hubert_config(hubert_dir / "config.json")
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            "The installed HuBERT is not the RVC ContentVec 500-class checkpoint. "
            "Do not use facebook/hubert-base-ls960; reinstall from "
            "lj1995/VoiceConversionWebUI/hubert_base. Details: " + str(exc)
        ) from exc
    if not rmvpe_file.is_file():
        raise FileNotFoundError(f"RMVPE weights are missing: {rmvpe_file}")
    os.environ["rmvpe_root"] = str(rmvpe_file.parent)
    os.environ.setdefault("weight_root", str(RVC_ROOT / "assets" / "weights"))
    if str(RVC_ROOT) not in sys.path:
        sys.path.insert(0, str(RVC_ROOT))
    os.chdir(RVC_ROOT)


def load_rvc_net(model_path: Path, config: InferConfig):
    import torch
    from infer.module.models import (
        SynthesizerTrnMs256NSFsid,
        SynthesizerTrnMs256NSFsid_nono,
        SynthesizerTrnMs768NSFsid,
        SynthesizerTrnMs768NSFsid_nono,
    )

    checkpoint = torch.load(
        str(model_path),
        map_location="cpu",
        weights_only=False,
    )
    if not isinstance(checkpoint, dict) or "config" not in checkpoint or "weight" not in checkpoint:
        raise ValueError("RVC checkpoint is missing config/weight metadata.")

    target_sr = int(checkpoint["config"][-1])
    version = str(checkpoint.get("version", "v1"))
    if_f0 = int(checkpoint.get("f0", 1))
    if version != "v2" or target_sr != 40000 or if_f0 != 1:
        raise ValueError(
            "The downloaded Mutsumi checkpoint does not match its model card: "
            f"expected RVC v2 / 40 kHz / F0, got version={version}, "
            f"sample_rate={target_sr}, f0={if_f0}."
        )

    weights = checkpoint["weight"]
    if "emb_g.weight" not in weights:
        raise ValueError("RVC checkpoint has no speaker embedding (emb_g.weight).")
    speaker_count = int(weights["emb_g.weight"].shape[0])
    config_values = list(checkpoint["config"])
    config_values[-3] = speaker_count

    model_classes = {
        ("v1", 1): SynthesizerTrnMs256NSFsid,
        ("v1", 0): SynthesizerTrnMs256NSFsid_nono,
        ("v2", 1): SynthesizerTrnMs768NSFsid,
        ("v2", 0): SynthesizerTrnMs768NSFsid_nono,
    }
    model_class = model_classes[(version, if_f0)]
    net_g = model_class(*config_values, is_half=config.is_half)
    del net_g.enc_q
    net_g.load_state_dict(weights, strict=False)
    net_g.eval().to(config.device)
    net_g = net_g.half() if config.is_half else net_g.float()
    return net_g, target_sr, if_f0, version, speaker_count


def validate_index(index_path: Path, index_rate: float) -> None:
    if index_rate == 0:
        return
    if not index_path.is_file():
        raise FileNotFoundError(
            f"Index retrieval is enabled ({index_rate}) but the matching added index is missing: {index_path}"
        )
    import faiss

    index = faiss.read_index(str(index_path))
    if int(index.d) != 768 or int(index.ntotal) <= 0:
        raise ValueError(
            "The Mutsumi RVC v2 index is invalid: "
            f"expected non-empty 768-dimensional FAISS index, got d={index.d}, ntotal={index.ntotal}."
        )


def write_audio(path: Path, sample_rate: int, audio) -> None:
    import numpy as np
    import soundfile as sf

    path.parent.mkdir(parents=True, exist_ok=True)
    samples = np.asarray(audio)
    if samples.ndim != 1 or samples.size == 0:
        raise ValueError(f"RVC returned an invalid audio shape: {samples.shape}")
    if samples.dtype != np.int16:
        raise TypeError(f"RVC Pipeline should return int16 PCM, got {samples.dtype}")
    if not np.isfinite(samples).all():
        raise ValueError("RVC returned non-finite audio samples.")
    # Pipeline.pipeline() returns int16 PCM. Match Pallas' WAV serialization.
    sf.write(str(path), samples, int(sample_rate), format="WAV", subtype="PCM_16")


def run_inference(args: argparse.Namespace) -> None:
    import numpy as np
    prepare_runtime_assets()
    from infer.audio import load_audio
    from infer.hubert import load_hubert_model
    from infer.vc.pipeline import Pipeline

    if not args.model.is_file():
        raise FileNotFoundError(f"RVC model not found: {args.model}")
    if not args.input.is_file():
        raise FileNotFoundError(f"Input vocal file not found: {args.input}")
    if not -12 <= args.pitch <= 12:
        raise ValueError("Pitch shift must be between -12 and +12 semitones.")
    if not 0 <= args.index_rate <= 1:
        raise ValueError("Index rate must be between 0 and 1.")
    if not 0 <= args.protect <= 0.5:
        raise ValueError("Protect must be between 0 and 0.5.")
    if not 0 <= args.rms_mix_rate <= 1:
        raise ValueError("RMS mix rate must be between 0 and 1.")

    validate_index(args.index, args.index_rate)
    config = build_config()
    net_g, target_sr, if_f0, version, speaker_count = load_rvc_net(args.model, config)
    if not 0 <= args.speaker_id < speaker_count:
        raise ValueError(
            f"Speaker ID {args.speaker_id} is invalid; this checkpoint has {speaker_count} speaker(s)."
        )

    audio = load_audio(str(args.input), 16000)
    if audio.size == 0 or not np.isfinite(audio).all():
        raise ValueError("Input vocal audio is empty or contains non-finite samples.")
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-5:
        raise ValueError("Input vocal audio is effectively silent; refusing RVC inference.")
    audio_max = peak / 0.95
    if audio_max > 1:
        audio = audio / audio_max

    hubert = load_hubert_model(config.device, config.is_half)
    timings = [0.0, 0.0, 0.0]
    index_path = str(args.index) if args.index_rate > 0 else ""
    inputs = (
        hubert,
        net_g,
        args.speaker_id,
        audio,
        timings,
        args.pitch,
        args.f0_method,
        index_path,
        args.index_rate if index_path else 0.0,
        if_f0,
        target_sr,
        args.resample_sr,
        args.rms_mix_rate,
        version,
        args.protect,
    )
    output_sr = (
        args.resample_sr
        if args.resample_sr >= 16000 and args.resample_sr != target_sr
        else target_sr
    )
    if getattr(args, "artifact_guard", True) and args.f0_method == "rmvpe":
        from backend.rvc_guard import GuardedPitch

        class GuardedPipeline(GuardedPitch, Pipeline):
            pass

        converted = GuardedPipeline(target_sr, config).render(output_sr, *inputs)
    else:
        converted = Pipeline(target_sr, config).pipeline(*inputs)
    write_audio(args.output, output_sr, converted)
    print(
        "RVC inference complete: "
        f"version={version}, model_sr={target_sr}, speaker_id={args.speaker_id}, "
        f"index_rate={args.index_rate}, protect={args.protect}, "
        f"rms_mix_rate={args.rms_mix_rate}, timings={timings}, output={args.output}"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pallas-compatible Mutsumi RVC v2 40k inference.")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--speaker-id", type=int, default=0)
    parser.add_argument("--pitch", type=int, default=0)
    parser.add_argument("--f0-method", choices=("rmvpe", "pm", "fcpe"), default="rmvpe")
    parser.add_argument(
        "--artifact-guard", action=argparse.BooleanOptionalAction, default=True,
        help="Local high-note and unvoiced repair (RMVPE only); disable for baseline.",
    )
    parser.add_argument("--index-rate", type=float, default=0.55)
    parser.add_argument("--protect", type=float, default=0.40)
    parser.add_argument("--rms-mix-rate", type=float, default=0.25)
    parser.add_argument("--resample-sr", type=int, default=0)
    return parser.parse_args()


if __name__ == "__main__":
    run_inference(parse_args())
