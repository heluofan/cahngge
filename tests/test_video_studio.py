import unittest
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from pydantic import ValidationError
from backend import video_studio as v

IMAGE = "data:image/png;base64,aGVsbG8="

class VideoTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_h3_payload(self):
        p = v.h3_payload(v.Generation(prompt="原始描述", images=[IMAGE]))
        self.assertEqual(p["model"], "MiniMax-H3")
        self.assertEqual(p["duration"], 15)
        self.assertEqual(p["content"][0]["text"], "原始描述")
        self.assertEqual(p["content"][1]["role"], "reference_image")
        self.assertEqual(p["ratio"], "9:16")

    def test_invalid_duration_and_images(self):
        for value in [3, 16, 15.5, "15"]:
            with self.assertRaises(ValidationError):
                v.Generation(prompt="test", images=[IMAGE], duration=value)
        with self.assertRaises(ValidationError):
            v.Generation(prompt="test", images=[])
        with self.assertRaises(HTTPException):
            v.h3_payload(v.Generation(prompt="test", images=["https://example.com/a.png"]))

    async def test_generation_only_calls_h3(self):
        with patch.object(v, "upstream", new=AsyncMock(return_value={"task_id":"abc123"})) as mock:
            result = await v.generate(v.Generation(prompt="原始描述", images=[IMAGE]), "key")
            self.assertEqual(result["task_id"], "abc123")
            mock.assert_awaited_once()
            self.assertTrue(mock.call_args.args[1].endswith("/v2/video_generation"))

    def test_douyin_errors(self):
        with self.assertRaises(HTTPException):
            v.douyin_data({"data":{"error_code":28001008}})

    def test_task_path_traversal(self):
        with self.assertRaises(HTTPException):
            v.task_path("../bad")

if __name__ == "__main__":
    unittest.main()
