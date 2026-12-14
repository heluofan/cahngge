from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.audio_pipeline import find_demucs_stems
from backend.voice_style import VoiceStyle
from backend.rvc_assets import validate_rvc_hubert_config
from backend.pitch_batch import (
    MAX_PARALLEL_PITCH_VARIANTS, MIN_PITCH_WORKER_FREE_VRAM_MB,
    worker_limit, is_cuda_oom, build_pitch_archive,
)

ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = ROOT / "frontend"
SEEDVC_DIR = Path(os.getenv("SEEDVC_DIR", str(ROOT / "third_party" / "seed-vc"))).resolve()
DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data"))).resolve()
WORKSPACE_ROOT = Path(os.getenv("WORKSPACE_ROOT", str(DATA_DIR / "workspace"))).resolve()
OUTPUTS_DIR = WORKSPACE_ROOT / "outputs"
PROFILES_DIR = DATA_DIR / "profiles"
JOBS_DIR = DATA_DIR / "jobs"
TMP_DIR = DATA_DIR / "tmp"
API_TOKEN = os.getenv("API_TOKEN", "").strip()
CORS_ORIGINS = [
    item.strip()
    for item in os.getenv(
        "CORS_ORIGINS",
        "https://heluofan.github.io,http://localhost:8080,http://127.0.0.1:8080",
    ).split(",")
    if item.strip()
]

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "250"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
MAX_AUDIO_MINUTES = int(os.getenv("MAX_AUDIO_MINUTES", "15"))
DEMUCS_MODEL = os.getenv("DEMUCS_MODEL", "htdemucs").strip() or "htdemucs"
# Match the separator used by Pallas-Bot-AI's production singing pipeline.
# PyMSS remains available as an explicit experimental alternative.
RVC_SEPARATOR = os.getenv("RVC_SEPARATOR", "demucs").strip().lower()
RVC_DEMUCS_MODEL = os.getenv("RVC_DEMUCS_MODEL", "hdemucs_mmi").strip() or "hdemucs_mmi"
PYMSS_VOCAL_MODEL = os.getenv(
    "PYMSS_VOCAL_MODEL", "model_bs_roformer_ep_368_sdr_12.9628.ckpt"
)
PYMSS_MODEL_DIR = Path(
    os.getenv("PYMSS_MODEL_DIR", str(DATA_DIR / "models" / "pymss"))
).resolve()
if RVC_SEPARATOR not in {"demucs", "pymss"}:
    raise RuntimeError("RVC_SEPARATOR must be either 'demucs' or 'pymss'.")
PROFILE_ID = "wakaba-mutsumi"
PROFILE_NAME = "若叶睦"
RVC_DIR = Path(os.getenv("RVC_DIR", str(ROOT / "third_party" / "rvc"))).resolve()
RVC_EXPECTED_COMMIT = "4338f12c3c28c80b3ac015e2d0df66c41592746d"
RVC_PYTHON = Path(os.getenv("RVC_PYTHON", str(ROOT / ".venv-rvc" / "bin" / "python"))).resolve()
RVC_MODEL = Path(os.getenv("MUTSUMI_RVC_MODEL", str(DATA_DIR / "models" / PROFILE_ID / "mutsumi.pth"))).resolve()
RVC_INDEX = Path(os.getenv("MUTSUMI_RVC_INDEX", str(DATA_DIR / "models" / PROFILE_ID / "added_IVF345_Flat_nprobe_1_mutsumi_v2.index"))).resolve()
ALLOWED_EXTENSIONS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".aac"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
GPU_LOCK = threading.Semaphore(1)
PITCH_SHIFTS = tuple(range(-12, 13))
# 默认只出原调；要别的半音由前端勾选后通过 pitches 字段传进来。
DEFAULT_PITCHES = (0,)


def parse_pitch_selection(raw: str | None) -> tuple[int, ...]:
    """把 "0,-2,+3" 解析成去重、按离原调远近排序的半音元组。"""
    text = (raw or "").replace("，", ",").replace(";", ",").replace(" ", ",")
    picked: set[int] = set()
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            value = int(chunk.lstrip("+"))
        except ValueError as exc:
            raise ValueError(f"半音值「{chunk}」不是整数。") from exc
        if value not in PITCH_SHIFTS:
            raise ValueError(f"半音值 {value} 超出 −12 到 +12 的范围。")
        picked.add(value)
    if not picked:
        raise ValueError("请至少勾选一个要生成的半音。")
    return tuple(sorted(picked, key=lambda pitch: (abs(pitch), pitch)))

# One conversion job per API process; each GPU wave is admitted by free VRAM.
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()

for directory in (PROFILES_DIR, JOBS_DIR, TMP_DIR, WORKSPACE_ROOT, OUTPUTS_DIR):
    directory.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Anime Voice Cover Studio",
    version="0.2.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.middleware("http")
async def require_api_token(request, call_next):
    if request.url.path.startswith("/api/") and request.method != "OPTIONS":
        if not API_TOKEN:
            return JSONResponse(
                status_code=503,
                content={"detail": "服务器尚未配置 API_TOKEN。请运行 scripts/install.sh 并使用 scripts/start_server.sh 启动。"},
            )
        authorization = request.headers.get("authorization", "")
        scheme, _, supplied = authorization.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(supplied, API_TOKEN):
            return JSONResponse(
                status_code=401,
                content={"detail": "服务器密钥错误或已失效，请在服务器设置中重新连接。"},
            )
    return await call_next(request)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def update_job(job_id: str, **changes: Any) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(changes)
            JOBS[job_id]["updated_at"] = now_iso()


def add_log(job_id: str, line: str) -> None:
    line = line.strip()
    if not line:
        return
    with JOBS_LOCK:
        if job_id in JOBS:
            logs = JOBS[job_id].setdefault("logs", [])
            logs.append(line[-500:])
            JOBS[job_id]["logs"] = logs[-30:]


def run_command(
    job_id: str,
    command: list[str],
    cwd: Path | None = None,
    stage: str | None = None,
) -> None:
    if stage:
        update_job(job_id, stage=stage)
    add_log(job_id, "$ " + " ".join(command))
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    process = subprocess.Popen(
        command,
        cwd=str(cwd) if cwd else str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        env=env,
    )
    assert process.stdout is not None
    recent: deque[str] = deque(maxlen=24)
    oom = False
    for line in process.stdout:
        recent.append(line.strip()[-500:])
        oom = oom or is_cuda_oom(line)
        add_log(job_id, line)
    return_code = process.wait()
    if return_code != 0:
        prefix = "CUDA out of memory; " if oom else ""
        raise RuntimeError(
            prefix + f"Command failed with exit code {return_code}: " + " | ".join(recent)
        )


