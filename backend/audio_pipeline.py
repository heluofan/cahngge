from __future__ import annotations

from pathlib import Path


def find_demucs_stems(output_dir: Path) -> tuple[Path, Path | None]:
    """Find the expected two-stem Demucs WAV outputs without accepting unrelated files."""
    vocals = sorted(
        output_dir.rglob("vocals.wav"),
        key=lambda path: path.stat().st_size,
        reverse=True,
    )
    if not vocals:
        produced = ", ".join(path.name for path in output_dir.rglob("*.wav")) or "没有 WAV 输出"
        raise RuntimeError("Demucs 没有生成预期的人声文件。输出：" + produced)
    instrumentals = sorted(
        output_dir.rglob("no_vocals.wav"),
        key=lambda path: path.stat().st_size,
        reverse=True,
    )
    return vocals[0], instrumentals[0] if instrumentals else None
