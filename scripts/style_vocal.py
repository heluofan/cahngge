#!/usr/bin/env python3
"""Optional CPU vocal styling; preserve the RVC raw stem and nominal pitch/time.
Praat Change gender: https://praat.org/manual/Sound__Change_gender___.html
"""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from backend.voice_style import VoiceStyle


def style_vocal(source: Path, output: Path, style: VoiceStyle) -> None:
    if source.resolve() == output.resolve():
        raise ValueError("Input and output must be different files.")
    if not style.needs_postprocess:
        shutil.copyfile(source, output)
        return
    import numpy as np
    import soundfile as sf

    samples, sr = sf.read(source, dtype="float64", always_2d=True)
    if len(samples) == 0 or samples.shape[1] != 1 or not np.isfinite(samples).all():
        raise ValueError("Expected a nonempty finite mono RVC WAV.")
    count = len(samples)
    if style.formant_scale != 1.0:
        try:
            import parselmouth
        except ImportError as exc:
            raise RuntimeError("Missing praat-parselmouth; install it in .venv-rvc.") from exc
        sound = parselmouth.Sound(samples[:, 0], sampling_frequency=sr)
        # Wide analysis range for singing. Median=0, range=1, duration=1 retain melody/time.
        result = parselmouth.praat.call(
            sound, "Change gender", 50, 1200, style.formant_scale, 0.0, 1.0, 1.0
        )
        samples = result.values.T
        if int(result.sampling_frequency) != sr or abs(len(samples) - count) > max(1, int(sr * 0.05)):
            raise RuntimeError("Formant processing unexpectedly changed sampling rate or duration.")
    with tempfile.TemporaryDirectory(prefix="cahngge-style-") as temp:
        current = Path(temp) / "formant.wav"
        sf.write(current, samples, sr, subtype="FLOAT")
        filters = []
        if style.brightness_db:
            filters.append(f"treble=f=3500:g={style.brightness_db}")
        if style.warmth_db:
            filters.append(f"bass=f=250:g={style.warmth_db}")
        if filters:
            eq = Path(temp) / "eq.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(current),
                            "-af", ",".join(filters), "-c:a", "pcm_f32le", str(eq)], check=True)
            samples, out_sr = sf.read(eq, dtype="float64", always_2d=True)
            if out_sr != sr:
                raise RuntimeError("EQ changed sampling rate.")
    if samples.shape[1] != 1 or len(samples) == 0 or not np.isfinite(samples).all():
        raise RuntimeError("Invalid styled vocal.")
    if abs(len(samples) - count) > max(1, int(sr * 0.05)):
        raise RuntimeError("Styled vocal duration changed unexpectedly.")
    samples = samples[:count]
    if len(samples) < count:
        samples = np.pad(samples, ((0, count - len(samples)), (0, 0)))
    peak = float(np.max(np.abs(samples)))
    if peak < 1e-6:
        raise RuntimeError("Styled vocal is silent.")
    # Avoid clipping without amplifying quiet audio.
    if peak > 0.98:
        samples *= 0.98 / peak
    sf.write(output, samples, sr, subtype="PCM_24")
    print(f"Styled vocal: {count} samples @ {sr} Hz; formant={style.formant_scale}, brightness={style.brightness_db}, warmth={style.warmth_db}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--formant-scale", type=float, default=1.0)
    parser.add_argument("--brightness-db", type=float, default=0.0)
    parser.add_argument("--warmth-db", type=float, default=0.0)
    args = parser.parse_args()
    style_vocal(args.input, args.output, VoiceStyle(args.formant_scale, args.brightness_db, args.warmth_db))
