import unittest
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from pydantic import ValidationError
from backend import video_studio as v

IMAGE = "data:image/png;base64,aGVsbG8="

class VideoTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_h3_payload(self):
        p = v.h3_payload(v.Generation(prompt="人物位于中左下角，原始描述", images=[IMAGE, IMAGE]))
        self.assertEqual(p["model"], "MiniMax-H3")
        self.assertEqual(p["duration"], 4)
        self.assertIn("原始描述", p["content"][0]["text"])
        self.assertIn("中左下角", p["content"][0]["text"])
        self.assertFalse(p["generate_audio"])
        self.assertEqual(p["content"][1]["role"], "reference_image")
        self.assertEqual(p["ratio"], "9:16")

    def test_user_api_base(self):
        self.assertEqual(v.api_base("https://example.com/gateway/v2/video_generation", "", "h3"),
                         "https://example.com/gateway/v2")
        self.assertEqual(v.api_base("https://example.com", "", "h3"), "https://example.com/v2")
        self.assertEqual(v.api_base("https://example.com/v1/chat/completions", "", "text"), "https://example.com/v1")
        with self.assertRaises(HTTPException):
            v.api_base("file:///tmp/private", "", "h3")

    def test_prompt_controls_position_without_override(self):
        p = v.h3_payload(v.Generation(prompt="人物在右上角", images=[IMAGE, IMAGE]))
        self.assertIn("人物在右上角", p["content"][0]["text"])
        self.assertNotIn("中左下角", p["content"][0]["text"])

    def test_invalid_duration_and_images(self):
        for value in [2, 3, 5, 16, 4.5, "4"]:
            with self.assertRaises(ValidationError):
                v.Generation(prompt="test", images=[IMAGE, IMAGE], duration=value)
        with self.assertRaises(ValidationError):
            v.Generation(prompt="test", images=[])
        with self.assertRaises(HTTPException):
            v.h3_payload(v.Generation(prompt="test", images=["https://example.com/a.png", IMAGE]))

    async def test_generation_only_calls_h3(self):
        with patch.object(v, "upstream", new=AsyncMock(return_value={"task_id":"abc123"})) as mock:
            result = await v.generate(v.Generation(prompt="原始描述", images=[IMAGE, IMAGE]), "key")
            self.assertEqual(result["task_id"], "abc123")
            mock.assert_awaited_once()
            self.assertTrue(mock.call_args.args[1].endswith("/v2/video_generation"))

    def test_loop_and_mux(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "sample.mp4"
            loop = root / "loop.mp4"
            v.run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=128x128:rate=30",
                          "-t", "4", "-c:v", "libx264", str(source)])
            v.make_loop(source, loop, 0)
            raw = root / "frames.raw"
            v.run_ffmpeg(["-i", str(loop), "-f", "rawvideo", "-pix_fmt", "gray", str(raw)])
            self.assertEqual(raw.stat().st_size, 60 * 128 * 128)

    def test_douyin_errors(self):
        with self.assertRaises(HTTPException):
            v.douyin_data({"data":{"error_code":28001008}})

    def test_task_path_traversal(self):
        with self.assertRaises(HTTPException):
            v.task_path("../bad")

if __name__ == "__main__":
    unittest.main()
