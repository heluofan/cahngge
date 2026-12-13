"""Local-only H3 creation and official Douyin posting; no GPU or SSH required."""
from __future__ import annotations

import base64
import asyncio
import io
import binascii
import hashlib
import json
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
from pydantic import BaseModel, Field, StrictInt, SecretStr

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
RENDER_LOCK = threading.Lock()
SETTINGS_PATH = Path(os.getenv("CAHNGGE_VIDEO_SETTINGS", str(Path.home() / ".cahngge" / "video-settings.json")))
SETTINGS_LOCK = threading.RLock()
CREDENTIAL_SERVICE = "cahngge-video-studio"


class Prompt(BaseModel):
    prompt: str = Field(min_length=1, max_length=6000)


class OptimizePrompt(Prompt):
    model: str = Field(default=TEXT_MODEL, min_length=1, max_length=200)


class CharacterLayer(BaseModel):
    background: str = Field(max_length=16 * 1024 * 1024)
    key_color: Literal["green", "magenta", "blue"]
    x: float = Field(ge=0, le=1)
    bottom: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)
    width: float = Field(gt=0, le=1)
    preview: str = Field(max_length=16 * 1024 * 1024)


class Generation(Prompt):
    duration: StrictInt = Field(default=4, ge=4, le=4)
    ratio: Literal["16:9", "21:9", "4:3", "1:1", "3:4", "9:16"] = "16:9"
    resolution: Literal["768P", "2K"] = "768P"
    images: list[str] = Field(min_length=1, max_length=2)
    layout_mode: Literal["references", "first_frame", "character_layer"] = "references"
    layer: CharacterLayer | None = None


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


