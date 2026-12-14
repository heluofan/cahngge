"""Conservative admission and archive helpers for 32 GiB GPU pitch batches."""
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

MAX_PARALLEL_PITCH_VARIANTS = 2
PITCH_WORKER_VRAM_BUDGET_MB = 12 * 1024
PITCH_WORKER_VRAM_RESERVE_MB = 6 * 1024
MIN_PITCH_WORKER_FREE_VRAM_MB = PITCH_WORKER_VRAM_BUDGET_MB + PITCH_WORKER_VRAM_RESERVE_MB


def worker_limit(free_mb: int) -> int:
    """Return zero rather than admitting a worker without its headroom."""
    return max(0, min(
        MAX_PARALLEL_PITCH_VARIANTS,
        (free_mb - PITCH_WORKER_VRAM_RESERVE_MB) // PITCH_WORKER_VRAM_BUDGET_MB,
    ))


def is_cuda_oom(message: str) -> bool:
    text = message.lower()
    return any(marker in text for marker in (
        "cuda out of memory", "cuda error: out of memory",
        "torch.outofmemoryerror", "cublas_status_alloc_failed",
        "cuda_error_out_of_memory", "cudnn_status_alloc_failed",
    ))


def build_pitch_archive(target: Path, sources: list[Path]) -> None:
    """Publish a complete ZIP atomically; do not recompress existing audio."""
    temporary = target.with_suffix(".zip.tmp")
    try:
        with ZipFile(temporary, "w", compression=ZIP_STORED, allowZip64=True) as archive:
            for source in sources:
                archive.write(source, arcname=source.name)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
