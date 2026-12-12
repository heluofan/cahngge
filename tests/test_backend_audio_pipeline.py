from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from backend.audio_pipeline import find_demucs_stems
from backend.rvc_assets import validate_rvc_hubert_config


class DemucsStemResolutionTests(unittest.TestCase):
    def test_finds_vocals_and_no_vocals_in_nested_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            song_dir = root / "hdemucs_mmi" / "song"
            song_dir.mkdir(parents=True)
            vocals = song_dir / "vocals.wav"
            instrumental = song_dir / "no_vocals.wav"
            vocals.write_bytes(b"vocal stem")
            instrumental.write_bytes(b"instrumental stem")

            actual_vocals, actual_instrumental = find_demucs_stems(root)

            self.assertEqual(actual_vocals, vocals)
            self.assertEqual(actual_instrumental, instrumental)

    def test_instrumental_is_optional_but_vocals_are_required(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            song_dir = root / "model" / "song"
            song_dir.mkdir(parents=True)
            vocals = song_dir / "vocals.wav"
            vocals.write_bytes(b"vocal stem")

            actual_vocals, actual_instrumental = find_demucs_stems(root)

            self.assertEqual(actual_vocals, vocals)
            self.assertIsNone(actual_instrumental)

    def test_prefers_largest_vocal_output_when_multiple_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "model-a" / "vocals.wav"
            second = root / "model-b" / "vocals.wav"
            first.parent.mkdir(parents=True)
            second.parent.mkdir(parents=True)
            first.write_bytes(b"small")
            second.write_bytes(b"larger vocal stem")

            actual_vocals, _ = find_demucs_stems(root)

            self.assertEqual(actual_vocals, second)

    def test_missing_vocals_raises_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "model" / "song").mkdir(parents=True)

            with self.assertRaisesRegex(RuntimeError, "Demucs 没有生成预期的人声文件"):
                find_demucs_stems(root)


class RvcHubertAssetValidationTests(unittest.TestCase):
    def test_accepts_rvc_contentvec_500_class_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "config.json"
            path.write_text(json.dumps({
                "architectures": ["HubertModelWithFinalProj"],
                "model_type": "hubert",
                "hidden_size": 768,
                "num_hidden_layers": 12,
                "classifier_proj_size": 256,
            }), encoding="utf-8")

            config = validate_rvc_hubert_config(path)

            self.assertEqual(config["hidden_size"], 768)

    def test_rejects_generic_facebook_hubert_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "config.json"
            path.write_text(json.dumps({
                "architectures": ["HubertModel"],
                "model_type": "hubert",
                "hidden_size": 768,
                "num_hidden_layers": 12,
            }), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "ContentVec 500-class"):
                validate_rvc_hubert_config(path)

    def test_rejects_missing_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(FileNotFoundError):
                validate_rvc_hubert_config(Path(temp_dir) / "missing.json")


if __name__ == "__main__":
    unittest.main()