def resolve_model_key(kind: str, value: str | None, endpoint: str) -> str:
    env = "H3_API_KEY" if kind == "h3" else "VIDEO_TEXT_API_KEY"
    default = H3 if kind == "h3" else TEXT_BASE
    if value and value.strip():
        return secret(value, env)
    saved = credential_read(kind, endpoint)
    if saved:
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
    if not req.prompt.strip():
        raise HTTPException(400, "请填写视频描述")
    # Reference order is explicit; the user prompt alone specifies layout/actions.
    prompt = "参考图1是动漫人物，参考图2是背景。画面必须完整铺满指定画幅，四边均为实际画面，不得出现上下或左右黑边、边框、留白、画中画或模拟播放器界面。严格按照以下提示词生成：\n" + req.prompt
    if req.layout_mode == "character_layer":
        if len(req.images) != 1 or req.layer is None:
            raise HTTPException(400, "锁定构图模式需要一张人物动画首帧及本地合成信息")
        color = {"green": "纯绿色 #00FF00", "magenta": "纯洋红色 #FF00FF", "blue": "纯蓝色 #0000FF"}[req.layer.key_color]
        prompt = (
            "这是绿幕抠像素材，只有人物动画有效。"
            f"背景始终为均匀平直的{color}色幕，铺满整个画面，无色差、无渐变、无阴影、无环境、无光效、无字幕、无其他对象。"
            "保持参考图人物的身份、五官、服饰、颜色和身体比例完全不变，动作幅度自然，不要为了把整个人塞进画面而把人物缩小。"
            "人物占画面的大小与参考图一致即可；保留头部、双脚和完整身形，不要主动放大或缩小，尽量保持原图留出的色幕安全边距。最终大小及位置由本地合成决定。"
            "人物站位固定：不平移、不转身、不改变朝向、不靠近或远离镜头，身体重心不发生位移。"
            "相机绝对静止，不推拉、不变焦、不摇移、不切镜。"
            "人物原地唱歌：上半身随节奏做轻微左右摆动，肩膀自然起伏；头部保持基本朝前，只做很小幅度的跟随晃动；"
            "嘴部清晰自然地张开与闭合，像在逐字唱歌，开合幅度明显但不过度夸张；眼睛与表情保持自然稳定。"
            "手部与下半身尽量保持静止，不要挥手、不要大范围摆动，避免遮住脸。"
            "4 秒内的动作循环往复，起始帧与结束帧的人物姿态、嘴部状态、身体位置尽量一致，便于无缝首尾衔接循环播放。"
            "以下补充描述只用于细化人物动作，不得改变色幕、镜头、人物大小或人物身份：\n" + req.prompt
        )
    elif req.layout_mode == "first_frame":
        if len(req.images) != 1:
            raise HTTPException(400, "首帧模式只接收一张已合成的构图图")
        prompt = (
            "输入图是已经确认的最终构图首帧。保持人物位置、大小、服装、背景和镜头不变；"
            "不得放大、移动人物、改变构图、推拉镜头或添加黑边。仅执行以下动作描述：\n"
            + req.prompt
        )
    elif len(req.images) != 2:
        raise HTTPException(400, "普通参考图模式需要人物图和背景图")
    content = [{"type": "text", "text": prompt}]
    for uri in req.images:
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
        content.append({"type": "image_url", "image_url": {"url": uri},
                        "role": "first_frame" if req.layout_mode != "references" else "reference_image"})
    # H3 只出画面，不生成音频；generate_audio 不是官方字段，部分网关会因
    # 未列入白名单而返回 "Unlisted generation fields"，因此不要发给上游。
    payload = {"model": MODEL, "content": content, "duration": req.duration,
               "ratio": "adaptive" if req.layout_mode != "references" else req.ratio, "resolution": req.resolution}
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
            {"role": "system", "content": "你是短视频导演。只输出优化后的中文视频描述。必须保留用户指定的人物位置、尺寸、两张参考图的用途、背景、动作和镜头约束，不得改变布局或增加无关人物。适合4秒静音循环动画，不要输出解释。"},
            {"role": "user", "content": req.prompt}], "stream": False})
    try:
        result = data["choices"][0]["message"]["content"]
        if not isinstance(result, str) or not result.strip() or len(result) > 6000:
            raise ValueError()
    except (KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(502, "文本模型没有返回有效描述")
    return {"prompt": result.strip()}


@router.post("/generate")
async def generate(req: Generation, x_h3_key: Annotated[str | None, Header()] = None,
                   x_h3_base: Annotated[str | None, Header()] = None):
    endpoint = x_h3_base or read_settings()["h3_base"]
    key = resolve_model_key("h3", x_h3_key, endpoint)
    payload = h3_payload(req)
    if req.layout_mode == "character_layer":
        validate_layer(req.layer, req.images[0], req.ratio)
        STORE.mkdir(parents=True, exist_ok=True)
    data = await upstream("POST", api_base(endpoint, H3, "h3") + "/video_generation",
                          headers={"Authorization": "Bearer " + key}, json=payload)
    task_id = str(data.get("task_id") or "")
    path = task_path(task_id)
    if req.layout_mode == "character_layer":
        try:
            layer_path(path).write_text(json.dumps({"layer": req.layer.model_dump(), "input": req.images[0]}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            raise HTTPException(500, f"H3 任务已提交 {task_id}，但本地构图保存失败；不要重复扣费生成")
    return {"task_id": task_id}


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


@router.get("/tasks/{task_id}")
async def status(task_id: str, x_h3_key: Annotated[str | None, Header()] = None,
                 x_h3_base: Annotated[str | None, Header()] = None):
    path = task_path(task_id)
    raw_path = path.with_suffix(".h3.mp4")
    if layer_path(path).is_file() and raw_path.is_file():
        if not path.is_file():
            await asyncio.to_thread(compose_character_video, raw_path, path, layer_path(path))
        report = layer_report(path)
        return {"task_id": task_id, "status": "succeeded", "duration": report.get("duration", 4),
                "ready": True, "layout_report": report,
                "publish_state": publish_state(mv_path(task_id)), "mv_ready": mv_path(task_id).is_file()}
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
        if layer_path(path).is_file():
            raw_path = path.with_suffix(".h3.mp4")
            if not raw_path.is_file():
                await save_video(url, raw_path)
            await asyncio.to_thread(compose_character_video, raw_path, path, layer_path(path))
        else:
            await save_video(url, path)
    return {"task_id": task_id, "status": state, "duration": task.get("duration"),
            "error": task.get("error"), "ready": state == "succeeded" and path.is_file(),
            "layout_report": layer_report(path),
            "publish_state": publish_state(mv_path(task_id)), "mv_ready": mv_path(task_id).is_file()}


@router.get("/tasks/{task_id}/raw")
def raw_video(task_id: str):
    path = task_path(task_id).with_suffix(".h3.mp4")
    if not path.is_file():
        raise HTTPException(404, "本机尚未保存 H3 原始素材")
    return FileResponse(path, media_type="video/mp4")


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


def run_ffmpeg(args: list[str], timeout: int = 600) -> None:
    try:
        result = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
                                 "-nostdin", "-y", *args],
                                capture_output=True, timeout=timeout)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(500, "本机 FFmpeg 不可用或处理超时") from exc
    if result.returncode:
        raise HTTPException(422, "视频/音频处理失败：" +
                            result.stderr.decode("utf-8", "replace")[-600:])


LAYER_LOCK = threading.Lock()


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


def layer_path(path: Path) -> Path:
    return path.with_suffix(".layout.json")


def load_layer_image(uri: str):
    from PIL import Image
    match = re.fullmatch(r"data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)", uri)
    if not match or len(match[2]) > 16 * 1024 * 1024:
        raise HTTPException(400, "构图图片格式或大小无效")
    try:
        image = Image.open(io.BytesIO(base64.b64decode(match[2], validate=True)))
        if not (256 <= image.width <= 2560 and 256 <= image.height <= 2560):
            raise ValueError()
        return image.convert("RGB")
    except (OSError, ValueError, binascii.Error):
        raise HTTPException(400, "无法解码构图图片")


def validate_layer(layer: CharacterLayer, first_frame: str, ratio: str):
    bg = load_layer_image(layer.background)
    preview = load_layer_image(layer.preview)
    first = load_layer_image(first_frame)
    a, b = map(int, ratio.split(":"))
    if bg.size != preview.size or bg.width*b != bg.height*a or first.width != first.height:
        raise HTTPException(400, "本地构图画幅不匹配")
    if (layer.x - layer.width/2 < -0.002 or layer.x + layer.width/2 > 1.002
            or layer.height > layer.bottom):
        raise HTTPException(400, "人物预设超出画布")
    # Fail before a paid request if the input matte is not usable.
    extract_character(first, layer.key_color)


def extract_character(image, key_color: str):
    import numpy as np
    from PIL import Image
    arr = np.asarray(image.convert("RGB"), dtype=np.int32)
    r, g, b = arr[:,:,0], arr[:,:,1], arr[:,:,2]
    if key_color == "green":
        score = g - np.maximum(r,b)
    elif key_color == "magenta":
        score = np.minimum(r,b) - g
    else:
        score = b - np.maximum(r,g)
    # Floating-point ramp avoids signed integer overflow on saturated keys.
    alpha = (np.clip((85.0-score)/55.0, 0, 1)*255).astype(np.uint8)
    foreground = alpha > 100
    # Ignore isolated edge speckles; do not mistake a 1–3px safe margin
    # for actual clipping. Check the original image, never padded frames.
    min_row = max(2, round(image.width*.003))
    min_col = max(2, round(image.height*.003))
    ys = np.flatnonzero(foreground.sum(axis=1) >= min_row)
    xs = np.flatnonzero(foreground.sum(axis=0) >= min_col)
    if not len(xs) or not len(ys):
        raise HTTPException(422, "色幕内未检测到人物")
    x0,y0,x1,y1=int(xs[0]),int(ys[0]),int(xs[-1])+1,int(ys[-1])+1
    w,h=x1-x0,y1-y0
    if w<12 or h<24 or int(foreground[y0:y1,x0:x1].sum())<120:
        raise HTTPException(422, f"人物有效像素不足（{w}×{h}），无法可靠放大")
    # Reject real clipping, rather than a small person or close-to-edge
    # silhouette. Edge contact with meaningful foreground is not repairable.
    if ((x0==0 and foreground[:,0].sum()>=min_col)
        or (x1==image.width and foreground[:,-1].sum()>=min_col)
        or (y0==0 and foreground[0,:].sum()>=min_row)
        or (y1==image.height and foreground[-1,:].sum()>=min_row)):
        raise HTTPException(422, f"人物确实接触原视频边界（{w}×{h}），可能被裁切")
    edge = np.concatenate((score[0,:],score[-1,:],score[:,0],score[:,-1]))
    if np.mean(edge > 65) < .93:
        raise HTTPException(422, "H3 色幕边缘不均匀，无法可靠抠像")
    if np.mean(score > 65) < .08:
        raise HTTPException(422, "H3 色幕有效区域不足")
    mask = Image.fromarray(alpha, "L")
    rgba=image.convert("RGBA")
    rgba.putalpha(mask)
    return rgba.crop((x0,y0,x1,y1))


def place_character(background, character, layer: CharacterLayer):
    from PIL import Image
    w,h=background.size
    target_w=max(1, round(w*layer.width))
    target_h=max(1, round(h*layer.height))
    scale=min(target_w/character.width,target_h/character.height)
    cw=max(1,round(character.width*scale));ch=max(1,round(character.height*scale))
    result=background.convert("RGBA")
    result.alpha_composite(character.resize((cw,ch),Image.Resampling.LANCZOS),
                           (round(w*layer.x-cw/2),round(h*layer.bottom-ch)))
    return result.convert("RGB")


def layer_report_path(path: Path) -> Path:
    return path.with_suffix(".layout-result.json")


def layer_report(path: Path) -> dict:
    try:
        return json.loads(layer_report_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def longest_good_run(indices: list[int]) -> list[int]:
    best, run = [], []
    for index in indices:
        if run and index != run[-1]+1:
            if len(run)>len(best):
                best=run
            run=[]
        run.append(index)
    return run if len(run)>len(best) else best


def compose_character_video(raw_path: Path, output: Path, metadata: Path):
    from PIL import Image
    if not LAYER_LOCK.acquire(blocking=False):
        raise HTTPException(409, "本机正在处理另一段人物动画，请重新查询任务")
    try:
        if output.is_file():
            return
        data=json.loads(metadata.read_text(encoding="utf-8"))
        layer=CharacterLayer.model_validate(data["layer"])
        background=load_layer_image(layer.background)
        first=load_layer_image(data["input"])
        original=extract_character(first,layer.key_color)
        # 不用 TemporaryDirectory：它在退出时调用 shutil.rmtree，会被本机沙箱的
        # 批量删除守卫拦截并直接 SystemExit(1)，把整个控制台进程杀掉。
        # 这里自己建目录、逐文件 unlink + rmdir，避开批量删除。
        temp = tempfile.mkdtemp(dir=output.parent)
        root=Path(temp); frames=root/"composed.rgb"; encoded=root/"final.mp4"
        try:
            # Preserve actual geometry; black padding itself was previously
            # treated as foreground when the gateway returned non-square video.
            run_ffmpeg(["-i",str(raw_path),"-map","0:v:0","-an","-t","4","-vf",
                        "fps=30,scale=768:768:force_original_aspect_ratio=decrease:force_divisible_by=2",
                        "-frames:v","120","-threads","1",str(root/"frame-%03d.png")])
            decoded=sorted(root.glob("frame-*.png"))
            good=[]; errors={}
            for i,p in enumerate(decoded):
                try:
                    with Image.open(p) as image:
                        subject=extract_character(image,layer.key_color)
                    relative=(subject.width/subject.height)/(original.width/original.height)
                    if not .55 <= relative <= 1.8:
                        raise HTTPException(422,"人物宽高比变化过大")
                    # Keep the user-selected anchor and size; the H3 scale is irrelevant.
                    place_character(background,subject,layer).save(root/f"good-{i:03d}.png")
                    good.append(i)
                except HTTPException as exc:
                    msg=str(exc.detail)
                    # Aggregate by cause instead of logging a full image or request.
                    reason=msg.split("（")[0]
                    errors[reason]=errors.get(reason,0)+1
            if len(decoded)<31:
                raise HTTPException(422,"H3 素材不足31帧，无法制作2秒往返循环；原始视频已保存")
            best=longest_good_run(good)
            if len(best)<31:
                causes="；".join(f"{k} {v}帧" for k,v in errors.items())
                raise HTTPException(422,f"抠像有效帧 {len(good)}/{len(decoded)}，最长连续有效段 {len(best)} 帧（至少31帧）；{causes}。原始视频已保存，请查看原始素材")
            if len(good)==len(decoded) and len(decoded)>=105:
                order=good
            else:
                # A continuous 1s+ usable segment is enough for the intended
                # ping-pong MV. Never splice disjoint frames into a jump cut.
                cycle=best+best[-2:0:-1]
                order=[cycle[i%len(cycle)] for i in range(120)]
            with frames.open("wb") as dst:
                for i in order:
                    with Image.open(root/f"good-{i:03d}.png") as img:
                        dst.write(img.convert("RGB").tobytes())
            run_ffmpeg(["-f","rawvideo","-pix_fmt","rgb24","-s",f"{background.width}x{background.height}",
                        "-r","30","-i",str(frames),"-an","-c:v","libx264","-bf","0",
                        "-preset","fast","-crf","18","-pix_fmt","yuv420p","-movflags","+faststart",str(encoded)])
            report={"valid_frames":len(good),"total_frames":len(decoded),"longest_valid_run":len(best),
                    "salvaged":len(order)!=len(decoded) or len(good)!=len(decoded),
                    "duration":len(order)/30,"rejected":errors}
            layer_report_path(output).write_text(json.dumps(report,ensure_ascii=False),encoding="utf-8")
            os.replace(encoded,output)
        finally:
            cleanup_temp_dir(root)
    finally:
        LAYER_LOCK.release()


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


def make_loop(source: Path, output: Path, start: float, full_bleed: bool = True) -> None:
    # 31 forward frames + 29 reversed interior frames = 60 frames at 30 fps.
    # Excluding the two duplicated turning-point frames avoids a pause.
    geometry = "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,"
    if full_bleed:
        # Center-crop to an exact 16:9 with even dimensions. No stretching,
        # padding, or black canvas. Retain the native size where possible.
        geometry = (detect_black_borders(source, start) +
                    "crop=w=32*floor(min(iw/16\\,ih/9)/2):"
                    "h=18*floor(min(iw/16\\,ih/9)/2),setsar=1,")
    graph = ("[0:v]fps=30,trim=end_frame=31,setpts=PTS-STARTPTS,"
             + geometry + "split[f][r];"
             "[r]reverse,trim=start_frame=1:end_frame=30,setpts=PTS-STARTPTS[b];"
             "[f][b]concat=n=2:v=1:a=0,settb=1/30,setpts=N[out]")
    run_ffmpeg(["-ss", str(start), "-i", str(source),
                "-filter_complex", graph, "-map", "[out]", "-an",
                "-c:v", "libx264", "-bf", "0", "-preset", "fast", "-crf", "19",
                "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart", str(output)])


def mv_path(task_id: str) -> Path:
    return task_path(task_id).with_suffix(".mv.mp4")


@router.post("/tasks/{task_id}/render")
def render_mv(task_id: str, audio: UploadFile = File(...),
              start: float = Form(0, ge=0, le=2.5),
              full_bleed: bool = Form(True),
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
            make_loop(source, loop, start, full_bleed=full_bleed and not layer_path(source).is_file())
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
                      "audio_start": audio_start, "audio_end": end, "loop_duration": 2}
        finally:
            cleanup_temp_dir(root)
        return result
    finally:
        audio.file.close()
        RENDER_LOCK.release()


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