def probe_duration(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ValueError("无法读取媒体文件，请确认文件没有损坏。")
    try:
        return float(result.stdout.strip())
    except ValueError as exc:
        raise ValueError("媒体时长无法识别。") from exc


def has_audio_stream(path: Path) -> bool:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=index", "-of", "csv=p=0", str(path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ValueError("无法读取视频音轨信息：" + (result.stderr or result.stdout)[-800:])
    return bool(result.stdout.strip())


def probe_loudness(path: Path) -> dict[str, float]:
    """Measure decoded audio loudness so silent/near-silent intermediates are not accepted."""
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
            "-af", "volumedetect", "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "无法分析音频音量：" + (result.stderr or result.stdout)[-1200:]
        )
    output = result.stderr + "\n" + result.stdout

    def read_db(field: str) -> float:
        match = re.search(
            rf"{field}:\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB",
            output,
            flags=re.IGNORECASE,
        )
        if not match:
            raise RuntimeError(f"FFmpeg 未返回 {field} 音量数据。")
        return -120.0 if match.group(1).lower() == "-inf" else float(match.group(1))

    return {"mean_db": read_db("mean_volume"), "peak_db": read_db("max_volume")}


def log_audio_diagnostics(job_id: str, label: str, path: Path) -> dict[str, float]:
    duration = probe_duration(path)
    levels = probe_loudness(path)
    add_log(
        job_id,
        f"[音频诊断] {label}: duration={duration:.2f}s, "
        f"mean={levels['mean_db']:.1f}dB, peak={levels['peak_db']:.1f}dB",
    )
    return levels


def assert_audio_present(
    job_id: str,
    label: str,
    path: Path,
    min_mean_db: float = -65.0,
    min_peak_db: float = -45.0,
) -> dict[str, float]:
    levels = log_audio_diagnostics(job_id, label, path)
    if levels["mean_db"] <= min_mean_db and levels["peak_db"] <= min_peak_db:
        raise RuntimeError(
            f"{label} 接近静音：平均音量 {levels['mean_db']:.1f} dB，"
            f"峰值 {levels['peak_db']:.1f} dB。任务已停止，避免把无声结果标记为成功。"
        )
    return levels


def calculate_vocal_gain_db(
    source_levels: dict[str, float],
    converted_levels: dict[str, float],
    instrumental_levels: dict[str, float] | None = None,
) -> float:
    """Match converted vocals to source loudness and keep them near the backing level."""
    mean_loss = source_levels["mean_db"] - converted_levels["mean_db"]
    peak_loss = source_levels["peak_db"] - converted_levels["peak_db"]
    if mean_loss > 24.0 and peak_loss > 15.0:
        raise RuntimeError(
            "音色转换输出的人声远低于原始人声："
            f"平均音量差 {mean_loss:.1f} dB、峰值差 {peak_loss:.1f} dB。"
            "转换结果疑似接近静音，已停止导出；请检查 RVC/Seed-VC 模型和转换日志。"
        )

    target_mean_db = source_levels["mean_db"]
    if instrumental_levels is not None:
        target_mean_db = max(target_mean_db, instrumental_levels["mean_db"] - 8.0)
    requested_gain_db = target_mean_db - converted_levels["mean_db"]
    # RVC already restores the source RMS envelope; keep post-gain deliberately mild.
    return round(max(-6.0, min(6.0, requested_gain_db)), 1)


def safe_stem(filename: str) -> str:
    stem = Path(filename or "audio").stem
    stem = re.sub(r"[^0-9A-Za-z一-龥ぁ-んァ-ン_-]+", "_", stem).strip("_")
    return (stem or "audio")[:80]


async def save_upload(
    upload: UploadFile,
    destination: Path,
    allow_video: bool = False,
) -> int:
    suffix = Path(upload.filename or "").suffix.lower()
    allowed_extensions = ALLOWED_EXTENSIONS | (VIDEO_EXTENSIONS if allow_video else set())
    if suffix not in allowed_extensions:
        detail = (
            "不支持的媒体格式。请上传 WAV、MP3、FLAC、M4A、OGG、OPUS，"
            "或 MP4、MOV、M4V、MKV、WEBM、AVI 视频。"
            if allow_video
            else "不支持的音频格式。请上传 WAV、MP3、FLAC、M4A、OGG 或 OPUS。"
        )
        raise HTTPException(status_code=400, detail=detail)
    size = 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open("wb") as output:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件超过 {MAX_UPLOAD_MB} MB 上传限制。",
                    )
                output.write(chunk)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    if size == 0:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="上传文件为空。")
    return size


def profile_reference() -> Path:
    return PROFILES_DIR / PROFILE_ID / "reference.wav"


def rvc_model_ready() -> bool:
    return RVC_MODEL.is_file() and RVC_INDEX.is_file()


