"""Local-only H3 creation and official Douyin posting; no GPU or SSH required."""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Header
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StrictInt

router = APIRouter(prefix="/local/video")
MODEL = "MiniMax-H3"
H3 = os.getenv("H3_API_BASE", "https://api.minimax.io").rstrip("/")
TEXT_BASE = os.getenv("VIDEO_TEXT_BASE", "https://api.minimax.io/v1").rstrip("/")
TEXT_MODEL = os.getenv("VIDEO_TEXT_MODEL", "MiniMax-M3")
DOUYIN = "https://open.douyin.com/api/douyin/v1/video"
STORE = Path(os.getenv("CAHNGGE_VIDEO_DIR", str(Path.home() / ".cahngge" / "videos")))
MAX_VIDEO = 128 * 1024 * 1024


class Prompt(BaseModel):
    prompt: str = Field(min_length=1, max_length=6000)


class Generation(Prompt):
    duration: StrictInt = Field(default=15, ge=4, le=15)
    ratio: Literal["9:16", "16:9", "1:1", "3:4", "4:3", "21:9"] = "9:16"
    resolution: Literal["768P", "2K"] = "768P"
    images: list[str] = Field(min_length=1, max_length=9)
    generate_audio: bool = True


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


def task_path(task_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
        raise HTTPException(400, "无效的任务 ID")
    return STORE / (task_id + ".mp4")


def h3_payload(req: Generation) -> dict:
    if not req.prompt.strip():
        raise HTTPException(400, "请填写视频描述")
    content = [{"type": "text", "text": req.prompt}]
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
        content.append({"type": "image_url", "image_url": {"url": uri}, "role": "reference_image"})
    payload = {"model": MODEL, "content": content, "duration": req.duration,
               "ratio": req.ratio, "resolution": req.resolution, "generate_audio": req.generate_audio}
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


@router.get("/config")
def config():
    return {"video_model": MODEL, "text_model": TEXT_MODEL,
            "h3_configured": bool(os.getenv("H3_API_KEY")),
            "text_configured": bool(os.getenv("VIDEO_TEXT_API_KEY")),
            "douyin_configured": bool(os.getenv("DOUYIN_ACCESS_TOKEN"))}


@router.post("/optimize")
async def optimize(req: Prompt, x_text_key: str | None = Header(None)):
    key = secret(x_text_key, "VIDEO_TEXT_API_KEY")
    data = await upstream("POST", TEXT_BASE + "/chat/completions",
        headers={"Authorization": "Bearer " + key},
        json={"model": TEXT_MODEL, "messages": [
            {"role": "system", "content": "你是短视频导演。只输出优化后的中文视频生成描述，保留用户角色和主题，明确主体动作、镜头、光线、场景和声音，适合4至15秒。不要添加无关角色或改变用户意图，不要输出解释。"},
            {"role": "user", "content": req.prompt}], "stream": False})
    try:
        result = data["choices"][0]["message"]["content"]
        if not isinstance(result, str) or not result.strip() or len(result) > 6000:
            raise ValueError()
    except (KeyError, IndexError, TypeError, ValueError):
        raise HTTPException(502, "文本模型没有返回有效描述")
    return {"prompt": result.strip()}


@router.post("/generate")
async def generate(req: Generation, x_h3_key: str | None = Header(None)):
    key = secret(x_h3_key, "H3_API_KEY")
    data = await upstream("POST", H3 + "/v2/video_generation",
                          headers={"Authorization": "Bearer " + key}, json=h3_payload(req))
    task_id = str(data.get("task_id") or "")
    task_path(task_id)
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
async def status(task_id: str, x_h3_key: str | None = Header(None)):
    path = task_path(task_id)
    key = secret(x_h3_key, "H3_API_KEY")
    data = await upstream("GET", H3 + "/v2/query/video_generation/" + task_id,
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
            "publish_state": publish_state(path)}


@router.get("/tasks/{task_id}/video")
def video(task_id: str):
    path = task_path(task_id)
    if not path.is_file():
        raise HTTPException(404, "视频还未下载完成")
    return FileResponse(path, media_type="video/mp4")


def publish_state(path: Path) -> str:
    if path.with_suffix(".published.json").is_file():
        return "submitted"
    if path.with_suffix(".publishing").is_file():
        return "uncertain"
    return "new"


@router.post("/tasks/{task_id}/publish")
async def publish(task_id: str, req: Publish, x_douyin_token: str | None = Header(None)):
    path = task_path(task_id)
    if not path.is_file():
        raise HTTPException(404, "请先生成并预览视频")
    key = secret(x_douyin_token, "DOUYIN_ACCESS_TOKEN")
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
    params = {"open_id": req.open_id}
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
