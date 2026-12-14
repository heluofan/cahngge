from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from backend.pitch_batch import worker_limit, is_cuda_oom, build_pitch_archive


class PitchBatchTests(unittest.TestCase):
    def test_32_gib_and_lower_memory(self):
        self.assertEqual(worker_limit(32 * 1024), 2)
        self.assertEqual(worker_limit(30 * 1024), 2)
        self.assertEqual(worker_limit(30 * 1024 - 1), 1)
        self.assertEqual(worker_limit(18 * 1024), 1)
        self.assertEqual(worker_limit(18 * 1024 - 1), 0)
        self.assertEqual(worker_limit(0), 0)
        self.assertEqual(worker_limit(96 * 1024), 2)

    def test_oom_detection(self):
        self.assertTrue(is_cuda_oom("torch.OutOfMemoryError: CUDA out of memory"))
        self.assertTrue(is_cuda_oom("CUDA error: out of memory"))
        self.assertTrue(is_cuda_oom("CUBLAS_STATUS_ALLOC_FAILED"))
        self.assertFalse(is_cuda_oom("file not found"))
        self.assertFalse(is_cuda_oom("CPU out of memory"))

    def test_archive_has_all_25_unique_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            for pitch in range(-12, 13):
                path = root / f"cover_pitch{pitch:+d}st.mp3"
                path.write_bytes(str(pitch).encode())
                paths.append(path)
            target = root / "all.zip"
            build_pitch_archive(target, paths)
            with ZipFile(target) as archive:
                self.assertEqual(archive.namelist(), [p.name for p in paths])
                self.assertEqual(archive.read(paths[12].name), b"0")
                self.assertIsNone(archive.testzip())
            self.assertFalse(target.with_suffix(".zip.tmp").exists())

    def test_missing_source_does_not_publish_partial_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "all.zip"
            with self.assertRaises(FileNotFoundError):
                build_pitch_archive(target, [Path(directory) / "missing.mp3"])
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(".zip.tmp").exists())


if __name__ == "__main__":
    unittest.main()