def rvc_runtime_ready() -> bool:
    required = (
        RVC_DIR / "infer" / "module" / "models.py",
        RVC_DIR / "infer" / "vc" / "pipeline.py",
        RVC_DIR / "infer" / "hubert.py",
        RVC_DIR / "assets" / "hubert_base" / "config.json",
        RVC_DIR / "assets" / "hubert_base" / "preprocessor_config.json",
        RVC_DIR / "assets" / "hubert_base" / "pytorch_model.bin",
        RVC_DIR / "assets" / "rmvpe" / "rmvpe.pt",
        ROOT / "scripts" / "infer_mutsumi_rvc.py",
    )
    if RVC_SEPARATOR == "pymss":
        required += (RVC_DIR / "tools" / "pymss" / "cli.py",)
    if not RVC_PYTHON.is_file() or not all(path.is_file() for path in required):
        return False
    try:
        validate_rvc_hubert_config(RVC_DIR / "assets" / "hubert_base" / "config.json")
    except (OSError, ValueError):
        return False
    try:
        result = subprocess.run(
            ["git", "-C", str(RVC_DIR), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.returncode == 0 and result.stdout.strip() == RVC_EXPECTED_COMMIT
    except (OSError, subprocess.SubprocessError):
        return False


def profile_engine() -> str | None:
    if rvc_model_ready() and rvc_runtime_ready():
        return "rvc"
    if profile_reference().is_file() and (SEEDVC_DIR / "inference.py").is_file():
        return "seedvc"
    return None


def profile_ready() -> bool:
    return profile_engine() is not None


def get_gpu_info() -> dict[str, Any]:
    try:
        import torch
        available = torch.cuda.is_available()
        names = (
            [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]
            if available else []
        )
        return {
            "cuda_available": available,
            "gpu_names": names,
            "torch_version": torch.__version__,
            "cuda_version": torch.version.cuda,
        }
    except Exception as exc:
        return {"cuda_available": False, "gpu_names": [], "error": str(exc)}


def get_pitch_worker_limit() -> tuple[int, int | None]:
    """Choose a safe batch concurrency from free VRAM on the selected physical GPU."""
    gpu_id = os.getenv("GPU_ID", "2").strip()
    if not gpu_id.isdigit() or not shutil.which("nvidia-smi"):
        raise RuntimeError("无法查询目标 GPU 显存；为避免显存溢出，暂不启动批量推理。")
    try:
        result = subprocess.run(
            [
                "nvidia-smi", "--id", gpu_id,
                "--query-gpu=memory.free", "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        free_mb = int(result.stdout.strip().splitlines()[0]) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        free_mb = None
    if free_mb is None:
        raise RuntimeError(f"无法读取 GPU {gpu_id} 可用显存；为避免显存溢出，暂不启动批量推理。")
    if free_mb < MIN_PITCH_WORKER_FREE_VRAM_MB:
        raise RuntimeError(
            f"GPU {gpu_id} 当前仅剩 {free_mb / 1024:.1f} GB 显存；"
            f"至少需要 {MIN_PITCH_WORKER_FREE_VRAM_MB / 1024:.0f} GB 才开始 RVC 批量推理。"
        )
    return worker_limit(free_mb), free_mb


def wait_pitch_worker_limit(job_id: str) -> tuple[int, int | None]:
    """Allow recently exited workers to release CUDA memory before the next wave."""
    for attempt in range(7):
        try:
            return get_pitch_worker_limit()
        except RuntimeError as exc:
            if attempt == 6:
                raise
            if attempt == 0:
                add_log(job_id, f"[显存] {exc} 等待显存释放后重查。")
            time.sleep(5)
    raise AssertionError("unreachable")


def workspace_path(relative_path: str = ".") -> Path:
    raw = (relative_path or ".").replace("\\", "/").strip()
    candidate = Path(raw)
    if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
        raise HTTPException(status_code=400, detail="目录只能在服务器工作区内选择。")
    target = (WORKSPACE_ROOT / candidate).resolve()
    try:
        target.relative_to(WORKSPACE_ROOT)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="不能访问工作区以外的服务器目录。") from exc
    return target


def workspace_relative(path: Path) -> str:
    relative = path.relative_to(WORKSPACE_ROOT)
    return relative.as_posix() if relative.parts else "."


def list_workspace_folders(relative_path: str = ".") -> dict[str, Any]:
    current = workspace_path(relative_path)
    if not current.exists() or not current.is_dir():
        raise HTTPException(status_code=404, detail="服务器目录不存在。")
    folders = []
    for child in sorted(current.iterdir(), key=lambda item: item.name.lower()):
        try:
            resolved = child.resolve()
            resolved.relative_to(WORKSPACE_ROOT)
        except (OSError, ValueError):
            continue
        if child.is_dir():
            folders.append({
                "name": child.name,
                "path": workspace_relative(resolved),
            })
    relative = workspace_relative(current)
    parent = workspace_relative(current.parent) if current != WORKSPACE_ROOT else None
    return {
        "workspace_label": WORKSPACE_ROOT.name,
        "current": relative,
        "parent": parent,
        "directories": folders,
    }


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    page = FRONTEND_DIR / "index.html"
    if not page.is_file():
        raise HTTPException(status_code=500, detail="前端文件不存在。")
    html = page.read_text(encoding="utf-8")
    html = html.replace('href="./style.css"', 'href="/static/style.css"')
    html = html.replace('src="./app.js"', 'src="/static/app.js"')
    return HTMLResponse(html)


@app.get("/api/storage/browse")
def browse_workspace(path: str = ".") -> dict[str, Any]:
    return list_workspace_folders(path)


@app.post("/api/storage/mkdir")
def create_workspace_folder(payload: dict[str, str]) -> dict[str, Any]:
    name = (payload.get("name") or "").strip()
    parent = payload.get("parent") or "."
    if (
        not name
        or name in {".", ".."}
        or len(name) > 64
        or not re.fullmatch(r"[0-9A-Za-z一-龥ぁ-んァ-ン _.-]+", name)
    ):
        raise HTTPException(status_code=400, detail="文件夹名称不合法。")
    parent_path = workspace_path(parent)
    if not parent_path.exists() or not parent_path.is_dir():
        raise HTTPException(status_code=404, detail="父目录不存在。")
    destination = workspace_path(workspace_relative(parent_path) + "/" + name)
    try:
        destination.mkdir(exist_ok=False)
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail="同名文件夹已经存在。") from exc
    return list_workspace_folders(workspace_relative(parent_path))


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "pitch_batch_size": len(PITCH_SHIFTS),
        "pitch_batch_min_semitones": min(PITCH_SHIFTS),
        "pitch_batch_max_semitones": max(PITCH_SHIFTS),
        "pitch_options": list(PITCH_SHIFTS),
        "default_pitches": list(DEFAULT_PITCHES),
        "max_parallel_pitch_variants": MAX_PARALLEL_PITCH_VARIANTS,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "ffprobe": shutil.which("ffprobe") is not None,
        "seedvc_installed": (SEEDVC_DIR / "inference.py").is_file(),
        "rvc_installed": rvc_runtime_ready(),
        "rvc_model_ready": rvc_model_ready(),
        "profile_engine": profile_engine(),
        "profile_ready": profile_ready(),
        "profile_name": PROFILE_NAME,
        "workspace_label": WORKSPACE_ROOT.name,
        "selected_physical_gpu_id": os.getenv("GPU_ID", "2"),
        "visible_cuda_devices": int(os.getenv("CUDA_VISIBLE_DEVICES", "2").count(",") + 1),
        "token_configured": bool(API_TOKEN),
        **get_gpu_info(),
    }


@app.get("/api/profiles")
def list_profiles() -> dict[str, Any]:
    engine = profile_engine()
    return {
        "profiles": [{
            "id": PROFILE_ID,
            "name": PROFILE_NAME,
            "ready": engine is not None,
            "engine": engine,
            "rvc_model_ready": rvc_model_ready(),
            "rvc_runtime_ready": rvc_runtime_ready(),
            "reference_ready": profile_reference().is_file(),
            "needs_reference": engine != "rvc",
            "reference_url": f"/api/profiles/{PROFILE_ID}/reference" if profile_reference().is_file() else None,
        }]
    }


@app.get("/api/profiles/{profile_id}/reference")
def get_profile_reference(profile_id: str) -> FileResponse:
    if profile_id != PROFILE_ID or not profile_ready():
        raise HTTPException(status_code=404, detail="角色参考音频尚未配置。")
    return FileResponse(
        profile_reference(),
        media_type="audio/wav",
        filename=f"{PROFILE_ID}-reference.wav",
    )


@app.post("/api/profiles/wakaba-mutsumi")
async def upload_profile(
    file: UploadFile = File(...),
    consent_confirmed: bool = Form(False),
) -> dict[str, Any]:
    if not consent_confirmed:
        raise HTTPException(
            status_code=400,
            detail="请先确认你有权使用这段参考音频。",
        )
    raw_path = TMP_DIR / f"profile-{uuid.uuid4().hex}{Path(file.filename or '').suffix.lower()}"
    await save_upload(file, raw_path)
    try:
        try:
            duration = probe_duration(raw_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if duration < 1.0 or duration > 120:
            raise HTTPException(
                status_code=400,
                detail="参考音频建议 3–25 秒，最多允许上传 120 秒。",
            )
        profile_dir = PROFILES_DIR / PROFILE_ID
        profile_dir.mkdir(parents=True, exist_ok=True)
        output_path = profile_reference()
        command = [
            "ffmpeg", "-y", "-i", str(raw_path), "-vn", "-t", "25",
            "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(output_path),
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail="参考音频转换失败，请检查文件。")
        metadata = {
            "profile_id": PROFILE_ID,
            "display_name": PROFILE_NAME,
            "consent_confirmed": True,
            "consent_recorded_at": now_iso(),
            "source_filename": Path(file.filename or "reference").name,
            "source_duration_seconds": round(duration, 2),
            "stored_duration_seconds": round(min(duration, 25), 2),
        }
        (profile_dir / "profile.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {
            "ok": True,
            "profile": {
                "id": PROFILE_ID,
                "name": PROFILE_NAME,
                "ready": True,
                "duration_seconds": metadata["stored_duration_seconds"],
            },
        }
    finally:
        raw_path.unlink(missing_ok=True)


@app.post("/api/convert")
async def create_conversion(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    profile_id: str = Form(PROFILE_ID),
    source_is_vocal: bool = Form(False),
    output_vocal_only: bool = Form(True),
    formant_scale: float = Form(1.0),
    brightness_db: float = Form(0.0),
    warmth_db: float = Form(0.0),
    index_rate: float = Form(0.55),
    protect: float = Form(0.40),
    rms_mix_rate: float = Form(0.25),
    f0_method: str = Form("rmvpe"),
    artifact_guard: bool = Form(False),
    diffusion_steps: int = Form(40),
    output_format: str = Form("mp3"),
    output_dir: str = Form("outputs"),
    pitches: str = Form("0"),
    rights_confirmed: bool = Form(False),
) -> dict[str, Any]:
    if profile_id != PROFILE_ID:
        raise HTTPException(status_code=400, detail="未知角色档案。")
    engine = profile_engine()
    if engine is None:
        if rvc_model_ready() and not rvc_runtime_ready():
            raise HTTPException(status_code=503, detail="已找到若叶睦 RVC 模型，但 RVC 运行环境尚未安装。请执行 bash scripts/install_rvc.sh。")
        if not (SEEDVC_DIR / "inference.py").is_file():
            raise HTTPException(status_code=503, detail="Seed-VC 尚未安装。请在服务器执行 bash scripts/install.sh。")
        raise HTTPException(status_code=400, detail="请先安装若叶睦 RVC 模型，或上传一次参考音频启用 Seed-VC 备用引擎。")
    if not rights_confirmed:
        raise HTTPException(status_code=400, detail="请确认你有权使用上传的歌曲及当前选择的角色音色资源。")
    try:
        style = VoiceStyle(formant_scale, brightness_db, warmth_db, index_rate, protect, rms_mix_rate, f0_method)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if engine != "rvc" and style != VoiceStyle():
        raise HTTPException(status_code=400, detail="音色调节面板仅支持 RVC 模式。")
    if diffusion_steps < 20 or diffusion_steps > 60:
        raise HTTPException(status_code=400, detail="扩散步数范围为 20 到 60。")
    if output_format not in {"wav", "mp3"}:
        raise HTTPException(status_code=400, detail="输出格式仅支持 WAV 或 MP3。")
    try:
        pitch_selection = parse_pitch_selection(pitches)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    destination_dir = workspace_path(output_dir)
    if not destination_dir.exists() or not destination_dir.is_dir():
        raise HTTPException(status_code=400, detail="请选择服务器工作区中已经存在的输出文件夹。")
    if engine == "seedvc" and not (SEEDVC_DIR / "inference.py").is_file():
        raise HTTPException(
            status_code=503,
            detail="Seed-VC 尚未安装。请在服务器执行 bash scripts/install.sh。",
        )

    source_suffix = Path(file.filename or "").suffix.lower()
    is_video_upload = source_suffix in VIDEO_EXTENSIONS
    if source_suffix not in ALLOWED_EXTENSIONS and not is_video_upload:
        raise HTTPException(
            status_code=400,
            detail="不支持的媒体格式。请上传常见音频文件或 MP4/MOV/MKV/WEBM 视频。",
        )

    job_id = uuid.uuid4().hex
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    source_path = job_dir / f"source{source_suffix}"
    await save_upload(file, source_path, allow_video=True)

    try:
        if is_video_upload and not has_audio_stream(source_path):
            raise ValueError("这个视频没有可提取的音轨，请换一个包含声音的视频。")
        duration = probe_duration(source_path)
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if duration <= 0 or duration > MAX_AUDIO_MINUTES * 60:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(
            status_code=400,
            detail=f"歌曲时长必须大于 0 且不超过 {MAX_AUDIO_MINUTES} 分钟。",
        )

    artifact_guard = artifact_guard and engine == "rvc" and style.f0_method == "rmvpe"
    display_name = safe_stem(file.filename or "audio")
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "status": "queued",
            "stage": "queued",
            "progress": 0,
            "message": "任务已排队，等待 GPU。",
            "filename": display_name,
            "source_type": "video" if is_video_upload else "audio",
            "output_mode": "vocal_only" if output_vocal_only else "vocal_plus_instrumental",
            "duration_seconds": round(duration, 2),
            "output_format": output_format,
            "voice_style": style.as_dict(),
            "artifact_guard": artifact_guard,
            "pitches": list(pitch_selection),
            "pitch_variants": {
                str(pitch): {"pitch_shift": pitch, "status": "queued"}
                for pitch in pitch_selection
            },
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "logs": [],
        }

    background_tasks.add_task(
        process_job,
        job_id,
        source_path,
        profile_reference(),
        destination_dir,
        engine,
        source_is_vocal,
        output_vocal_only,
        style,
        diffusion_steps,
        output_format,
        display_name,
        artifact_guard,
        pitch_selection,
    )
    return {"ok": True, "job_id": job_id, "status": "queued", "pitches": list(pitch_selection)}


def pitch_label(pitch_shift: int) -> str:
    return f"+{pitch_shift}" if pitch_shift > 0 else str(pitch_shift)


def pitch_selection_text(pitches: tuple[int, ...]) -> str:
    """进度提示用：少量就逐个列，多了只给区间和个数。"""
    if len(pitches) <= 8:
        return "、".join(pitch_label(pitch) for pitch in pitches) + " 半音"
    return (f"{pitch_label(min(pitches))} 至 {pitch_label(max(pitches))} "
            f"共 {len(pitches)} 个半音")


def update_pitch_variant(job_id: str, pitch_shift: int, **changes: Any) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        variants = job.setdefault("pitch_variants", {})
        variant = variants.setdefault(
            str(pitch_shift), {"pitch_shift": pitch_shift, "status": "queued"}
        )
        variant.update(changes)
        finished = sum(
            item.get("status") in {"completed", "failed"}
            for item in variants.values()
        )
        running = [
            pitch_label(int(pitch))
            for pitch, item in variants.items()
            if item.get("status") == "running"
        ]
        total_variants = max(1, len(variants))
        next_progress = min(96, 42 + int(54 * finished / total_variants))
        job["progress"] = max(job.get("progress", 0), next_progress)
        running_text = "、".join(running) if running else "等待下一批"
        worker_limit = job.get("pitch_parallel_limit", MAX_PARALLEL_PITCH_VARIANTS)
        job["message"] = (
            f"音高批量合成：{finished}/{total_variants} 个版本完成；"
            f"当前处理 {running_text} 半音；并发上限 {worker_limit} 路。"
        )
        job["updated_at"] = now_iso()


def process_pitch_variant(
    job_id: str,
    pitch_shift: int,
    job_dir: Path,
    destination_dir: Path,
    engine: str,
    source_vocal_path: Path,
    reference_path: Path,
    instrumental_path: Path | None,
    source_vocal_duration: float,
    source_vocal_levels: dict[str, float],
    instrumental_levels: dict[str, float] | None,
    output_vocal_only: bool,
    style: VoiceStyle,
    diffusion_steps: int,
    output_format: str,
    display_name: str,
    artifact_guard: bool,
    fp16: str,
) -> dict[str, Any]:
    label = pitch_label(pitch_shift)
    variant_dir = job_dir / "pitch-variants" / f"pitch_{label}"
    variant_dir.mkdir(parents=True, exist_ok=True)
    if engine == "rvc":
        converted_vocal = variant_dir / "converted-vocal.wav"
        run_command(
            job_id,
            [
                str(RVC_PYTHON),
                str(ROOT / "scripts" / "infer_mutsumi_rvc.py"),
                "--model", str(RVC_MODEL),
                "--index", str(RVC_INDEX),
                "--input", str(source_vocal_path),
                "--output", str(converted_vocal),
                "--speaker-id", "0",
                "--pitch", str(pitch_shift),
                "--f0-method", style.f0_method,
                "--index-rate", str(style.index_rate),
                "--rms-mix-rate", str(style.rms_mix_rate),
                "--protect", str(style.protect),
                "--artifact-guard" if artifact_guard else "--no-artifact-guard",
            ],
            cwd=RVC_DIR,
        )
        if not converted_vocal.is_file():
            raise RuntimeError(f"RVC 没有生成 {label} 半音版本。")
        converted_vocal_levels = assert_audio_present(
            job_id, f"RVC {label} 半音转换人声", converted_vocal
        )
        add_log(
            job_id,
            "[RVC 配置] Pallas 推理入口；RVC v2 / 40 kHz / "
            f"{style.f0_method} / index={style.index_rate} / "
            f"protect={style.protect} / RMS={style.rms_mix_rate} / pitch={label}。",
        )
    else:
        converted_dir = variant_dir / "converted"
        run_command(
            job_id,
            [
                sys.executable,
                str(SEEDVC_DIR / "inference.py"),
                "--source", str(source_vocal_path),
                "--target", str(reference_path),
                "--output", str(converted_dir),
                "--diffusion-steps", str(diffusion_steps),
                "--length-adjust", "1.0",
                "--inference-cfg-rate", "0.7",
                "--f0-condition", "True",
                "--auto-f0-adjust", "False",
                "--semi-tone-shift", str(pitch_shift),
                "--fp16", fp16,
            ],
            cwd=SEEDVC_DIR,
        )
        converted_candidates = sorted(
            converted_dir.glob("*.wav"), key=lambda path: path.stat().st_mtime
        )
        if not converted_candidates:
            raise RuntimeError(f"Seed-VC 没有生成 {label} 半音版本。")
        converted_vocal = converted_candidates[-1]
        converted_vocal_levels = assert_audio_present(
            job_id, f"Seed-VC {label} 半音转换人声", converted_vocal
        )

    intermediate_paths = {"converted_vocal": str(converted_vocal)}
    if engine == "rvc" and style.needs_postprocess:
        styled_vocal = variant_dir / "styled-vocal.wav"
        run_command(
            job_id,
            [
                str(RVC_PYTHON), str(ROOT / "scripts" / "style_vocal.py"),
                "--input", str(converted_vocal), "--output", str(styled_vocal),
                "--formant-scale", str(style.formant_scale),
                "--brightness-db", str(style.brightness_db),
                "--warmth-db", str(style.warmth_db),
            ],
            cwd=ROOT,
        )
        converted_vocal_levels = assert_audio_present(
            job_id, f"{label} 半音调节后人声", styled_vocal
        )
        intermediate_paths["styled_vocal"] = str(styled_vocal)
        converted_vocal = styled_vocal
        add_log(
            job_id,
            f"[音色调节 {label}] 共振峰 {style.formant_scale:.2f}×；"
            f"亮度 {style.brightness_db:+.1f}dB；低频温暖度 {style.warmth_db:+.1f}dB。",
        )

    converted_duration = probe_duration(converted_vocal)
    duration_tolerance = max(1.5, source_vocal_duration * 0.015)
    if abs(converted_duration - source_vocal_duration) > duration_tolerance:
        raise RuntimeError(
            f"{label} 半音版本时长与原始人声不匹配："
            f"原始 {source_vocal_duration:.2f}s，转换后 {converted_duration:.2f}s。"
        )

    vocal_gain_db = calculate_vocal_gain_db(
        source_vocal_levels,
        converted_vocal_levels,
        instrumental_levels if not output_vocal_only else None,
    )
    instrumental_note = (
        f"伴奏均值 {instrumental_levels['mean_db']:.1f}dB；"
        if instrumental_levels is not None else "纯人声输入；"
    )
    add_log(
        job_id,
        f"[人声混音 {label}] 原始人声均值 {source_vocal_levels['mean_db']:.1f}dB，"
        f"转换人声均值 {converted_vocal_levels['mean_db']:.1f}dB，"
        f"{instrumental_note}自动补偿 {vocal_gain_db:+.1f}dB；"
        "伴奏启用人声侧链闪避。",
    )
    requested_gain_db = source_vocal_levels["mean_db"] - converted_vocal_levels["mean_db"]
    if abs(requested_gain_db) > 6.0:
        add_log(
            job_id,
            f"[电平警告 {label}] 转换后人声与输入人声相差超过 6dB；"
            "仅进行有限电平修正，不会用大幅增益掩盖转换伪影。",
        )
    if output_vocal_only:
        add_log(job_id, f"[输出模式 {label}] 仅输出转换后人声，不混入原伴奏。")
    elif instrumental_path is None:
        add_log(
            job_id,
            f"[输出模式 {label}] 没有可用伴奏轨，因此本次只能输出转换后人声。",
        )
    wav_output = variant_dir / "cover.wav"
    if instrumental_path is not None and not output_vocal_only:
        mix_filter = (
            "[0:a]aformat=sample_rates=44100:channel_layouts=stereo[inst];"
            f"[1:a]aformat=sample_rates=44100:channel_layouts=stereo,"
            f"volume={vocal_gain_db:.1f}dB,"
            f"apad=whole_dur={source_vocal_duration:.3f},"
            f"atrim=duration={source_vocal_duration:.3f},asplit=2[voc_sc][voc];"
            "[inst][voc_sc]sidechaincompress=threshold=0.012:ratio=3:"
            "attack=15:release=250:makeup=1:link=average[ducked];"
            "[ducked][voc]amix=inputs=2:duration=first:dropout_transition=2:"
            "normalize=0,alimiter=limit=0.95,"
            "loudnorm=I=-16:TP=-1.5:LRA=11[out]"
        )
        run_command(
            job_id,
            [
                "ffmpeg", "-y",
                "-i", str(instrumental_path), "-i", str(converted_vocal),
                "-filter_complex", mix_filter, "-map", "[out]",
                "-ar", "44100", "-ac", "2",
                "-t", f"{source_vocal_duration:.3f}",
                "-c:a", "pcm_s24le", str(wav_output),
            ],
        )
    else:
        run_command(
            job_id,
            [
                "ffmpeg", "-y", "-i", str(converted_vocal),
                "-af",
                (
                    f"volume={vocal_gain_db:.1f}dB,"
                    f"apad=whole_dur={source_vocal_duration:.3f},"
                    f"atrim=duration={source_vocal_duration:.3f},"
                    "alimiter=limit=0.95"
                ),
                "-ar", "44100", "-ac", "2",
                "-t", f"{source_vocal_duration:.3f}",
                "-c:a", "pcm_s24le", str(wav_output),
            ],
        )
    assert_audio_present(
        job_id,
        f"{label} 半音纯人声成品"
        if output_vocal_only or instrumental_path is None else f"{label} 半音最终混音",
        wav_output,
    )

    if output_format == "mp3":
        final_output = variant_dir / "cover.mp3"
        run_command(
            job_id,
            [
                "ffmpeg", "-y", "-i", str(wav_output),
                "-codec:a", "libmp3lame", "-b:a", "320k", str(final_output),
            ],
        )
    else:
        final_output = wav_output
    assert_audio_present(job_id, f"{label} 半音最终导出", final_output)

    destination_dir.mkdir(parents=True, exist_ok=True)
    saved_output = destination_dir / (
        f"{display_name}_wakaba-mutsumi_pitch{label}st_{job_id[:8]}.{output_format}"
    )
    shutil.copy2(final_output, saved_output)
    return {
        "pitch_shift": pitch_shift,
        "filename": saved_output.name,
        "output_path": str(saved_output),
        "saved_path": workspace_relative(saved_output),
        "intermediate_paths": intermediate_paths,
    }


def process_job(
    job_id: str,
    source_path: Path,
    reference_path: Path,
    destination_dir: Path,
    engine: str,
    source_is_vocal: bool,
    output_vocal_only: bool,
    style: VoiceStyle,
    diffusion_steps: int,
    output_format: str,
    display_name: str,
    artifact_guard: bool = False,
    pitches: tuple[int, ...] = DEFAULT_PITCHES,
) -> None:
    pitches = tuple(pitches) or DEFAULT_PITCHES
    job_dir = JOBS_DIR / job_id
    artifact_paths: dict[str, str] = {}
    try:
        with GPU_LOCK:
            update_job(
                job_id, status="running", stage="preparing", progress=5,
                message="正在准备音频。",
            )
            if engine == "seedvc" and not reference_path.is_file():
                raise RuntimeError("Seed-VC 角色参考音频不存在，请重新上传角色音色。")
            if engine == "rvc" and not (rvc_model_ready() and rvc_runtime_ready()):
                raise RuntimeError("若叶睦 RVC 模型或运行环境缺失，请重新安装。")

            gpu = get_gpu_info()
            device = "cuda" if gpu.get("cuda_available") else "cpu"
            fp16 = "True" if gpu.get("cuda_available") else "False"
            # Fail early when the selected card cannot safely start a conversion batch.
            get_pitch_worker_limit()
            if source_path.suffix.lower() in VIDEO_EXTENSIONS:
                extracted_audio = job_dir / "extracted-audio.wav"
                update_job(
                    job_id, stage="extracting", progress=12,
                    message="正在从视频中提取音轨（FFmpeg）。",
                )
                run_command(
                    job_id,
                    [
                        "ffmpeg", "-y", "-i", str(source_path),
                        "-map", "0:a:0", "-vn", "-ac", "2", "-ar", "44100",
                        "-c:a", "pcm_s16le", str(extracted_audio),
                    ],
                    stage="extracting",
                )
                if not extracted_audio.is_file() or extracted_audio.stat().st_size <= 44:
                    raise RuntimeError("视频音轨提取失败：没有生成有效的 WAV 音频。")
                extracted_duration = probe_duration(extracted_audio)
                if extracted_duration <= 0 or extracted_duration > MAX_AUDIO_MINUTES * 60:
                    raise RuntimeError(
                        f"视频提取出的音频时长必须大于 0 且不超过 {MAX_AUDIO_MINUTES} 分钟。"
                    )
                add_log(
                    job_id,
                    f"[视频音轨提取] 已提取为 44.1 kHz PCM WAV，时长 {extracted_duration:.2f}s。",
                )
                source_path = extracted_audio

            instrumental_path = None
            instrumental_levels = None
            if source_is_vocal:
                vocal_path = job_dir / "source-vocal.wav"
                run_command(
                    job_id,
                    [
                        "ffmpeg", "-y", "-i", str(source_path), "-vn",
                        "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le",
                        str(vocal_path),
                    ],
                    stage="preparing",
                )
                add_log(
                    job_id,
                    "[输入模式] 用户声明上传内容已经是纯人声；完整歌曲/抖音视频不能勾选此项。",
                )
                source_vocal_levels = assert_audio_present(job_id, "输入纯人声", vocal_path)
            else:
                update_job(
                    job_id, stage="separating", progress=18,
                    message=(
                        f"PyMSS BS-Roformer ({PYMSS_VOCAL_MODEL}) 正在提取人声。"
                        if engine == "rvc" and RVC_SEPARATOR == "pymss"
                        else (
                            f"Demucs {RVC_DEMUCS_MODEL if engine == 'rvc' else DEMUCS_MODEL} "
                            "正在分离人声和伴奏。"
                        )
                    ),
                )
                separation_dir = job_dir / "separated"
                if engine == "rvc" and RVC_SEPARATOR == "pymss":
                    run_command(
                        job_id,
                        [
                            str(RVC_PYTHON), "-m", "tools.pymss.cli", "infer",
                            PYMSS_VOCAL_MODEL, "--input", str(source_path),
                            "--output", str(separation_dir), "--model-dir", str(PYMSS_MODEL_DIR),
                            "--device", device, "--format", "wav", "--save-as-folder",
                            "--source", "hf-mirror",
                        ],
                        cwd=RVC_DIR,
                        stage="separating",
                    )
                    separated_files = list(separation_dir.rglob("*.wav"))
                    vocal_candidates = [
                        path for path in separated_files
                        if path.stem.lower() == "vocals"
                        or path.stem.lower().endswith("_vocals")
                    ]
                    instrumental_candidates = [
                        path for path in separated_files
                        if path.stem.lower() == "instrumental"
                        or path.stem.lower().endswith("_instrumental")
                        or path.stem.lower().endswith("_no_vocals")
                    ]
                    if not vocal_candidates:
                        produced = ", ".join(path.name for path in separated_files[:12]) or "没有 WAV 输出"
                        raise RuntimeError(
                            "PyMSS BS-Roformer 没有生成可识别的人声文件。输出：" + produced
                        )
                    vocal_path = max(vocal_candidates, key=lambda path: path.stat().st_size)
                    if instrumental_candidates:
                        instrumental_path = max(
                            instrumental_candidates, key=lambda path: path.stat().st_size
                        )
                    add_log(
                        job_id,
                        f"[人声分离] 使用 PyMSS BS-Roformer：{PYMSS_VOCAL_MODEL}；"
                        f"人声文件={vocal_path.name}；"
                        f"伴奏文件={instrumental_path.name if instrumental_path else '未生成'}。",
                    )
                else:
                    demucs_model = RVC_DEMUCS_MODEL if engine == "rvc" else DEMUCS_MODEL
                    run_command(
                        job_id,
                        [
                            sys.executable, "-m", "demucs", "--two-stems=vocals",
                            "-n", demucs_model, "--device", device, "--shifts", "1",
                            "-o", str(separation_dir), str(source_path),
                        ],
                        stage="separating",
                    )
                    vocal_path, instrumental_path = find_demucs_stems(separation_dir)
                    add_log(
                        job_id,
                        f"[人声分离] 使用 Demucs {demucs_model}；"
                        f"人声文件={vocal_path.name}；"
                        f"伴奏文件={instrumental_path.name if instrumental_path else '未生成'}。",
                    )
                source_vocal_levels = assert_audio_present(job_id, "分离后人声", vocal_path)

            if instrumental_path is not None:
                instrumental_levels = log_audio_diagnostics(
                    job_id, "分离后伴奏", instrumental_path
                )
                artifact_paths["instrumental"] = str(instrumental_path)
            artifact_paths["source_vocal"] = str(vocal_path)
            update_job(job_id, artifact_paths=dict(artifact_paths))
            source_vocal_duration = probe_duration(vocal_path)

            initial_limit, free_vram_mb = wait_pitch_worker_limit(job_id)
            worker_message = (
                f"可用显存 {free_vram_mb / 1024:.1f} GB，启用 {initial_limit} 路并发"
                f"（上限 {MAX_PARALLEL_PITCH_VARIANTS} 路，每路预留 12 GiB，额外保留 6 GiB）"
            )
            update_job(job_id, pitch_parallel_limit=initial_limit)
            add_log(job_id, f"[批量音高] {worker_message}。")

            update_job(
                job_id, stage="converting", progress=42,
                message=(
                    f"正在生成 {len(pitches)} 个音高版本（{pitch_selection_text(pitches)}）；"
                    f"{worker_message}。"
                ),
            )
            def run_variant(pitch_shift: int) -> dict[str, Any]:
                update_pitch_variant(job_id, pitch_shift, status="running", error=None)
                return process_pitch_variant(
                    job_id, pitch_shift, job_dir, destination_dir, engine,
                    vocal_path, reference_path, instrumental_path,
                    source_vocal_duration, source_vocal_levels, instrumental_levels,
                    output_vocal_only, style, diffusion_steps, output_format,
                    display_name, artifact_guard, fp16,
                )

            completed_variants: dict[int, dict[str, Any]] = {}
            pending = sorted(pitches, key=lambda pitch: (abs(pitch), pitch))
            retried: set[int] = set()
            serial_only = False
            # Do not enqueue all 25 into an executor: recheck VRAM before each
            # wave, and drain running processes before admitting OOM retries.
            while pending:
                try:
                    limit, available_mb = wait_pitch_worker_limit(job_id)
                except RuntimeError as exc:
                    for pitch_shift in pending:
                        update_pitch_variant(job_id, pitch_shift, status="failed", error=str(exc))
                    add_log(job_id, f"[显存] 剩余版本未启动：{exc}")
                    break
                limit = min(limit, 1 if serial_only else MAX_PARALLEL_PITCH_VARIANTS, len(pending))
                update_job(job_id, pitch_parallel_limit=limit)
                wave, pending = pending[:limit], pending[limit:]
                retry_wave = []
                add_log(job_id, f"[显存] {available_mb / 1024:.1f} GiB 可用，本轮 {limit} 路：{wave}")
                with ThreadPoolExecutor(max_workers=limit) as executor:
                    futures = {executor.submit(run_variant, pitch): pitch for pitch in wave}
                    for future in as_completed(futures):
                        pitch_shift = futures[future]
                        try:
                            result = future.result()
                        except Exception as exc:
                            error = str(exc)
                            if is_cuda_oom(error):
                                serial_only = True
                                if pitch_shift not in retried:
                                    retried.add(pitch_shift)
                                    retry_wave.append(pitch_shift)
                                    update_pitch_variant(job_id, pitch_shift, status="queued", error=None)
                                    add_log(job_id, f"[音高 {pitch_label(pitch_shift)}] CUDA OOM；等待本轮结束，降为单路后重试一次。")
                                    continue
                            add_log(job_id, f"[音高 {pitch_label(pitch_shift)}] 生成失败：{error}")
                            update_pitch_variant(job_id, pitch_shift, status="failed", error=error)
                            continue
                        completed_variants[pitch_shift] = result
                        if pitch_shift == 0:
                            artifact_paths.update(result["intermediate_paths"])
                            update_job(job_id, artifact_paths=dict(artifact_paths))
                        update_pitch_variant(
                            job_id, pitch_shift, status="completed",
                            filename=result["filename"], output_path=result["output_path"],
                            saved_path=result["saved_path"], error=None,
                        )
                pending = sorted(retry_wave, key=lambda pitch: (abs(pitch), pitch)) + pending

            if not completed_variants:
                raise RuntimeError(f"全部 {len(pitches)} 个音高版本均生成失败，请检查任务日志。")
            primary_pitch = 0 if 0 in completed_variants else min(
                completed_variants, key=lambda pitch: (abs(pitch), pitch)
            )
            primary = completed_variants[primary_pitch]
            failed_count = len(pitches) - len(completed_variants)
            message = (
                f"已生成 {len(completed_variants)}/{len(pitches)} 个音高版本，"
                f"文件保存在服务器工作区/{workspace_relative(destination_dir)}。"
            )
            if failed_count:
                message += f"另有 {failed_count} 个版本失败，可查看日志。"
            archive_path = job_dir / "pitch-versions.zip"
            archive_url = None
            # 只选了一个半音时没必要打 ZIP，直接给单曲下载。
            if len(completed_variants) > 1:
                try:
                    build_pitch_archive(archive_path, [
                        Path(completed_variants[pitch]["output_path"])
                        for pitch in sorted(completed_variants)
                    ])
                    archive_url = f"/api/jobs/{job_id}/pitches/download-all"
                except (OSError, RuntimeError, ValueError) as exc:
                    add_log(job_id, f"[ZIP] 打包失败，仍可单独下载已完成的版本：{exc}")
            update_job(
                job_id,
                status="completed",
                stage="completed",
                progress=100,
                message=message,
                output_path=primary["output_path"],
                output_format=output_format,
                output_mode="vocal_only" if output_vocal_only or instrumental_path is None else "vocal_plus_instrumental",
                artifact_paths=dict(artifact_paths),
                download_url=f"/api/jobs/{job_id}/download",
                saved_path=primary["saved_path"],
                primary_pitch=primary_pitch,
                pitch_archive_url=archive_url,
                completed_pitch_count=len(completed_variants),
                failed_pitch_count=failed_count,
            )
    except Exception as exc:
        add_log(job_id, f"ERROR: {exc}")
        with JOBS_LOCK:
            for variant in JOBS.get(job_id, {}).get("pitch_variants", {}).values():
                if variant.get("status") in {"queued", "running"}:
                    variant.update(status="failed", error=str(exc))
        update_job(
            job_id,
            status="failed",
            stage="failed",
            progress=0,
            message="生成失败，请检查任务日志。",
            error=str(exc),
            artifact_paths=artifact_paths,
        )


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(status_code=404, detail="任务不存在。")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在或服务重启后任务记录已清空。")
        payload = {
            key: value
            for key, value in job.items()
            if key not in {"output_path", "artifact_paths", "pitch_variants"}
        }
        artifact_paths = dict(job.get("artifact_paths") or {})
        pitch_variants = {
            str(pitch): dict(variant)
            for pitch, variant in (job.get("pitch_variants") or {}).items()
        }
        # 只回本次勾选过的半音；老任务没有 pitches 字段时才回退到全部 25 个。
        pitch_order = tuple(job.get("pitches") or sorted(
            (int(pitch) for pitch in pitch_variants), key=lambda p: (abs(p), p)
        ) or PITCH_SHIFTS)
    payload["pitch_variants"] = []
    for pitch_shift in pitch_order:
        variant = pitch_variants.get(str(pitch_shift), {})
        output_path = Path(variant["output_path"]) if variant.get("output_path") else None
        item = {
            "pitch_shift": pitch_shift,
            "status": variant.get("status", "queued"),
            "filename": variant.get("filename"),
            "saved_path": variant.get("saved_path"),
            "error": variant.get("error"),
        }
        if output_path is not None and output_path.is_file():
            item["download_url"] = f"/api/jobs/{job_id}/pitches/{pitch_shift}/download"
        payload["pitch_variants"].append(item)
    payload["artifacts"] = {
        name: f"/api/jobs/{job_id}/artifacts/{name}"
        for name, path in artifact_paths.items()
        if name in {"source_vocal", "converted_vocal", "styled_vocal", "instrumental"}
        and Path(path).is_file()
    }
    return payload


@app.get("/api/jobs/{job_id}/artifacts/{artifact_name}")
def download_job_artifact(job_id: str, artifact_name: str) -> FileResponse:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(status_code=404, detail="任务不存在。")
    allowed = {
        "source_vocal": "分离后原始人声.wav",
        "converted_vocal": "RVC转换后人声.wav",
        "styled_vocal": "音色调节后人声.wav",
        "instrumental": "分离后伴奏.wav",
    }
    if artifact_name not in allowed:
        raise HTTPException(status_code=404, detail="诊断音频不存在。")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        raw_path = (job or {}).get("artifact_paths", {}).get(artifact_name)
    path = Path(raw_path) if raw_path else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="该诊断音频尚未生成。")
    return FileResponse(
        path,
        media_type="audio/wav",
        filename=allowed[artifact_name],
    )


