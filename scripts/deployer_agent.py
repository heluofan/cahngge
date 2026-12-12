#!/usr/bin/env python3
"""Small authenticated deployment agent for the cahngge GPU voice-cover app.

This process is intentionally separate from the application API: it can deploy
or update the app before the app itself is running. It exposes only a fixed
GitHub repository and a fixed deployment root; it does not provide a shell.
"""
from __future__ import annotations

import csv
import hmac
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

AGENT_VERSION = "1.1.0"
REPOSITORY = "https://github.com/heluofan/cahngge.git"
BRANCH = "main"
DEPLOY_ROOT = Path(os.getenv("DEPLOY_AGENT_ROOT", "/data/heluofan")).expanduser().resolve()
TOKEN_FILE = Path(
    os.getenv(
        "DEPLOY_AGENT_TOKEN_FILE",
        str(Path.home() / ".config" / "cahngge-deployer" / "token"),
    )
).expanduser()
STATE_FILE = Path.home() / ".config" / "cahngge-deployer" / "last_deployment.json"
BIND_HOST = os.getenv("DEPLOY_AGENT_BIND", "127.0.0.1")
PORT = int(os.getenv("DEPLOY_AGENT_PORT", "8099"))
APP_PORT = int(os.getenv("CAHNGGE_APP_PORT", "8088"))
ALLOWED_ORIGINS = {
    item.strip()
    for item in os.getenv("DEPLOY_AGENT_CORS_ORIGINS", "https://heluofan.github.io").split(",")
    if item.strip()
}
MAX_BODY_BYTES = 64 * 1024

JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
DEPLOY_LOCK = threading.Lock()
ACTIVE_JOB: str | None = None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_token() -> str:
    value = os.getenv("DEPLOY_AGENT_TOKEN", "").strip()
    if value:
        return value
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def get_gpu_devices() -> list[dict[str, Any]]:
    if not shutil.which("nvidia-smi"):
        return []
    result = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=index,name,memory.used,memory.total,utilization.gpu",
            "--format=csv,noheader,nounits",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode != 0:
        return []
    devices: list[dict[str, Any]] = []
    for row in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
        if len(row) < 5:
            continue
        try:
            devices.append(
                {
                    "id": int(row[0]),
                    "name": row[1].strip(),
                    "memory_used_mb": int(row[2]),
                    "memory_total_mb": int(row[3]),
                    "utilization_pct": int(row[4]),
                }
            )
        except (ValueError, IndexError):
            continue
    return devices


def safe_deploy_path(raw_path: str) -> Path:
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = DEPLOY_ROOT / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(DEPLOY_ROOT)
    except ValueError as exc:
        raise ValueError("部署目录必须位于 " + str(DEPLOY_ROOT) + " 之内。") from exc
    if resolved == DEPLOY_ROOT:
        raise ValueError("不能把整个部署根目录作为项目目录。")
    if not resolved.name or resolved == Path("/"):
        raise ValueError("部署目录无效。")
    return resolved


def list_directories(raw_path: str) -> dict[str, Any]:
    current = Path(raw_path).expanduser().resolve()
    try:
        current.relative_to(DEPLOY_ROOT)
    except ValueError as exc:
        raise ValueError("只能浏览部署根目录以内的文件夹。") from exc
    if not current.exists() or not current.is_dir():
        raise ValueError("目录不存在或不是文件夹：" + str(current))
    directories = []
    for child in sorted(current.iterdir(), key=lambda p: p.name.lower()):
        try:
            resolved = child.resolve()
            resolved.relative_to(DEPLOY_ROOT)
        except (OSError, ValueError):
            continue
        if child.is_dir():
            directories.append({"name": child.name, "path": str(resolved)})
    parent = str(current.parent) if current != DEPLOY_ROOT else None
    return {
        "root": str(DEPLOY_ROOT),
        "current": str(current),
        "parent": parent,
        "directories": directories,
    }


def update_job(job_id: str, **changes: Any) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(changes)
            JOBS[job_id]["updated_at"] = now_iso()


