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
        self.assertIn("不得出现上下或左右黑边", p["content"][0]["text"])
        self.assertIn("中左下角", p["content"][0]["text"])
        self.assertNotIn("generate_audio", p)  # H3 compatible gateways reject unlisted fields
        self.assertEqual(p["content"][1]["role"], "reference_image")
        self.assertEqual(p["ratio"], "16:9")

    def test_first_frame_layout(self):
        p = v.h3_payload(v.Generation(prompt="轻轻摇晃", images=[IMAGE], layout_mode="first_frame"))
        self.assertEqual(p["ratio"], "adaptive")
        self.assertEqual(len(p["content"]), 2)
        self.assertEqual(p["content"][1]["role"], "first_frame")
        self.assertIn("保持人物位置、大小", p["content"][0]["text"])
        self.assertNotIn("generate_audio", p)
        with self.assertRaises(HTTPException):
            v.h3_payload(v.Generation(prompt="test", images=[IMAGE, IMAGE], layout_mode="first_frame"))
        with self.assertRaises(HTTPException):
            v.h3_payload(v.Generation(prompt="test", images=[IMAGE]))

    def test_character_layer_payload_and_fixed_placement(self):
        from PIL import Image, ImageDraw
        bg=Image.new("RGB",(640,360),(33,44,55))
        matte=Image.new("RGB",(768,768),(0,255,0))
        ImageDraw.Draw(matte).rectangle((280,150,480,650),fill=(220,180,170))
        layer=v.CharacterLayer(background=IMAGE,preview=IMAGE,key_color="green",x=.66,bottom=.94,height=.43,width=.16)
        p=v.h3_payload(v.Generation(prompt="唱歌",images=[IMAGE],layout_mode="character_layer",layer=layer))
        self.assertEqual(p["ratio"],"adaptive")
        self.assertEqual(p["content"][1]["role"],"first_frame")
        self.assertEqual(len(p["content"]),2)
        subject=v.extract_character(matte,"green")
        out=v.place_character(bg,subject,layer)
        self.assertEqual(out.size,bg.size)
        self.assertEqual(out.getpixel((0,0)),(33,44,55))
        self.assertEqual(out.getpixel((320,180)),(33,44,55))
        self.assertEqual(out.getpixel((422,280)),(220,180,170))
        with self.assertRaises(HTTPException):
            v.extract_character(Image.new("RGB",(768,768),(33,44,55)),"green")

    def test_small_and_near_edge_subject_without_overflow(self):
        from PIL import Image, ImageDraw
        for key,color in (("green",(0,255,0)),("blue",(0,0,255)),("magenta",(255,0,255))):
            matte=Image.new("RGB",(768,768),color)
            ImageDraw.Draw(matte).rectangle((2,300,41,379),fill=(220,180,170))
            subject=v.extract_character(matte,key)
            self.assertEqual(subject.size,(40,80))
            self.assertEqual(subject.getpixel((20,40)),(220,180,170,255))
            ImageDraw.Draw(matte).rectangle((0,300,1,379),fill=(220,180,170))
            with self.assertRaises(HTTPException):
                v.extract_character(matte,key)

    def test_longest_good_run(self):
        self.assertEqual(v.longest_good_run([0,1,5,6,7,9]),[5,6,7])
        self.assertEqual(v.longest_good_run([]),[])

    def test_recover_non_square_video_and_bad_frames(self):
        import tempfile, json, io, base64
        from pathlib import Path
        from PIL import Image, ImageDraw
        def uri(img):
            b=io.BytesIO()
            img.save(b,format="PNG")
            return "data:image/png;base64,"+base64.b64encode(b.getvalue()).decode()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            first=Image.new("RGB",(768,768),(0,255,0))
            ImageDraw.Draw(first).rectangle((340,300,379,379),fill=(220,180,170))
            bg=Image.new("RGB",(640,360),(33,44,55))
            layer=v.CharacterLayer(background=uri(bg),preview=uri(bg),key_color="green",x=.66,bottom=.94,height=.43,width=.16)
            v.validate_layer(layer,uri(first),"16:9")
            meta=root/"retry.layout.json"
            meta.write_text(json.dumps({"layer":layer.model_dump(),"input":uri(first)}))
            valid=Image.new("RGB",(640,360),(0,255,0))
            ImageDraw.Draw(valid).rectangle((300,140,339,219),fill=(220,180,170))
            bad=Image.new("RGB",(640,360),(0,255,0))
            ImageDraw.Draw(bad).rectangle((0,140,39,219),fill=(220,180,170))
            for i in range(120):
                (bad if i>=70 else valid).save(root/f"src-{i:03d}.png")
            raw=root/"retry.h3.mp4"
            v.run_ffmpeg(["-framerate","30","-i",str(root/"src-%03d.png"),"-c:v","libx264","-pix_fmt","yuv420p",str(raw)])
            with patch.object(v,"STORE",root), patch.object(v,"upstream",new=AsyncMock()) as upstream:
                import asyncio
                result=asyncio.run(v.status("retry"))
                self.assertTrue(result["ready"])
                self.assertTrue(result["layout_report"]["salvaged"])
                self.assertGreaterEqual(result["layout_report"]["longest_valid_run"],31)
                upstream.assert_not_awaited()
            v.run_ffmpeg(["-i",str(root/"retry.mp4"),"-frames:v","1","-pix_fmt","rgb24","-f","rawvideo",str(root/"frame.rgb")])
            frame=Image.frombytes("RGB",(640,360),(root/"frame.rgb").read_bytes())
            self.assertTrue(all(abs(a-b)<10 for a,b in zip(frame.getpixel((100,100)),(33,44,55))))
            self.assertTrue(all(abs(a-b)<18 for a,b in zip(frame.getpixel((422,280)),(220,180,170))))

    def test_explicit_aspect_ratios(self):
        for ratio in ("16:9", "21:9", "4:3", "1:1", "3:4", "9:16"):
            p = v.h3_payload(v.Generation(prompt="test", images=[IMAGE, IMAGE], ratio=ratio))
            self.assertEqual(p["ratio"], ratio)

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