@app.get("/api/jobs/{job_id}/pitches/download-all")
def download_pitch_archive(job_id: str) -> FileResponse:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(status_code=404, detail="任务不存在。")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        archive_ready = bool(job and job.get("pitch_archive_url"))
        count = (job or {}).get("completed_pitch_count", 0)
    path = JOBS_DIR / job_id / "pitch-versions.zip"
    if not archive_ready or not path.is_file():
        raise HTTPException(status_code=404, detail="音高合集尚未打包完成。")
    return FileResponse(path, media_type="application/zip",
                        filename=f"cover_{job_id[:8]}_{count}_pitches.zip")


@app.get("/api/jobs/{job_id}/pitches/{pitch_shift}/download")
def download_pitch_variant(job_id: str, pitch_shift: int) -> FileResponse:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id) or pitch_shift not in PITCH_SHIFTS:
        raise HTTPException(status_code=404, detail="音高版本不存在。")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        variant = dict((job or {}).get("pitch_variants", {}).get(str(pitch_shift), {}))
        output_format = (job or {}).get("output_format", "mp3")
    path = Path(variant["output_path"]) if variant.get("output_path") else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="该音高版本尚未生成。")
    media_type = "audio/mpeg" if output_format == "mp3" else "audio/wav"
    filename = variant.get("filename") or f"{PROFILE_NAME}_pitch{pitch_label(pitch_shift)}st.{output_format}"
    return FileResponse(path, media_type=media_type, filename=filename)


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: str) -> FileResponse:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(status_code=404, detail="任务不存在。")
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        output_path = Path(job["output_path"]) if job and job.get("output_path") else None
        output_format = job.get("output_format", "mp3") if job else "mp3"
        display_name = job.get("filename", "cover") if job else "cover"
    if not job or job.get("status") != "completed" or output_path is None or not output_path.is_file():
        raise HTTPException(status_code=404, detail="成品尚未生成。")
    media_type = "audio/mpeg" if output_format == "mp3" else "audio/wav"
    return FileResponse(
        output_path,
        media_type=media_type,
        filename=output_path.name,
    )