def add_log(job_id: str, line: str) -> None:
    line = line.rstrip()
    if not line:
        return
    with JOBS_LOCK:
        if job_id in JOBS:
            logs = JOBS[job_id].setdefault("logs", [])
            logs.append(line[-1000:])
            JOBS[job_id]["logs"] = logs[-100:]


def run_step(
    job_id: str,
    title: str,
    command: list[str],
    cwd: Path | None = None,
    extra_env: dict[str, str] | None = None,
    timeout_seconds: int = 3 * 60 * 60,
) -> None:
    add_log(job_id, "=== " + title + " ===")
    add_log(job_id, "$ " + shlex.join(command))
    env = os.environ.copy()
    env.update(
        {
            "PYTHONUNBUFFERED": "1",
            "DEBIAN_FRONTEND": "noninteractive",
            "PIP_INDEX_URL": env.get("PIP_INDEX_URL", "https://mirrors.aliyun.com/pypi/simple"),
            "PIP_EXTRA_INDEX_URL": env.get("PIP_EXTRA_INDEX_URL", "https://pypi.org/simple"),
        }
    )
    if extra_env:
        env.update(extra_env)
    process = subprocess.Popen(
        command,
        cwd=str(cwd or DEPLOY_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        start_new_session=True,
    )
    assert process.stdout is not None
    started = time.monotonic()
    for line in process.stdout:
        add_log(job_id, line)
        if time.monotonic() - started > timeout_seconds:
            process.kill()
            raise TimeoutError(title + " 超时，已终止当前安装步骤。")
    return_code = process.wait()
    if return_code != 0:
        raise RuntimeError(title + "失败，退出码 " + str(return_code) + "。请查看部署日志。")


def normalize_remote(value: str) -> str:
    return value.strip().removesuffix(".git").rstrip("/").lower()


def prepare_repository(job_id: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.is_symlink():
        raise ValueError("部署目录不能是符号链接。")
    if target.exists() and (target / ".git").is_dir():
        remote = subprocess.run(
            ["git", "-C", str(target), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
        )
        if remote.returncode != 0 or normalize_remote(remote.stdout) != normalize_remote(REPOSITORY):
            raise ValueError("目标目录已有 Git 仓库，但不是 cahngge 项目；为避免覆盖，已停止。")
        status = subprocess.run(
            ["git", "-C", str(target), "status", "--porcelain"],
            capture_output=True,
            text=True,
        )
        if status.returncode != 0:
            raise RuntimeError("无法检查目标仓库状态。")
        if status.stdout.strip():
            raise ValueError("目标仓库存在未提交修改；为避免覆盖你的代码，已停止更新。")
        run_step(job_id, "更新 GitHub 项目", ["git", "fetch", "--depth", "1", "origin", BRANCH], target)
        run_step(job_id, "快进更新项目", ["git", "merge", "--ff-only", "FETCH_HEAD"], target)
        return
    if target.exists() and any(target.iterdir()):
        raise ValueError("目标文件夹不是空文件夹，也不是 cahngge Git 仓库；为避免覆盖已有文件，已停止。")
    run_step(
        job_id,
        "从 GitHub 克隆项目",
        ["git", "clone", "--depth", "1", "--branch", BRANCH, REPOSITORY, str(target)],
        DEPLOY_ROOT,
    )


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def write_app_environment(target: Path, gpu_id: int) -> str:
    env_path = target / ".env"
    values = read_env_file(env_path)
    api_token = values.get("API_TOKEN") or secrets.token_urlsafe(48)
    values.update(
        {
            "API_TOKEN": api_token,
            "WORKSPACE_ROOT": str(target / "data" / "workspace"),
            "CORS_ORIGINS": "https://heluofan.github.io,http://localhost:8080,http://127.0.0.1:8080",
            "BIND_HOST": "127.0.0.1",
            "PORT": str(APP_PORT),
            "GPU_ID": str(gpu_id),
        }
    )
    ordered = [
        "# Generated by cahngge deployment agent. Keep this file private.",
        "API_TOKEN=" + shlex.quote(values["API_TOKEN"]),
        "WORKSPACE_ROOT=" + shlex.quote(values["WORKSPACE_ROOT"]),
        "CORS_ORIGINS=" + shlex.quote(values["CORS_ORIGINS"]),
        "BIND_HOST=" + shlex.quote(values["BIND_HOST"]),
        "PORT=" + shlex.quote(values["PORT"]),
        "GPU_ID=" + shlex.quote(values["GPU_ID"]),
    ]
    env_path.write_text("\n".join(ordered) + "\n", encoding="utf-8")
    os.chmod(env_path, 0o600)
    return api_token


def write_user_service(target: Path) -> Path:
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit_path = unit_dir / "cahngge-voice-cover.service"
    content = "\n".join(
        [
            "[Unit]",
            "Description=Cahngge Wakaba Mutsumi Voice Cover API",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=simple",
            "WorkingDirectory=" + str(target),
            "ExecStart=/bin/bash " + str(target / "scripts" / "start_server.sh"),
            "Restart=on-failure",
            "RestartSec=5",
            "Environment=PYTHONUNBUFFERED=1",
            "UMask=0077",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )
    unit_path.write_text(content, encoding="utf-8")
    return unit_path


def port_is_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def app_health(api_token: str) -> dict[str, Any] | None:
    request = urllib.request.Request(
        "http://127.0.0.1:" + str(APP_PORT) + "/api/health",
        headers={"Authorization": "Bearer " + api_token},
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        return None


def process_belongs_to_target(pid: int, target: Path) -> bool:
    proc_dir = Path("/proc") / str(pid)
    try:
        cwd = Path(os.readlink(proc_dir / "cwd")).resolve()
        cmdline = (proc_dir / "cmdline").read_bytes().replace(b"\\0", b" ").decode("utf-8", "replace")
        return cwd == target.resolve() and (
            "start_server.sh" in cmdline or "uvicorn backend.app:app" in cmdline
        )
    except OSError:
        return False


def start_application(job_id: str, target: Path, api_token: str) -> None:
    systemctl = shutil.which("systemctl")
    unit_path = write_user_service(target)

    if systemctl:
        subprocess.run(
            [systemctl, "--user", "daemon-reload"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        active = subprocess.run(
            [systemctl, "--user", "is-active", "--quiet", "cahngge-voice-cover.service"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if active.returncode == 0:
            restart = subprocess.run(
                [systemctl, "--user", "restart", "cahngge-voice-cover.service"],
                capture_output=True,
                text=True,
                timeout=45,
            )
            if restart.returncode == 0:
                add_log(job_id, "已重启 systemd 管理的翻唱 API，以应用最新代码和 GPU 配置。")
                return
            add_log(job_id, "systemd restart 失败：" + (restart.stderr or "")[-500:])

    pid_path = target / "data" / "api.pid"
    if port_is_open(APP_PORT):
        health = app_health(api_token)
        if health and health.get("ok"):
            old_pid = None
            try:
                old_pid = int(pid_path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                pass
            if old_pid is not None and process_belongs_to_target(old_pid, target):
                try:
                    os.kill(old_pid, 15)
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline and port_is_open(APP_PORT):
                        time.sleep(0.5)
                except ProcessLookupError:
                    pass
            else:
                raise RuntimeError(
                    "翻唱 API 已在端口 "
                    + str(APP_PORT)
                    + " 运行，但不是部署代理管理的进程。为避免影响其他服务，没有停止它。"
                )
        else:
            raise RuntimeError(
                "本机端口 " + str(APP_PORT) + " 已被其他服务占用。为避免影响其他服务，没有停止或覆盖它。"
            )

    if systemctl:
        reload_result = subprocess.run(
            [systemctl, "--user", "daemon-reload"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        start_result = None
        if reload_result.returncode == 0:
            start_result = subprocess.run(
                [systemctl, "--user", "enable", "--now", "cahngge-voice-cover.service"],
                capture_output=True,
                text=True,
                timeout=45,
            )
        if start_result and start_result.returncode == 0:
            add_log(job_id, "已通过 systemd --user 启动并设置开机自启。")
            return
        detail = (reload_result.stderr or "") + (start_result.stderr if start_result else "")
        add_log(job_id, "systemd --user 不可用，尝试以后台进程启动：" + detail[-500:])

    log_path = target / "data" / "logs" / "api.log"
    pid_path = target / "data" / "api.pid"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as output:
        process = subprocess.Popen(
            ["/bin/bash", str(target / "scripts" / "start_server.sh")],
            cwd=str(target),
            stdout=output,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    pid_path.write_text(str(process.pid), encoding="utf-8")
    os.chmod(pid_path, 0o600)
    add_log(job_id, "API 已作为后台进程启动；当前环境不支持 systemd --user。")

def wait_for_app(job_id: str, api_token: str, timeout_seconds: int = 120) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last_health = None
    while time.monotonic() < deadline:
        last_health = app_health(api_token)
        if last_health and last_health.get("ok"):
            return last_health
        time.sleep(2)
    raise RuntimeError(
        "翻唱 API 在 " + str(timeout_seconds) + " 秒内没有通过健康检查。"
        + (" 最近日志：" + json.dumps(last_health, ensure_ascii=False) if last_health else "")
    )


def persist_deployment_state(target: Path, gpu_id: int) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(
            {"target_dir": str(target), "gpu_id": gpu_id, "updated_at": now_iso()},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    os.chmod(STATE_FILE, 0o600)


def restore_last_deployment() -> None:
    if not STATE_FILE.is_file():
        return
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        target = safe_deploy_path(str(state["target_dir"]))
        gpu_id = int(state.get("gpu_id", 2))
        if not (target / "scripts" / "start_server.sh").is_file():
            return
        api_token = read_env_file(target / ".env").get("API_TOKEN", "")
        if not api_token:
            return
        if port_is_open(APP_PORT):
            if app_health(api_token):
                print("Existing cahngge API is already healthy.", flush=True)
            else:
                print("App port is occupied; startup restore will not touch the existing process.", flush=True)
            return
        write_user_service(target)
        systemctl = shutil.which("systemctl")
        if systemctl:
            subprocess.run(
                [systemctl, "--user", "daemon-reload"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            started = subprocess.run(
                [systemctl, "--user", "enable", "--now", "cahngge-voice-cover.service"],
                capture_output=True,
                text=True,
                timeout=45,
            )
            if started.returncode == 0:
                print("Restored cahngge app using systemd --user.", flush=True)
                return
        log_path = target / "data" / "logs" / "api.log"
        pid_path = target / "data" / "api.pid"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as output:
            process = subprocess.Popen(
                ["/bin/bash", str(target / "scripts" / "start_server.sh")],
                cwd=str(target),
                stdout=output,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        pid_path.write_text(str(process.pid), encoding="utf-8")
        os.chmod(pid_path, 0o600)
        print("Restored cahngge app as a background process.", flush=True)
    except Exception as exc:
        print("Could not restore previous deployment: " + str(exc), flush=True)


def run_deployment(job_id: str, target: Path, gpu_id: int, accept_model_terms: bool) -> None:
    global ACTIVE_JOB
    try:
        update_job(job_id, status="running", stage="validating", progress=3, message="正在检查服务器和 GPU。")
        available = {item["id"] for item in get_gpu_devices()}
        if gpu_id not in available:
            raise ValueError("所选 GPU " + str(gpu_id) + " 当前未被 nvidia-smi 检测到。")
        if not shutil.which("git"):
            raise RuntimeError("服务器没有安装 Git。")
        if not shutil.which("bash"):
            raise RuntimeError("服务器没有安装 bash。")
        update_job(job_id, stage="repository", progress=10, message="正在准备项目目录。")
        prepare_repository(job_id, target)

        update_job(job_id, stage="dependencies", progress=22, message="正在安装主环境、PyTorch 和 Seed-VC。")
        run_step(job_id, "安装主环境和 Seed-VC", ["bash", "scripts/install.sh"], target)

        update_job(job_id, stage="rvc_runtime", progress=57, message="正在安装 RVC CUDA 12.8 独立环境。")
        run_step(job_id, "安装 RVC 运行环境", ["bash", "scripts/install_rvc.sh"], target)

        if not accept_model_terms:
            raise ValueError("尚未确认非官方若叶睦社区模型使用条件，已停止模型下载。")
        update_job(job_id, stage="voice_model", progress=78, message="正在下载并校验若叶睦 RVC 模型。")
        run_step(
            job_id,
            "下载并校验若叶睦 RVC 模型",
            [
                str(target / ".venv" / "bin" / "python"),
                "scripts/download_mutsumi_rvc.py",
                "--accept-unofficial-model-terms",
            ],
            target,
            extra_env={"HF_ENDPOINT": os.getenv("HF_ENDPOINT", "https://hf-mirror.com")},
        )

        update_job(job_id, stage="configure", progress=90, message="正在写入 GPU 和服务配置。")
        api_token = write_app_environment(target, gpu_id)
        run_step(
            job_id,
            "检查应用 Python 语法",
            [str(target / ".venv" / "bin" / "python"), "-m", "py_compile", "backend/app.py"],
            target,
        )
        update_job(job_id, stage="starting", progress=95, message="正在启动翻唱 API。")
        start_application(job_id, target, api_token)
        health = wait_for_app(job_id, api_token)
        persist_deployment_state(target, gpu_id)
        update_job(
            job_id,
            status="completed",
            stage="completed",
            progress=100,
            message="部署完成，翻唱 API 健康检查通过。",
            target_dir=str(target),
            gpu_id=gpu_id,
            gpu_name=(health.get("gpu_names") or ["NVIDIA GPU"])[0],
            api_url="/",
            api_token=api_token,
            health=health,
        )
        add_log(job_id, "部署成功：GPU " + str(gpu_id) + "；项目目录 " + str(target))
    except Exception as exc:
        add_log(job_id, "ERROR: " + str(exc))
        update_job(
            job_id,
            status="failed",
            stage="failed",
            progress=0,
            message="部署失败，请检查日志。",
            error=str(exc),
        )
    finally:
        with DEPLOY_LOCK:
            if ACTIVE_JOB == job_id:
                ACTIVE_JOB = None


class Handler(BaseHTTPRequestHandler):
    server_version = "CahnggeDeployer/" + AGENT_VERSION

    def log_message(self, format_string: str, *args: Any) -> None:
        return

    def send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        origin = self.headers.get("Origin", "")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        origin = self.headers.get("Origin", "")
        self.send_response(204)
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def authorized(self) -> bool:
        expected = load_token()
        authorization = self.headers.get("Authorization", "")
        scheme, _, supplied = authorization.partition(" ")
        return bool(expected) and scheme.lower() == "bearer" and hmac.compare_digest(supplied, expected)

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("请求内容过大。")
        raw = self.rfile.read(length)
        value = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(value, dict):
            raise ValueError("请求必须是 JSON 对象。")
        return value

    def do_GET(self) -> None:
        if not self.authorized():
            self.send_json(401, {"detail": "部署代理密钥错误。"})
            return
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            last_target_dir = ""
            last_gpu_id = 2
            api_token = ""
            try:
                if STATE_FILE.is_file():
                    last_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                    last_target = safe_deploy_path(str(last_state.get("target_dir", "")))
                    last_target_dir = str(last_target)
                    last_gpu_id = int(last_state.get("gpu_id", 2))
                    api_token = read_env_file(last_target / ".env").get("API_TOKEN", "")
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
            self.send_json(
                200,
                {
                    "ok": True,
                    "agent_version": AGENT_VERSION,
                    "deploy_root": str(DEPLOY_ROOT),
                    "default_gpu_id": 2,
                    "gpu_devices": get_gpu_devices(),
                    "app_port": APP_PORT,
                    "api_token": api_token,
                    "last_target_dir": last_target_dir,
                    "last_gpu_id": last_gpu_id,
                },
            )
            return
        if parsed.path == "/browse":
            params = parse_qs(parsed.query)
            raw_path = params.get("path", [str(DEPLOY_ROOT)])[0]
            try:
                self.send_json(200, list_directories(raw_path))
            except ValueError as exc:
                self.send_json(400, {"detail": str(exc)})
            return
        if parsed.path.startswith("/jobs/"):
            job_id = parsed.path.split("/", 2)[2]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                payload = dict(job) if job else None
            if payload is None:
                self.send_json(404, {"detail": "部署任务不存在或部署代理已重启。"})
            else:
                self.send_json(200, payload)
            return
        self.send_json(404, {"detail": "接口不存在。"})

    def do_POST(self) -> None:
        if not self.authorized():
            self.send_json(401, {"detail": "部署代理密钥错误。"})
            return
        parsed = urlparse(self.path)
        if parsed.path == "/mkdir":
            try:
                payload = self.read_json()
                parent = Path(str(payload.get("parent", DEPLOY_ROOT))).expanduser().resolve()
                parent.relative_to(DEPLOY_ROOT)
                name = str(payload.get("name", "")).strip()
                if (
                    not name
                    or name in {".", ".."}
                    or len(name) > 64
                    or any(char in name for char in ("/", "\\", "\\0"))
                ):
                    raise ValueError("文件夹名称不合法。")
                destination = (parent / name).resolve()
                destination.relative_to(DEPLOY_ROOT)
                destination.mkdir(parents=False, exist_ok=False)
                self.send_json(201, list_directories(str(parent)))
            except FileExistsError:
                self.send_json(409, {"detail": "同名文件夹已经存在。"})
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                self.send_json(400, {"detail": str(exc)})
            return
        if parsed.path != "/deploy":
            self.send_json(404, {"detail": "接口不存在。"})
            return
        try:
            payload = self.read_json()
            target = safe_deploy_path(str(payload.get("target_dir", "")))
            gpu_id = int(payload.get("gpu_id", 2))
            accept_model_terms = payload.get("accept_model_terms") is True
            if not accept_model_terms:
                raise ValueError("请先确认已阅读若叶睦非官方社区模型的使用条件。")
            if gpu_id < 0:
                raise ValueError("GPU 编号无效。")
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.send_json(400, {"detail": str(exc)})
            return

        global ACTIVE_JOB
        with DEPLOY_LOCK:
            if ACTIVE_JOB is not None:
                self.send_json(409, {"detail": "已有部署任务正在执行，请等待完成。"})
                return
            job_id = secrets.token_hex(16)
            ACTIVE_JOB = job_id
            with JOBS_LOCK:
                JOBS[job_id] = {
                    "id": job_id,
                    "status": "queued",
                    "stage": "queued",
                    "progress": 0,
                    "message": "部署任务已创建。",
                    "target_dir": str(target),
                    "gpu_id": gpu_id,
                    "created_at": now_iso(),
                    "updated_at": now_iso(),
                    "logs": [],
                }
        thread = threading.Thread(
            target=run_deployment,
            args=(job_id, target, gpu_id, accept_model_terms),
            daemon=True,
        )
        thread.start()
        self.send_json(202, {"ok": True, "job_id": job_id, "status": "queued"})


def main() -> None:
    DEPLOY_ROOT.mkdir(parents=True, exist_ok=True)
    if not load_token():
        raise SystemExit(
            "Missing deploy token. Run scripts/bootstrap_deployer.sh or configure DEPLOY_AGENT_TOKEN."
        )
    restore_last_deployment()
    server = ThreadingHTTPServer((BIND_HOST, PORT), Handler)
    server.daemon_threads = True
    print(
        "Cahngge deployer listening on "
        + BIND_HOST
        + ":"
        + str(PORT)
        + " | deploy root: "
        + str(DEPLOY_ROOT),
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
