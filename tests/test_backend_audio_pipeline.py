from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backend.audio_pipeline import find_demucs_stems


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


if __name__ == "__main__":
    unittest.main()
