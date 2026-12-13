import tempfile
import unittest
from pathlib import Path

from backend.voice_style import VoiceStyle
from scripts.style_vocal import style_vocal


class VoiceStyleTests(unittest.TestCase):
    def test_defaults_bypass_and_validate(self):
        self.assertFalse(VoiceStyle().needs_postprocess)
        self.assertTrue(VoiceStyle(1.06).needs_postprocess)
        for kwargs in ({"formant_scale": 1.21}, {"brightness_db": float("nan")}, {"protect": 0.6}, {"f0_method": "bad"}):
            with self.assertRaises(ValueError):
                VoiceStyle(**kwargs)

    def test_neutral_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "raw.wav"
            dst = Path(directory) / "styled.wav"
            src.write_bytes(b"unchanged")
            style_vocal(src, dst, VoiceStyle())
            self.assertEqual(src.read_bytes(), dst.read_bytes())

    def test_formant_and_eq_keep_duration_and_pitch(self):
        import numpy as np
        import soundfile as sf
        import parselmouth

        sr = 40000
        t = np.arange(sr * 2) / sr
        # Harmonic voiced signal, with a strong second harmonic.
        x = 0.25 * np.sin(2*np.pi*200*t) + 0.15 * np.sin(2*np.pi*400*t) + 0.08 * np.sin(2*np.pi*600*t)
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "raw.wav"
            dst = Path(directory) / "styled.wav"
            sf.write(src, x, sr)
            style_vocal(src, dst, VoiceStyle(1.06, 1, -0.5))
            y, rate = sf.read(dst)
            self.assertEqual((rate, len(y)), (sr, len(x)))
            self.assertTrue(np.isfinite(y).all())
            self.assertLessEqual(float(np.max(np.abs(y))), 0.981)
            pitch = parselmouth.Sound(y, sampling_frequency=rate).to_pitch(pitch_floor=50, pitch_ceiling=1200).selected_array["frequency"]
            voiced = pitch[pitch > 0]
            self.assertGreater(len(voiced), 10)
            self.assertLess(abs(float(np.median(voiced)) - 200), 5)
