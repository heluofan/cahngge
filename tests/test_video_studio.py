import unittest
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
from pydantic import ValidationError
from backend import video_studio as v

IMAGE = "data:image/png;base64,aGVsbG8="

class VideoTests(unittest.IsolatedAsyncioTestCase):
    def test_strict_h3_payload(self):
        prompt = "  Use this exact first frame.\n人物只张嘴闭嘴。  "
        p = v.h3_payload(v.Generation(prompt=prompt, images=[IMAGE]))
        self.assertEqual(p, {
            "model": "MiniMax-H3", "duration": 4, "ratio": "adaptive", "resolution": "768P",
            "content": [{"type":"text","text":prompt},
                        {"type":"image_url","image_url":{"url":IMAGE},"role":"first_frame"}],
        })

    def test_first_frame_layout(self):
        p = v.h3_payload(v.Generation(prompt="轻轻摇晃", images=[IMAGE], layout_mode="first_frame"))
        self.assertEqual(len(p["content"]),2)
        self.assertEqual(p["content"][0]["text"],"轻轻摇晃")
        self.assertEqual(p["content"][1]["image_url"]["url"],IMAGE)
        for images in ([],[IMAGE,IMAGE],[IMAGE,IMAGE,IMAGE]):
            with self.assertRaises(ValidationError):
                v.Generation(prompt="test", images=images)
        for mode in ("references","character_layer"):
            with self.assertRaises(ValidationError):
                v.Generation(prompt="test",images=[IMAGE],layout_mode=mode)
        with self.assertRaises(ValidationError):
            v.Generation(prompt="test",images=[IMAGE],background=IMAGE)

    def test_explicit_aspect_ratios(self):
        for ratio in ("16:9","21:9","4:3","1:1","3:4","9:16"):
            p=v.h3_payload(v.Generation(prompt="test",images=[IMAGE],ratio=ratio))
            self.assertEqual(p["ratio"],"adaptive")

    def test_user_api_base(self):
        self.assertEqual(v.api_base("https://example.com/gateway/v2/video_generation", "", "h3"),
                         "https://example.com/gateway/v2")
        self.assertEqual(v.api_base("https://example.com", "", "h3"), "https://example.com/v2")
        self.assertEqual(v.api_base("https://example.com/v1/chat/completions", "", "text"), "https://example.com/v1")
        with self.assertRaises(HTTPException):
            v.api_base("file:///tmp/private", "", "h3")

    def test_saved_settings_and_key_restore(self):
        import json
        import tempfile
        from pathlib import Path
        passwords = {}
        def store(service, account, value):
            passwords[(service, account)] = value
        def retrieve(service, account):
            return passwords.get((service, account))
        def delete(service, account):
            passwords.pop((service, account), None)
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(v, "SETTINGS_PATH", Path(temp) / "settings.json"), \
                patch("keyring.set_password", side_effect=store), \
                patch("keyring.get_password", side_effect=retrieve), \
                patch("keyring.delete_password", side_effect=delete):
            req = v.ModelSettings(h3_base="https://custom.example/v2", text_base="https://text.example/v1",
                                  text_model="my-model", h3_key="test-h3-secret", text_key="test-text-secret")
            response = json.loads(v.save_config(req).body)
            self.assertTrue(response["h3_saved"])
            self.assertTrue(response["text_saved"])
            self.assertNotIn("test-h3-secret", str(response))
            self.assertNotIn("test-text-secret", v.SETTINGS_PATH.read_text())
            self.assertEqual(v.read_settings()["text_model"], "my-model")
            self.assertEqual(v.resolve_model_key("h3", None, "https://custom.example"), "test-h3-secret")
            self.assertEqual(v.resolve_model_key("text", None, "https://text.example/v1"), "test-text-secret")
            with self.assertRaises(HTTPException):
                v.resolve_model_key("h3", None, "https://other.example")
            v.save_config(v.ModelSettings(h3_base=req.h3_base, text_base=req.text_base, text_model=req.text_model))
            self.assertTrue(v.public_settings()["h3_saved"])
            v.save_config(v.ModelSettings(h3_base=req.h3_base, text_base=req.text_base,
                                          text_model=req.text_model, clear_h3_key=True))
            self.assertFalse(v.public_settings()["h3_saved"])

    def test_douyin_account_persistence_and_isolation(self):
        import tempfile
        import json
        from pathlib import Path
        passwords = {}
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(v, "SETTINGS_PATH", Path(temp) / "settings.json"), \
                patch("keyring.set_password", side_effect=lambda s, a, p: passwords.update({(s,a):p})), \
                patch("keyring.get_password", side_effect=lambda s, a: passwords.get((s,a))), \
                patch("keyring.delete_password", side_effect=lambda s, a: passwords.pop((s,a), None)):
            fields = dict(h3_base="https://example.com", text_base="https://example.com/v1",
                          text_model="test-model")
            res = json.loads(v.save_config(v.ModelSettings(**fields, douyin_open_id="account-A",
                                                           douyin_token="fake-token-A")).body)
            self.assertEqual(res["douyin_open_id"], "account-A")
            self.assertTrue(res["douyin_saved"])
            self.assertNotIn("fake-token-A", str(res))
            self.assertNotIn("fake-token-A", v.SETTINGS_PATH.read_text())
            self.assertEqual(v.resolve_douyin_token("account-A"), "fake-token-A")
            v.save_config(v.ModelSettings(**fields))
            self.assertEqual(v.read_settings()["douyin_open_id"], "account-A")
            res = json.loads(v.save_config(v.ModelSettings(**fields, douyin_open_id="account-B")).body)
            self.assertFalse(res["douyin_saved"])
            with self.assertRaises(HTTPException):
                v.resolve_douyin_token("account-B")
            v.save_config(v.ModelSettings(**fields, douyin_open_id="account-A", clear_douyin_token=True))
            self.assertFalse(v.public_settings()["douyin_saved"])

    def test_prompt_controls_position_without_override(self):
        prompt="  Use the provided image exactly.\nKeep background unchanged.  "
        p=v.h3_payload(v.Generation(prompt=prompt,images=[IMAGE]))
        self.assertEqual(p["content"][0]["text"],prompt)

    def test_invalid_duration_and_images(self):
        for value in [2,3,5,16,4.5,"4"]:
            with self.assertRaises(ValidationError):
                v.Generation(prompt="test",images=[IMAGE],duration=value)
        with self.assertRaises(ValidationError):
            v.Generation(prompt="test",images=[])
        for image in ["https://example.com/a.png","data:image/png;base64,===="]:
            with self.assertRaises(HTTPException):
                v.h3_payload(v.Generation(prompt="test",images=[image]))
        with self.assertRaises(HTTPException):
            v.h3_payload(v.Generation(prompt="  ",images=[IMAGE]))

    async def test_generation_only_calls_h3(self):
        import json
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        app=FastAPI()
        app.include_router(v.router)
        prompt="  Exact English prompt.\n只唱歌。  "
        # Three distinguishable A/B/C data URLs; only C is permitted upstream.
        a="data:image/png;base64,QQ=="
        b="data:image/png;base64,Qg=="
        c="data:image/png;base64,Qw=="
        body={"prompt":prompt,"images":[c],"layout_mode":"first_frame"}
        with patch.object(v,"upstream",new=AsyncMock(return_value={"task_id":"abc123"})) as mock:
            with TestClient(app) as client:
                preview=client.post("/local/video/preview-request",json=body)
                self.assertEqual(preview.status_code,200)
                mock.assert_not_awaited()
                for bad in ({**body,"images":[a,b]},{**body,"images":[a,b,c]},
                            {**body,"layout_mode":"references"},{**body,"background":b}):
                    self.assertEqual(client.post("/local/video/generate",json=bad).status_code,422)
                mock.assert_not_awaited()
                response=client.post("/local/video/generate",json=body,headers={
                    "X-H3-Key":"key","X-H3-Base":"https://example.com"})
                self.assertEqual(response.status_code,200)
            mock.assert_awaited_once()
            self.assertTrue(mock.call_args.args[1].endswith("/v2/video_generation"))
            sent=mock.call_args.kwargs["json"]
            self.assertEqual(response.json()["task_id"],"abc123")
            self.assertEqual(preview.json()["request"],sent)
            self.assertEqual(response.json()["request"],sent)
            self.assertEqual(sent["content"],[{"type":"text","text":prompt},
                                              {"type":"image_url","image_url":{"url":c},"role":"first_frame"}])
            self.assertNotIn(a,json.dumps(sent))
            self.assertNotIn(b,json.dumps(sent))

    def test_loop_and_mux(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "sample.mp4"
            loop = root / "loop.mp4"
            v.run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=256x144:rate=30",
                          "-t", "4", "-c:v", "libx264", str(source)])
            v.make_loop(source, loop, 0)
            raw = root / "frames.raw"
            v.run_ffmpeg(["-i", str(loop), "-f", "rawvideo", "-pix_fmt", "gray", str(raw)])
            self.assertEqual(raw.stat().st_size, 60 * 256 * 144)
            # Probe displayed geometry independently of total pixel count.
            import subprocess
            probe = subprocess.run([v.ffmpeg_exe(), "-hide_banner", "-i", str(loop)], capture_output=True)
            self.assertIn("256x144", probe.stderr.decode("utf-8", "replace"))
            self.assertIn("DAR 16:9", probe.stderr.decode("utf-8", "replace"))

    def test_custom_loop_range_modes(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            source=root/"source.mp4"
            output=root/"loop.mp4"
            raw=root/"frames.raw"
            v.run_ffmpeg(["-f","lavfi","-i","testsrc2=size=160x90:rate=30",
                          "-t","4","-c:v","libx264",str(source)])
            for start,end,mode,count in ((.5,2.5,"repeat",60),(.5,2.5,"pingpong",118),
                                         (0,4,"repeat",120),(3,4,"pingpong",58)):
                duration=v.make_loop(source,output,start,full_bleed=False,end=end,mode=mode)
                self.assertAlmostEqual(duration,count/30)
                v.run_ffmpeg(["-i",str(output),"-pix_fmt","gray","-f","rawvideo",str(raw)])
                self.assertEqual(raw.stat().st_size,count*160*90)
            for start,end in ((2,1),(0,4.1),(3.99,4),(-.1,2)):
                with self.assertRaises(HTTPException):
                    v.loop_frames(start,end)
            with patch.object(v,"STORE",root), patch.object(v,"upstream",new=AsyncMock()) as upstream:
                result=v.preview_loop("source",.5,2.5,"repeat",False)
                self.assertEqual(result["loop_duration"],2)
                self.assertTrue((root/"source.loop-preview.mp4").is_file())
                self.assertFalse((root/"source.mv.mp4").exists())
                upstream.assert_not_awaited()

    def test_full_bleed_crop_and_other_ratio(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "bordered.mp4"
            loop = root / "loop.mp4"
            raw = root / "frame.rgb"
            # 192x108 red image in a 256x144 black canvas.
            v.run_ffmpeg(["-f", "lavfi", "-i", "color=c=red:s=192x108:r=30",
                          "-vf", "pad=256:144:32:18:black", "-t", "4",
                          "-c:v", "libx264", str(source)])
            self.assertEqual(v.detect_black_borders(source, 0), "crop=192:108:32:18,")
            v.make_loop(source, loop, 0)
            v.run_ffmpeg(["-i", str(loop), "-frames:v", "1", "-pix_fmt", "rgb24",
                          "-f", "rawvideo", str(raw)])
            # 192x108 is already 16:9 and both dimensions are even.
            pixels = raw.read_bytes()
            self.assertEqual(len(pixels), 192 * 108 * 3)
            for idx in (0, (192*108-1)*3):
                self.assertGreater(pixels[idx], 180)
            v.make_loop(source, loop, 0, full_bleed=False)
            v.run_ffmpeg(["-i", str(loop), "-frames:v", "1", "-pix_fmt", "rgb24",
                          "-f", "rawvideo", str(raw)])
            self.assertEqual(raw.stat().st_size, 256 * 144 * 3)

    def test_douyin_errors(self):
        with self.assertRaises(HTTPException):
            v.douyin_data({"data":{"error_code":28001008}})

    def test_task_path_traversal(self):
        with self.assertRaises(HTTPException):
            v.task_path("../bad")

if __name__ == "__main__":
    unittest.main()
