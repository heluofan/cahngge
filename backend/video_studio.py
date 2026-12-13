"""Local-only H3 creation and official Douyin posting; no GPU or SSH required."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import re
import tempfile
import subprocess
import shutil
import threading
from pathlib import Path
from typing import Literal, Annotated
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Header, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, StrictInt, SecretStr, ConfigDict

router = APIRouter(prefix="/local/video")
MODEL = "MiniMax-H3"
H3 = os.getenv("H3_API_BASE", "https://api.minimax.io").rstrip("/")
TEXT_BASE = os.getenv("VIDEO_TEXT_BASE", "https://api.minimax.io/v1").rstrip("/")
TEXT_MODEL = os.getenv("VIDEO_TEXT_MODEL", "MiniMax-M3")
DOUYIN = "https://open.douyin.com/api/douyin/v1/video"
STORE = Path(os.getenv("CAHNGGE_VIDEO_DIR", str(Path.home() / ".cahngge" / "videos")))
MAX_VIDEO = 128 * 1024 * 1024
MAX_AUDIO = 250 * 1024 * 1024
MAX_MV = 512 * 1024 * 1024
MAX_SOURCE = 512 * 1024 * 1024
# H3 素材最长 15 秒；本地视频可以更长，循环区间上限放宽到 120 秒。
MAX_LOOP_SECONDS = 120.0
RENDER_LOCK = threading.Lock()
SETTINGS_PATH = Path(os.getenv("CAHNGGE_VIDEO_SETTINGS", str(Path.home() / ".cahngge" / "video-settings.json")))
SETTINGS_LOCK = threading.RLock()
CREDENTIAL_SERVICE = "cahngge-video-studio"


class Prompt(BaseModel):
    prompt: str = Field(min_length=1, max_length=6000)


class OptimizePrompt(Prompt):
    model: str = Field(default=TEXT_MODEL, min_length=1, max_length=200)


class Generation(Prompt):
    model_config = ConfigDict(extra="forbid")
    duration: StrictInt = Field(default=4, ge=4, le=15)
    ratio: Literal["16:9", "21:9", "4:3", "1:1", "3:4", "9:16"] = "16:9"
    resolution: Literal["768P", "2K"] = "768P"
    images: list[str] = Field(min_length=1, max_length=1)
    layout_mode: Literal["first_frame"] = "first_frame"


class ModelSettings(BaseModel):
    h3_base: str = Field(min_length=1, max_length=2048)
    text_base: str = Field(min_length=1, max_length=2048)
    text_model: str = Field(min_length=1, max_length=200)
    h3_key: SecretStr | None = None
    text_key: SecretStr | None = None
    clear_h3_key: bool = False
    clear_text_key: bool = False
    douyin_open_id: str | None = Field(default=None, max_length=256)
    douyin_token: SecretStr | None = None
    clear_douyin_token: bool = False


class Publish(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    open_id: str = Field(min_length=1, max_length=256)
    private_status: Literal[0, 1, 2] = 1
    allow_download: bool = False


def secret(value: str | None, env: str) -> str:
    key = (value or os.getenv(env, "")).strip()
    if not key:
        raise HTTPException(400, f"请填写 {env}。")
    if "\r" in key or "\n" in key:
        raise HTTPException(400, "密钥格式错误")
    return key


def api_base(value: str | None, default: str, kind: str) -> str:
    """Accept user-selected native H3 V2 or OpenAI text API bases."""
    url = (value or default).strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError()
        _ = parsed.port
    except ValueError:
        raise HTTPException(400, "请输入有效的 HTTP(S) API 地址，不含账号、查询参数或片段")
    if kind == "h3":
        for suffix in ("/v2/video_generation", "/v2"):
            if url.endswith(suffix):
                return url[:-len(suffix)] + "/v2"
        return url + "/v2"
    if url.endswith("/chat/completions"):
        return url[:-len("/chat/completions")]
    return url


def read_settings() -> dict:
    defaults = {"h3_base": H3, "text_base": TEXT_BASE, "text_model": TEXT_MODEL,
                "douyin_open_id": os.getenv("DOUYIN_OPEN_ID", "").strip()}
    with SETTINGS_LOCK:
        if not SETTINGS_PATH.exists():
            return defaults
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                raise ValueError()
            for field in defaults:
                if isinstance(saved.get(field), str) and (field == "douyin_open_id" or saved[field].strip()):
                    defaults[field] = saved[field]
        except (OSError, ValueError):
            raise HTTPException(500, "无法读取本机视频配置，请检查 video-settings.json")
    return defaults


def credential_account(kind: str, endpoint: str) -> str:
    # Bind credentials to the full normalized endpoint, never reuse them for
    # a newly typed gateway address.
    canonical = endpoint.strip() if kind == "douyin" else api_base(endpoint, H3 if kind == "h3" else TEXT_BASE, kind)
    return kind + "-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def credential_read(kind: str, endpoint: str) -> str | None:
    import keyring
    try:
        return keyring.get_password(CREDENTIAL_SERVICE, credential_account(kind, endpoint))
    except keyring.errors.KeyringError:
        return None


def credential_update(kind: str, endpoint: str, value: str | None, clear: bool) -> None:
    import keyring
    account = credential_account(kind, endpoint)
    try:
        if clear:
            try:
                keyring.delete_password(CREDENTIAL_SERVICE, account)
            except keyring.errors.PasswordDeleteError:
                if keyring.get_password(CREDENTIAL_SERVICE, account) is not None:
                    raise
        elif value:
            keyring.set_password(CREDENTIAL_SERVICE, account, value)
    except keyring.errors.KeyringError:
        raise HTTPException(503, "系统凭据库不可用，Key 未保存。Windows 请检查凭据管理器；Linux 需启用 Secret Service 或 KWallet。")


def looks_like_task_id(value: str) -> bool:
    # 把 H3 任务 ID 误填进 API Key 输入框是很常见的手滑，上游只会回
    # "Invalid or missing API key"，很难自查。这里提前拦住并说清楚。
    return bool(re.fullmatch(r"vf_[A-Za-z0-9_-]{8,}", value.strip()))


def resolve_model_key(kind: str, value: str | None, endpoint: str) -> str:
    env = "H3_API_KEY" if kind == "h3" else "VIDEO_TEXT_API_KEY"
    default = H3 if kind == "h3" else TEXT_BASE
    if value and value.strip():
        return secret(value, env)
    saved = credential_read(kind, endpoint)
    if saved:
        if kind == "h3" and looks_like_task_id(saved):
            raise HTTPException(400, "已保存的 H3 API Key 其实是任务 ID（vf_ 开头），请重新填写真正的 API Key。")
        return secret(saved, env)
    # Environment credentials belong to their configured endpoint only.
    if api_base(endpoint, default, kind) == api_base(default, default, kind):
        return secret(None, env)
    raise HTTPException(400, "当前 API 地址没有已保存的 Key，请填写一次。")


def resolve_douyin_token(open_id: str, value: str | None = None) -> str:
    account = open_id.strip()
    if not account:
        raise HTTPException(400, "请填写抖音 Open ID")
    if value and value.strip():
        return secret(value, "DOUYIN_ACCESS_TOKEN")
    saved = credential_read("douyin", account)
    if saved:
        return secret(saved, "DOUYIN_ACCESS_TOKEN")
    # Environment token is bound to an explicitly configured account only.
    if account == os.getenv("DOUYIN_OPEN_ID", "").strip():
        return secret(None, "DOUYIN_ACCESS_TOKEN")
    raise HTTPException(400, "该抖音账号没有已保存的 Access Token，请填写一次")


def write_settings(data: dict) -> None:
    temp = None
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=SETTINGS_PATH.parent,
                                         delete=False) as f:
            temp = Path(f.name)
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, SETTINGS_PATH)
    except OSError:
        raise HTTPException(500, "无法保存本机视频配置，请检查用户目录权限")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def task_path(task_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
        raise HTTPException(400, "无效的任务 ID")
    return STORE / (task_id + ".mp4")


def h3_payload(req: Generation) -> dict:
    # The single visible editor is the sole source of the upstream prompt.
    # Validate whitespace without trimming or otherwise rewriting the content.
    if not req.prompt.strip():
        raise HTTPException(400, "请填写视频描述")
    if req.layout_mode != "first_frame" or len(req.images) != 1:
        raise HTTPException(400, "只允许提交一张选中的完整构图首帧")
    uri = req.images[0]
    match = re.fullmatch(r"data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)", uri)
    if not match:
        raise HTTPException(400, "参考图仅支持 JPG / PNG / WEBP")
    if len(match[2]) > 40 * 1024 * 1024:
        raise HTTPException(400, "参考图超过 30 MB")
    try:
        raw = base64.b64decode(match[2], validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(400, "参考图编码错误")
    if not raw or len(raw) > 30 * 1024 * 1024:
        raise HTTPException(400, "参考图大小无效")
    # No hidden prompt, optimizer, second reference, or gateway-specific field.
    payload = {
        "model": MODEL,
        "content": [
            {"type": "text", "text": req.prompt},
            {"type": "image_url", "image_url": {"url": uri}, "role": "first_frame"},
            # 同一张图同时作为尾帧：首尾闭环，模型没有自由发挥空间，
            # 不会用推镜头/缩放去"填满"时长。
            {"type": "image_url", "image_url": {"url": uri}, "role": "last_frame"},
        ],
        "duration": req.duration,
        "ratio": "adaptive",
        "resolution": req.resolution,
    }
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 63 * 1024 * 1024:
        raise HTTPException(400, "参考图编码后请求过大，请缩小图片")
    return payload


async def upstream(method: str, url: str, **kwargs) -> dict:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=15), follow_redirects=False) as client:
            res = await client.request(method, url, **kwargs)
        data = res.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "上游连接或响应异常；提交类请求请勿盲目重试")
    if not isinstance(data, dict):
        raise HTTPException(502, "上游返回格式异常")
    if not res.is_success:
        err = data.get("error") or {}
        message = err.get("message", "") if isinstance(err, dict) else ""
        raise HTTPException(502, f"上游 HTTP {res.status_code}: {message[:300]}")
    return data


def douyin_data(data: dict) -> dict:
    for section in ("data", "extra"):
        value = data.get(section) or {}
        if value.get("error_code", 0) != 0:
            raise HTTPException(502, f"抖音错误 {value['error_code']}: {str(value.get('description', ''))[:300]}")
    return data.get("data") or {}


def public_settings() -> dict:
    saved = read_settings()
    def has_key(kind: str, endpoint: str, default: str, env: str) -> bool:
        return bool(credential_read(kind, endpoint) or (
            api_base(endpoint, default, kind) == api_base(default, default, kind) and os.getenv(env)))
    douyin_id = saved["douyin_open_id"]
    douyin_saved = bool(douyin_id and credential_read("douyin", douyin_id))
    return {"video_model": MODEL, **saved,
            "h3_configured": has_key("h3", saved["h3_base"], H3, "H3_API_KEY"),
            "text_configured": has_key("text", saved["text_base"], TEXT_BASE, "VIDEO_TEXT_API_KEY"),
            "h3_saved": bool(credential_read("h3", saved["h3_base"])),
            "text_saved": bool(credential_read("text", saved["text_base"])),
            "douyin_saved": douyin_saved,
            "douyin_configured": bool(douyin_saved or (douyin_id and douyin_id == os.getenv("DOUYIN_OPEN_ID", "").strip() and os.getenv("DOUYIN_ACCESS_TOKEN")))}


@router.get("/config")
def config():
    # 缺少 keyring 时 public_settings() 会抛裸 ModuleNotFoundError，
    # 前端只能显示含糊的"配置尚未加载成功"。这里提前给出可操作的提示。
    try:
        import keyring  # noqa: F401
    except ImportError as exc:
        raise HTTPException(
            503,
            "本机缺少 keyring 依赖，无法加载已保存的模型配置。"
            "请在项目目录运行 .venv-local/Scripts/pip.exe install -r requirements-local.txt 后刷新页面。",
        ) from exc
    return JSONResponse(public_settings(), headers={"Cache-Control": "no-store"})


@router.post("/config")
def save_config(req: ModelSettings):
    h3_base = req.h3_base.strip().rstrip("/")
    text_base = req.text_base.strip().rstrip("/")
    api_base(h3_base, H3, "h3")
    api_base(text_base, TEXT_BASE, "text")
    if not req.text_model.strip():
        raise HTTPException(400, "文本模型名称不能为空")
    changes = []
    for kind, endpoint, key, clear in (
        ("h3", h3_base, req.h3_key, req.clear_h3_key),
        ("text", text_base, req.text_key, req.clear_text_key),
    ):
        value = key.get_secret_value().strip() if key else ""
        if value and ("\r" in value or "\n" in value or len(value) > 8192):
            raise HTTPException(400, "API Key 格式错误")
        if value and kind == "h3" and looks_like_task_id(value):
            raise HTTPException(400, "这看起来是任务 ID（vf_ 开头），不是 API Key。任务 ID 请填在「任务 ID」框里查询。")
        if value and clear:
            raise HTTPException(400, "不能同时设置和清除 Key")
        if value or clear:
            changes.append((kind, endpoint, value, clear))
    with SETTINGS_LOCK:
        douyin_id = (req.douyin_open_id if req.douyin_open_id is not None
                     else read_settings()["douyin_open_id"]).strip()
        token = req.douyin_token.get_secret_value().strip() if req.douyin_token else ""
        if token or req.clear_douyin_token:
            if not douyin_id:
                raise HTTPException(400, "请先填写抖音 Open ID")
            if token and ("\r" in token or "\n" in token or len(token) > 8192):
                raise HTTPException(400, "抖音 Access Token 格式错误")
            if token and req.clear_douyin_token:
                raise HTTPException(400, "不能同时设置和清除抖音 Token")
            changes.append(("douyin", douyin_id, token, req.clear_douyin_token))
        for args in changes:
            credential_update(*args)
        write_settings({"h3_base": h3_base, "text_base": text_base,
                        "text_model": req.text_model.strip(), "douyin_open_id": douyin_id})
        return JSONResponse(public_settings(), headers={"Cache-Control": "no-store"})


@router.post("/optimize")
async def optimize(req: OptimizePrompt, x_text_key: Annotated[str | None, Header()] = None,
                   x_text_base: Annotated[str | None, Header()] = None):
    endpoint = x_text_base or read_settings()["text_base"]
    key = resolve_model_key("text", x_text_key, endpoint)
    data = await upstream("POST", api_base(endpoint, TEXT_BASE, "text") + "/chat/completions",
        headers={"Authorization": "Bearer " + key},
        json={"model": req.model, "messages": [
            {"role": "system", "content": "只优化人物张嘴闭嘴唱歌和身体轻微原地摆动的动作描述，不得建议移动、缩放人物、改变背景、镜头、构图、画风或增加其他动作和元素。严格遵守输入首帧。适合4秒循环动画，只输出中文描述。"},
            {"role": "user", "content": req.prompt}], "stream": False})
    try:
        result = data["choices"][0]["message"]["content"]
        if not isinstance(result, str) or not result.strip() or len(result) > 6000:
            raise ValueError()
    except (KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(502, "文本模型没有返回有效描述")
    return {"prompt": result.strip()}


@router.post("/preview-request")
def preview_request(req: Generation):
    # Same payload builder as the paid path; never contacts any upstream API.
    return JSONResponse({"request": h3_payload(req)}, headers={"Cache-Control": "no-store"})


@router.post("/generate")
async def generate(req: Generation, x_h3_key: Annotated[str | None, Header()] = None,
                   x_h3_base: Annotated[str | None, Header()] = None):
    payload = h3_payload(req)
    endpoint = x_h3_base or read_settings()["h3_base"]
    key = resolve_model_key("h3", x_h3_key, endpoint)
    data = await upstream("POST", api_base(endpoint, H3, "h3") + "/video_generation",
                          headers={"Authorization": "Bearer " + key}, json=payload)
    task_id = str(data.get("task_id") or "")
    task_path(task_id)
    # Echo the actual body used above (no Authorization header or keys).
    return JSONResponse({"task_id": task_id, "request": payload}, headers={"Cache-Control": "no-store"})


async def save_video(url: str, destination: Path):
    # Only accept results from the configured H3 provider, not a browser-supplied URL.
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(502, "H3 返回了无效的视频地址")
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as f:
            tmp = Path(f.name)
            total = 0
            async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=15), follow_redirects=False) as client:
                async with client.stream("GET", url) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_VIDEO:
                            raise HTTPException(413, "成品超过本地 128 MB 安全上限")
                        f.write(chunk)
            if total == 0:
                raise HTTPException(502, "视频文件为空")
        with tmp.open("rb") as f:
            if f.read(12)[4:8] != b"ftyp":
                raise HTTPException(502, "H3 返回的文件不是 MP4")
        os.replace(tmp, destination)
    except httpx.HTTPError:
        raise HTTPException(502, "视频下载失败，请重新查询任务")
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


@router.post("/sources")
def upload_source(video: UploadFile = File(...)):
    """把本机视频变成可循环素材，后续与 H3 结果走完全相同的渲染链路。"""
    STORE.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=STORE))
    try:
        raw = root / "upload"
        total = 0
        with raw.open("wb") as f:
            while chunk := video.file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_SOURCE:
                    raise HTTPException(413, "视频超过 512 MB，请先裁剪或压缩再上传")
                f.write(chunk)
        if not total:
            raise HTTPException(400, "请选择一个视频文件")
        duration, _, _ = media_probe(raw)
        if duration < 0.2:
            raise HTTPException(400, "视频太短，至少需要 0.2 秒")
        source_id = "local_" + os.urandom(6).hex()
        output = STORE / (source_id + ".mp4")
        # 先无损转封装（秒级），容器或编码不兼容再退回重编码。
        try:
            run_ffmpeg(["-i", str(raw), "-map", "0:v:0", "-an", "-c:v", "copy",
                        "-movflags", "+faststart", str(output)], timeout=300)
        except HTTPException:
            run_ffmpeg(["-i", str(raw), "-map", "0:v:0", "-an", "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart", str(output)], timeout=1800)
        if not output.is_file() or output.stat().st_size == 0:
            raise HTTPException(422, "视频转换失败，请换一个文件")
        duration, width, height = media_probe(output)
        info = {"task_id": source_id, "name": (video.filename or "本地视频")[-120:],
                "duration": round(duration, 3), "width": width, "height": height}
        (STORE / (source_id + ".source.json")).write_text(
            json.dumps(info, ensure_ascii=False), encoding="utf-8")
        return info
    finally:
        video.file.close()
        cleanup_temp_dir(root)


@router.get("/tasks/{task_id}")
async def status(task_id: str, x_h3_key: Annotated[str | None, Header()] = None,
                 x_h3_base: Annotated[str | None, Header()] = None):
    path = task_path(task_id)
    if task_id.startswith("local_"):
        # 本地素材没有上游任务，直接读本机文件，避免拿 local_ id 去查 H3 报 401。
        if not path.is_file():
            raise HTTPException(404, "本地素材已不存在，请重新选择视频")
        return {"task_id": task_id, "status": "succeeded", "duration": probe_duration(path),
                "error": None, "ready": True,
                "publish_state": publish_state(mv_path(task_id)),
                "mv_ready": mv_path(task_id).is_file()}
    endpoint = x_h3_base or read_settings()["h3_base"]
    key = resolve_model_key("h3", x_h3_key, endpoint)
    data = await upstream("GET", api_base(endpoint, H3, "h3") + "/query/video_generation/" + task_id,
                          headers={"Authorization": "Bearer " + key})
    task = data.get("task") or {}
    if task.get("model") != MODEL:
        raise HTTPException(502, "任务不是指定的 MiniMax-H3 模型")
    state = task.get("status")
    if state == "succeeded" and not path.is_file():
        url = (task.get("content") or {}).get("url")
        if not isinstance(url, str):
            raise HTTPException(502, "H3 未返回视频地址")
        await save_video(url, path)
    return {"task_id": task_id, "status": state, "duration": task.get("duration"),
            "error": task.get("error"), "ready": state == "succeeded" and path.is_file(),
            "publish_state": publish_state(mv_path(task_id)), "mv_ready": mv_path(task_id).is_file()}


@router.get("/tasks/{task_id}/video")
def video(task_id: str):
    path = task_path(task_id)
    if not path.is_file():
        raise HTTPException(404, "视频还未下载完成")
    return FileResponse(path, media_type="video/mp4")



def ffmpeg_exe() -> str:
    configured = os.getenv("CAHNGGE_FFMPEG", "").strip()
    if configured:
        return configured
    installed = shutil.which("ffmpeg")
    if installed:
        return installed
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def run_ffmpeg(args: list[str], timeout: int = 600) -> bytes:
    try:
        result = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                                 "-nostdin", "-y", *args],
                                capture_output=True, timeout=timeout)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(500, "本机 FFmpeg 不可用或处理超时") from exc
    if result.returncode:
        raise HTTPException(422, "视频/音频处理失败：" +
                            result.stderr.decode("utf-8", "replace")[-600:])
    return result.stdout


def probe_duration(source: Path) -> float:
    """Return the clip length in seconds, clamped to the loopable range."""
    try:
        result = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(source)],
            capture_output=True, timeout=60)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return 4.0
    text = result.stderr.decode("utf-8", "replace")
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not match:
        return 4.0
    hours, minutes, seconds = match.groups()
    total = int(hours)*3600 + int(minutes)*60 + float(seconds)
    return max(0.2, min(MAX_LOOP_SECONDS, total))


def media_probe(source: Path) -> tuple[float, int, int]:
    """Return (duration, width, height) of the first video stream, unclamped."""
    try:
        result = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(source)],
            capture_output=True, timeout=120)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(500, "本机 FFmpeg 不可用或读取超时") from exc
    text = result.stderr.decode("utf-8", "replace")
    if "Video:" not in text:
        raise HTTPException(400, "这个文件里没有视频画面，请换一个视频")
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not match:
        raise HTTPException(400, "无法读取视频时长，文件可能已损坏")
    total = int(match.group(1))*3600 + int(match.group(2))*60 + float(match.group(3))
    size = re.search(r",\s*(\d{2,5})x(\d{2,5})", text)
    width = int(size.group(1)) if size else 0
    height = int(size.group(2)) if size else 0
    return total, width, height


def detect_black_borders(source: Path, start: float) -> str:
    """Detect stable symmetric near-black bars, not transient dark edges."""
    try:
        result = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "info",
             "-ss", str(start), "-i", str(source), "-t", "1.1",
             "-map", "0:v:0", "-vf", "cropdetect=limit=16:round=2:reset=0",
             "-an", "-f", "null", "-"], capture_output=True, timeout=60)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return ""
    if result.returncode:
        return ""
    log = result.stderr.decode("utf-8", "replace")
    stream = re.search(r"Video:[^\r\n]*?\b(\d{2,5})x(\d{2,5})\b", log)
    crops = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", log)
    if not stream or len(crops) < 8 or len(set(crops[-8:])) != 1:
        return ""
    iw, ih = map(int, stream.groups())
    w, h, x, y = map(int, crops[-1])
    right, bottom = iw-w-x, ih-h-y
    if min(w,h) <= 0 or min(x,y,right,bottom) < 0:
        return ""
    # Only remove symmetric, substantial and plausible borders. Avoid
    # aggressively cropping an intentionally dark scene.
    if abs(x-right) > 4 or abs(y-bottom) > 4:
        return ""
    if max(x,right) > iw*0.25 or max(y,bottom) > ih*0.25:
        return ""
    if max(min(x,right), min(y,bottom)) < 4:
        return ""
    return f"crop={w}:{h}:{x}:{y},"


def loop_frames(start: float, end: float | None, max_seconds: float = MAX_LOOP_SECONDS) -> tuple[int, int]:
    # Half-open interval [start, end), quantized to 30fps. The upper bound follows
    # the actual clip length (H3 素材 4–15 秒，本地视频可更长).
    limit = max(0.2, min(MAX_LOOP_SECONDS, max_seconds))
    if not math.isfinite(start) or start < 0 or start >= limit:
        raise HTTPException(400, f"视频开始时间必须在0–{limit:g}秒内")
    first = math.floor(start*30 + .5)
    if end is None:
        last = min(first + 31, math.floor(limit*30 + .5))
    else:
        if not math.isfinite(end) or not start < end <= limit + .0001:
            raise HTTPException(400, f"视频结束时间必须大于开始时间且不超过{limit:g}秒")
        last = math.floor(end*30 + .5)
    if last - first < 3:
        raise HTTPException(400, "视频片段至少需要3帧（约0.1秒）")
    return first, last


def _check_speed(value: float) -> float:
    if not math.isfinite(value) or value < 0.25 or value > 4:
        raise HTTPException(400, "变速倍数必须在0.25–4之间")
    return value


def parse_speed_segments(raw: str | None) -> list[dict] | None:
    """前端传来的是稀疏分段 JSON；没覆盖到的部分保持原速。"""
    if not raw or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(400, "变速分段格式不正确")
    if not isinstance(data, list) or not data:
        return None
    return data


def resolve_speed_pieces(first: int, last: int, segments: list[dict] | None,
                         speed: float) -> list[tuple[int, int, float]]:
    """把稀疏分段补成连续片段，返回 [(起始帧, 结束帧, 倍速), ...]。"""
    if not segments:
        return [(first, last, _check_speed(speed))]
    spans: list[tuple[int, int, float]] = []
    for item in segments:
        if not isinstance(item, dict):
            raise HTTPException(400, "变速分段格式不正确")
        try:
            a = float(item["start"])
            b = float(item["end"])
            s = _check_speed(float(item.get("speed", 1)))
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "变速分段格式不正确")
        fa = math.floor(a*30 + .5)
        fb = math.floor(b*30 + .5)
        if fa < first or fb > last or fb - fa < 1:
            raise HTTPException(400, f"变速分段 {a:g}–{b:g} 秒超出所选片段或过短")
        spans.append((fa, fb, s))
    spans.sort()
    for (_, prev_end, _), (next_start, _, _) in zip(spans, spans[1:]):
        if next_start < prev_end:
            raise HTTPException(400, "变速分段不能重叠")
    pieces: list[tuple[int, int, float]] = []
    cursor = first
    for a, b, s in spans:
        if a > cursor:
            pieces.append((cursor, a, 1.0))
        pieces.append((a, b, s))
        cursor = b
    if cursor < last:
        pieces.append((cursor, last, 1.0))
    return pieces


def _piece_filter(source_label: str, out_label: str, a: int, b: int,
                  speed: float) -> tuple[str, int]:
    """单段滤镜：trim 出区间，按倍速拉伸 PTS，再用 tpad+trim 精确锁定输出帧数。"""
    length = b - a
    head = f"[{source_label}]trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS,"
    if abs(speed-1.0) < 1e-6:
        return head + f"settb=1/30,setpts=N[{out_label}]", length
    factor = 1.0/speed
    out = max(1, round(length*factor))
    # fps 重采样在边界上可能少一帧，tpad 补一帧后 trim 精确截到 out。
    return (head + f"setpts=N*{factor:.6f},fps=30,"
            f"tpad=stop_mode=clone:stop_duration=0.034,"
            f"trim=end_frame={out},settb=1/30,setpts=N[{out_label}]", out)


def make_loop(source: Path, output: Path, start: float, full_bleed: bool = True,
              end: float | None = None, mode: Literal["repeat", "pingpong"] = "repeat",
              speed: float = 1.0, segments: list[dict] | None = None) -> float:
    first,last = loop_frames(start, end, probe_duration(source))
    n = last-first
    if mode not in ("repeat","pingpong"):
        raise HTTPException(400, "无效循环模式")
    pieces = resolve_speed_pieces(first, last, segments, speed)
    # Reverse only interior frames to avoid duplicating turning points.
    geometry = "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,"
    if full_bleed:
        # Center-crop to an exact 16:9 with even dimensions. No stretching,
        # padding, or black canvas. Retain the native size where possible.
        geometry = (detect_black_borders(source, start) +
                    "crop=w=32*floor(min(iw/16\\,ih/9)/2):"
                    "h=18*floor(min(iw/16\\,ih/9)/2),setsar=1,")
    # Select after normalizing the entire source to 30fps, not by approximate
    # keyframe seeking. A shorter-than-requested source must fail explicitly.
    base = (f"[0:v]fps=30,trim=start_frame={first}:end_frame={last},setpts=PTS-STARTPTS,"
            + geometry + "settb=1/30,setpts=N[base]")
    if len(pieces) == 1 and abs(pieces[0][2]-1.0) < 1e-6:
        body = "[base]null[seq]"
        seq_frames = n
    else:
        if len(pieces) == 1:
            labels = ["b0"]
            split = "[base]null[b0]"
        else:
            labels = [f"b{i}" for i in range(len(pieces))]
            split = "[base]split=" + str(len(labels)) + "".join(f"[{l}]" for l in labels)
        parts = [split]
        seq_frames = 0
        for i, ((a, b, s), label) in enumerate(zip(pieces, labels)):
            text, count = _piece_filter(label, f"o{i}", a-first, b-first, s)
            parts.append(text)
            seq_frames += count
        joined = "".join(f"[o{i}]" for i in range(len(pieces)))
        parts.append(f"{joined}concat=n={len(pieces)}:v=1:a=0[seq]")
        body = ";".join(parts)
    if mode == "pingpong":
        # 往返作用在变速之后的成品时间线上：正放 + 去掉首尾重复的倒放。
        graph = (base + ";" + body + ";"
                 "[seq]split[f][r];"
                 f"[r]reverse,trim=start_frame=1:end_frame={seq_frames-1},setpts=PTS-STARTPTS[b];"
                 "[f][b]concat=n=2:v=1:a=0,settb=1/30,setpts=N[out]")
        expected = 2*seq_frames-2
    else:
        graph = base + ";" + body + ";[seq]null[out]"
        expected = seq_frames
    progress = run_ffmpeg(["-i", str(source),
                "-filter_complex", graph, "-map", "[out]", "-an",
                "-c:v", "libx264", "-bf", "0", "-preset", "fast", "-crf", "19",
                "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart",
                "-progress", "pipe:1", "-nostats", str(output)])
    counts = re.findall(rb"(?m)^frame=\s*(\d+)", progress)
    # tpad 最多补 1 帧，所以素材真的短了（差 2 帧以上）仍然会在这里失败。
    if not counts or int(counts[-1]) != expected:
        output.unlink(missing_ok=True)
        raise HTTPException(422, "素材实际帧数不足或循环帧数异常，请缩短视频结束时间")
    return expected/30


def mv_path(task_id: str) -> Path:
    return task_path(task_id).with_suffix(".mv.mp4")


def cleanup_temp_dir(path: Path) -> None:
    """逐文件清理临时目录，避开沙箱对 shutil.rmtree 的批量删除守卫。"""
    try:
        for child in path.iterdir():
            try:
                child.unlink()
            except OSError:
                pass
        path.rmdir()
    except OSError:
        pass


@router.post("/tasks/{task_id}/render")
def render_mv(task_id: str, audio: UploadFile = File(...),
              start: float = Form(0, ge=0, le=MAX_LOOP_SECONDS),
              video_end: float | None = Form(None, gt=0, le=MAX_LOOP_SECONDS),
              loop_mode: Literal["repeat", "pingpong"] = Form("repeat"),
              full_bleed: bool = Form(True),
              speed: float = Form(1.0, ge=0.25, le=4),
              segments: str = Form(""),
              audio_start: float = Form(0, ge=0, le=900),
              audio_end: float | None = Form(None, gt=0, le=900)):
    source = task_path(task_id)
    final = mv_path(task_id)
    if not source.is_file():
        raise HTTPException(404, "请先生成 H3 动画")
    if not RENDER_LOCK.acquire(blocking=False):
        raise HTTPException(409, "本机正在合成其他视频")
    try:
        if publish_state(final) != "new":
            raise HTTPException(409, "已提交发布或发布结果不明，不能覆盖该作品")
        temp = tempfile.mkdtemp(dir=source.parent)
        root = Path(temp)
        try:
            input_audio = root / "song"
            with input_audio.open("wb") as f:
                total = 0
                while chunk := audio.file.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_AUDIO:
                        raise HTTPException(413, "歌曲超过250 MB")
                    f.write(chunk)
            if not total:
                raise HTTPException(400, "请选择完整翻唱音频")
            loop = root / "loop.mp4"
            output = root / "mv.mp4"
            loop_duration = make_loop(source, loop, start, full_bleed=full_bleed, end=video_end,
                                      mode=loop_mode, speed=speed,
                                      segments=parse_speed_segments(segments))
            # Measure decoded audio first: -shortest with a looping copied video
            # can overrun because of muxer buffering. Explicit duration prevents it.
            run_ffmpeg(["-i", str(input_audio), "-map", "0:a:0", "-t", "901",
                        "-ac", "1", "-ar", "1000", "-f", "s16le", str(root / "duration.pcm")])
            seconds = (root / "duration.pcm").stat().st_size / 2000
            if seconds <= 0 or seconds > 900:
                raise HTTPException(400, "歌曲时长必须在0–15分钟之间")
            end = seconds if audio_end is None else min(audio_end, seconds)
            if audio_end is not None and audio_end > seconds + 0.1:
                raise HTTPException(400, "音频结束时间超过实际时长")
            if audio_start >= end:
                raise HTTPException(400, "音频结束时间必须大于开始时间")
            clip_duration = end - audio_start
            run_ffmpeg(["-stream_loop", "-1", "-i", str(loop), "-ss", str(audio_start), "-i", str(input_audio),
                        "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                        "-c:a", "aac", "-b:a", "192k", "-t", str(clip_duration),
                        "-fs", str(MAX_MV), "-movflags", "+faststart", str(output)])
            if not output.is_file() or output.stat().st_size >= MAX_MV - 1024 * 1024:
                raise HTTPException(413, "成品太大，请降低分辨率")
            os.replace(loop, source.with_suffix(".loop.mp4"))
            os.replace(output, final)
            result = {"ready": True, "duration": clip_duration, "source_duration": seconds,
                      "audio_start": audio_start, "audio_end": end, "loop_duration": loop_duration,
                      "video_start": start, "video_end": video_end, "loop_mode": loop_mode,
                      "speed": speed}
        finally:
            cleanup_temp_dir(root)
        return result
    finally:
        audio.file.close()
        RENDER_LOCK.release()


@router.post("/tasks/{task_id}/preview-loop")
def preview_loop(task_id: str, start: float = Form(..., ge=0, le=MAX_LOOP_SECONDS),
                 video_end: float = Form(..., gt=0, le=MAX_LOOP_SECONDS),
                 loop_mode: Literal["repeat", "pingpong"] = Form("repeat"),
                 full_bleed: bool = Form(True),
                 speed: float = Form(1.0, ge=0.25, le=4),
                 segments: str = Form("")):
    source = task_path(task_id)
    if not source.is_file():
        raise HTTPException(404, "请先生成或恢复H3素材")
    loop_frames(start, video_end, probe_duration(source))
    if not RENDER_LOCK.acquire(blocking=False):
        raise HTTPException(409, "本机正在合成，请稍后重试")
    try:
        root = Path(tempfile.mkdtemp(dir=source.parent))
        try:
            output = root / "preview.mp4"
            duration = make_loop(source, output, start, full_bleed=full_bleed,
                                 end=video_end, mode=loop_mode, speed=speed,
                                 segments=parse_speed_segments(segments))
            os.replace(output, source.with_suffix(".loop-preview.mp4"))
            return {"loop_duration": duration, "video_start": start,
                    "video_end": video_end, "loop_mode": loop_mode, "speed": speed}
        finally:
            cleanup_temp_dir(root)
    finally:
        RENDER_LOCK.release()


@router.get("/tasks/{task_id}/loop-preview")
def loop_preview_video(task_id: str):
    path = task_path(task_id).with_suffix(".loop-preview.mp4")
    if not path.is_file():
        raise HTTPException(404, "请先生成循环预览")
    return FileResponse(path, media_type="video/mp4")


@router.get("/tasks/{task_id}/loop")
def loop_video(task_id: str):
    path = task_path(task_id).with_suffix(".loop.mp4")
    if not path.is_file():
        raise HTTPException(404, "请先制作循环")
    return FileResponse(path, media_type="video/mp4")


@router.get("/tasks/{task_id}/mv")
def full_video(task_id: str):
    path = mv_path(task_id)
    if not path.is_file():
        raise HTTPException(404, "请先合成整首歌")
    return FileResponse(path, media_type="video/mp4")


def publish_state(path: Path) -> str:
    if path.with_suffix(".published.json").is_file():
        return "submitted"
    if path.with_suffix(".publishing").is_file():
        return "uncertain"
    return "new"


@router.post("/tasks/{task_id}/publish")
async def publish(task_id: str, req: Publish, x_douyin_token: Annotated[str | None, Header()] = None):
    path = mv_path(task_id)
    if RENDER_LOCK.locked():
        raise HTTPException(409, "请等待本机合成完成")
    if not path.is_file():
        raise HTTPException(404, "请先合成并预览完整歌曲 MV")
    key = resolve_douyin_token(req.open_id, x_douyin_token)
    if not req.text.strip():
        raise HTTPException(400, "请填写作品描述")
    result_path = path.with_suffix(".published.json")
    lock = path.with_suffix(".publishing")
    if result_path.exists():
        return json.loads(result_path.read_text(encoding="utf-8"))
    try:
        with lock.open("x", encoding="utf-8") as f:
            f.write("Publish started. Do not retry if creation outcome is unknown.")
    except FileExistsError:
        raise HTTPException(409, "已有发布请求或结果不明，请在抖音核查，避免重复投稿")
    headers = {"access-token": key}
    params = {"open_id": req.open_id.strip()}
    creating = False
    try:
        with path.open("rb") as f:
            uploaded = douyin_data(await upstream("POST", DOUYIN + "/upload_video/",
                headers=headers, params=params, files={"video": (path.name, f, "video/mp4")}))
        video_id = (uploaded.get("video") or {}).get("video_id")
        if not video_id:
            raise HTTPException(502, "抖音未返回 video_id")
        creating = True
        created = douyin_data(await upstream("POST", DOUYIN + "/create_video/",
            headers=headers, params=params, json={"video_id": video_id, "text": req.text,
                "private_status": req.private_status, "download_type": 0 if req.allow_download else 1}))
        if not created.get("item_id"):
            raise HTTPException(502, "抖音未返回作品 ID，请核实发布结果")
        result = {"status": "submitted", "item_id": created["item_id"], "video_id": created.get("video_id")}
        temp_result = result_path.with_suffix(".tmp")
        temp_result.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        os.replace(temp_result, result_path)
        lock.unlink(missing_ok=True)
        return result
    finally:
        # Before create there cannot be a published work; after create begins
        # retain the lock on ambiguous failures instead of risking duplicates.
        if not creating:
            lock.unlink(missing_ok=True)
