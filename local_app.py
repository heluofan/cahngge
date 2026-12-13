from __future__ import annotations

import asyncio
import os
import posixpath
import re
import shlex
import socket
import socketserver
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import paramiko
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

ROOT = Path(__file__).resolve().parent
FRONTEND_DIR = ROOT / "frontend"
LOCAL_HOST = "127.0.0.1"
# Windows 上 8704-8803 可能被 Hyper-V/WSL 保留，允许用环境变量覆盖监听端口。
LOCAL_PORT = int(os.getenv("CAHNGGE_LOCAL_PORT", "8765"))
DEPLOY_AGENT_PORT = 8099
APP_PORT = 8088
BOOTSTRAP_URL = "https://github.com/heluofan/cahngge"
HTTP_CLIENT = httpx.AsyncClient(timeout=None, follow_redirects=False)


class SSHConnectRequest(BaseModel):
    host: str
    port: int = 22
    username: str
    password: str = ""
    key_path: str = ""
    deploy_root: str = "/data/heluofan"


class ForwardHandler(socketserver.BaseRequestHandler):
    @staticmethod
    def _copy_stream(source, destination) -> None:
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    break
                destination.sendall(data)
        except (OSError, EOFError, paramiko.SSHException):
            pass
        finally:
            try:
                destination.close()
            except Exception:
                pass

    def handle(self) -> None:
        transport = self.server.transport
        if transport is None or not transport.is_active():
            return
        channel = None
        try:
            channel = transport.open_channel(
                "direct-tcpip",
                self.server.remote_address,
                self.request.getpeername(),
                timeout=10,
            )
            if channel is None:
                return
            upstream = threading.Thread(
                target=self._copy_stream,
                args=(self.request, channel),
                daemon=True,
            )
            upstream.start()
            self._copy_stream(channel, self.request)
            channel.close()
            try:
                self.request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            upstream.join(timeout=1)
        except (OSError, EOFError, paramiko.SSHException):
            return
        finally:
            if channel is not None:
                channel.close()


class ForwardServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class SSHSession:
    def __init__(
        self,
        client: paramiko.SSHClient,
        api_forward: ForwardServer,
        deploy_forward: ForwardServer,
        deploy_token: str,
        deploy_root: str,
        host: str,
        port: int,
        username: str,
        health: dict[str, Any],
    ) -> None:
        self.client = client
        self.api_forward = api_forward
        self.deploy_forward = deploy_forward
        self.deploy_token = deploy_token
        self.deploy_root = deploy_root
        self.host = host
        self.port = port
        self.username = username
        self.health = health

    @property
    def api_port(self) -> int:
        return int(self.api_forward.server_address[1])

    @property
    def deploy_port(self) -> int:
        return int(self.deploy_forward.server_address[1])

    def close(self) -> None:
        for server in (self.api_forward, self.deploy_forward):
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        try:
            self.client.close()
        except Exception:
            pass


SESSION: SSHSession | None = None
SESSION_LOCK = threading.RLock()


def _exec(client: paramiko.SSHClient, command: str, timeout: int = 900) -> tuple[str, str]:
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    stdin.close()
    output = stdout.read().decode("utf-8", "replace")
    error = stderr.read().decode("utf-8", "replace")
    status = stdout.channel.recv_exit_status()
    if status != 0:
        detail = (error or output).strip()
        raise RuntimeError(detail[-5000:] or f"远程命令执行失败，退出码 {status}")
    return output, error


def _validate_request(payload: SSHConnectRequest) -> tuple[str, int, str, str]:
    host = payload.host.strip()
    username = payload.username.strip()
    if not host or len(host) > 253 or any(ch.isspace() for ch in host):
        raise ValueError("服务器地址无效。")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", username):
        raise ValueError("SSH 用户名只能包含字母、数字、点、下划线和连字符。")
    if payload.port < 1 or payload.port > 65535:
        raise ValueError("SSH 端口必须在 1–65535 之间。")
    root = payload.deploy_root.strip()
    if (
        not root.startswith("/")
        or "\x00" in root
        or any(part == ".." for part in root.split("/"))
        or root == "/"
    ):
        raise ValueError("服务器部署根目录必须是有效的绝对路径，例如 /data/heluofan。")
    return host, payload.port, username, posixpath.normpath(root)


def _make_forward(transport: paramiko.Transport, remote_port: int) -> ForwardServer:
    server = ForwardServer((LOCAL_HOST, 0), ForwardHandler)
    server.transport = transport
    server.remote_address = ("127.0.0.1", remote_port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _disconnect_current() -> None:
    global SESSION
    with SESSION_LOCK:
        old = SESSION
        SESSION = None
    if old is not None:
        old.close()


SSH_CREDENTIAL_SERVICE = "cahngge-ssh"


def _ssh_secret_account(username: str, host: str) -> str:
    return "ssh-" + username + "@" + host


def ssh_secret_get(username: str, host: str) -> str:
    """从系统凭据库读取已保存的 SSH 密码；不可用时返回空串。"""
    try:
        import keyring
        return keyring.get_password(SSH_CREDENTIAL_SERVICE, _ssh_secret_account(username, host)) or ""
    except Exception:
        return ""


def ssh_secret_set(username: str, host: str, password: str) -> bool:
    """保存 SSH 密码到系统凭据库，返回是否成功（不影响连接本身）。"""
    try:
        import keyring
        if password:
            keyring.set_password(SSH_CREDENTIAL_SERVICE, _ssh_secret_account(username, host), password)
        return True
    except Exception:
        return False


def _connect_and_bootstrap(payload: SSHConnectRequest) -> dict[str, Any]:
    global SESSION
    host, port, username, deploy_root = _validate_request(payload)
    _disconnect_current()

    # 密码留空时回退到系统凭据库中保存的密码，避免每次重填。
    password = payload.password or ssh_secret_get(username, host)

    key_path = payload.key_path.strip()
    if key_path:
        expanded_key = Path(key_path).expanduser()
        if not expanded_key.is_file():
            raise ValueError(f"找不到 SSH 私钥文件：{expanded_key}")
        key_path = str(expanded_key)
    else:
        key_path = ""

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    api_forward = None
    deploy_forward = None

    try:
        try:
            client.connect(
                hostname=host,
                port=port,
                username=username,
                password=password or None,
                key_filename=key_path or None,
                timeout=20,
                banner_timeout=20,
                auth_timeout=30,
                allow_agent=True,
                look_for_keys=True,
                compress=True,
            )
        except paramiko.AuthenticationException as exc:
            raise RuntimeError(
                "SSH 身份验证失败。请检查用户名、密码、私钥路径，或确认本机 ssh-agent 已加载正确密钥。"
            ) from exc
        except paramiko.BadHostKeyException as exc:
            raise RuntimeError(
                "SSH 主机指纹与本机 known_hosts 中保存的记录不一致。为防止连接到冒充服务器的主机，已拒绝连接；请核实服务器指纹后再处理 known_hosts。"
            ) from exc
        except paramiko.SSHException as exc:
            message = str(exc).lower()
            if "not found in known_hosts" in message or "known_hosts" in message:
                command = f"ssh -p {port} {username}@{host}"
                raise RuntimeError(
                    "这是本机首次连接该 SSH 地址，尚未验证服务器指纹。请先在 Windows PowerShell 执行下面的命令，核对并接受服务器指纹后退出，再回到网页点击连接：\n"
                    + command
                ) from exc
            raise RuntimeError(
                "SSH 握手失败：" + str(exc) + "。请检查端口、网络和服务器 SSH 配置。"
            ) from exc

        home_output, _ = _exec(client, 'printf "%s" "$HOME"', timeout=20)
        remote_home = home_output.strip()
        if not remote_home.startswith("/"):
            raise RuntimeError("无法读取服务器用户的 HOME 目录。")

        quoted_root = shlex.quote(deploy_root)
        _exec(
            client,
            f"mkdir -p -- {quoted_root} && test -d {quoted_root} && test -w {quoted_root}",
            timeout=30,
        )

        stage_dir = posixpath.join(remote_home, ".cache", "cahngge-bootstrap")
        remote_bootstrap = posixpath.join(stage_dir, "bootstrap_deployer.sh")
        remote_agent = posixpath.join(stage_dir, "deployer_agent.py")
        _exec(client, "mkdir -p -- " + shlex.quote(stage_dir), timeout=30)

        sftp = client.open_sftp()
        try:
            sftp.put(str(ROOT / "scripts" / "bootstrap_deployer.sh"), remote_bootstrap)
            sftp.put(str(ROOT / "scripts" / "deployer_agent.py"), remote_agent)
            sftp.chmod(remote_bootstrap, 0o700)
            sftp.chmod(remote_agent, 0o600)
        finally:
            sftp.close()

        assignments = {
            "DEPLOY_AGENT_SOURCE": remote_agent,
            "DEPLOY_AGENT_ROOT": deploy_root,
            "DEPLOY_AGENT_BIND": "127.0.0.1",
            "DEPLOY_AGENT_PORT": str(DEPLOY_AGENT_PORT),
            "DEPLOY_AGENT_CORS_ORIGINS": f"http://127.0.0.1:{LOCAL_PORT},http://localhost:{LOCAL_PORT}",
        }
        env_prefix = " ".join(
            key + "=" + shlex.quote(value) for key, value in assignments.items()
        )
        command = env_prefix + " bash " + shlex.quote(remote_bootstrap)
        bootstrap_output, bootstrap_error = _exec(client, command, timeout=900)

        token_path = posixpath.join(
            remote_home, ".config", "cahngge-deployer", "token"
        )
        sftp = client.open_sftp()
        try:
            with sftp.open(token_path, "r") as token_file:
                deploy_token = token_file.read().decode("utf-8").strip()
        finally:
            sftp.close()
        if len(deploy_token) < 40:
            raise RuntimeError("服务器部署代理密钥读取失败。")

        transport = client.get_transport()
        if transport is None or not transport.is_active():
            raise RuntimeError("SSH 连接在部署代理启动后中断。")
        transport.set_keepalive(30)
        deploy_forward = _make_forward(transport, DEPLOY_AGENT_PORT)
        api_forward = _make_forward(transport, APP_PORT)

        health: dict[str, Any] = {}
        last_error = ""
        for _ in range(30):
            try:
                response = httpx.get(
                    f"http://127.0.0.1:{deploy_forward.server_address[1]}/health",
                    headers={"Authorization": "Bearer " + deploy_token},
                    timeout=2.0,
                )
                if response.status_code == 200:
                    health = response.json()
                    break
                last_error = f"部署代理返回 HTTP {response.status_code}"
            except Exception as exc:
                last_error = str(exc)
            time.sleep(0.5)
        if not health.get("ok"):
            raise RuntimeError(
                "SSH 已连接，但部署代理健康检查未通过：" + (last_error or "未知错误")
                + ("\n" + bootstrap_output[-2000:] if bootstrap_output else "")
                + ("\n" + bootstrap_error[-1000:] if bootstrap_error else "")
            )

        session = SSHSession(
            client=client,
            api_forward=api_forward,
            deploy_forward=deploy_forward,
            deploy_token=deploy_token,
            deploy_root=deploy_root,
            host=host,
            port=port,
            username=username,
            health=health,
        )
        with SESSION_LOCK:
            SESSION = session
        # 连接成功才保存密码，避免把错误密码写进凭据库。
        saved_secret = ssh_secret_set(username, host, payload.password) if payload.password else False
        return {
            "ok": True,
            "host": host,
            "port": port,
            "username": username,
            "deploy_root": deploy_root,
            "deploy_token": deploy_token,
            "gpu_devices": health.get("gpu_devices", []),
            "default_gpu_id": health.get("default_gpu_id", 2),
            "api_token": health.get("api_token", ""),
            "last_target_dir": health.get("last_target_dir", ""),
            "message": "SSH 隧道已建立，部署代理已就绪。",
            "password_saved": saved_secret,
        }
    except Exception:
        if api_forward is not None:
            try:
                api_forward.shutdown()
                api_forward.server_close()
            except Exception:
                pass
        if deploy_forward is not None:
            try:
                deploy_forward.shutdown()
                deploy_forward.server_close()
            except Exception:
                pass
        client.close()
        raise


app = FastAPI(title="Cahngge Local SSH Controller", docs_url=None, redoc_url=None)


@app.middleware("http")
async def restrict_to_local_browser(request: Request, call_next):
    host_header = request.headers.get("host", "").split(":")[0].strip("[]").lower()
    if host_header not in {"127.0.0.1", "localhost"}:
        return JSONResponse(status_code=403, content={"detail": "本地控制台只允许通过 localhost 访问。"})
    origin = request.headers.get("origin")
    if origin:
        origin_host = (urlsplit(origin).hostname or "").lower()
        if origin_host not in {"127.0.0.1", "localhost"}:
            return JSONResponse(status_code=403, content={"detail": "拒绝来自非本机网页的请求。"})
    return await call_next(request)


@app.get("/local/status")
async def local_status():
    with SESSION_LOCK:
        session = SESSION
    if session is None:
        return {"connected": False}
    return {
        "connected": True,
        "host": session.host,
        "port": session.port,
        "username": session.username,
        "deploy_root": session.deploy_root,
        "deploy_token": session.deploy_token,
        "gpu_devices": session.health.get("gpu_devices", []),
        "default_gpu_id": session.health.get("default_gpu_id", 2),
        "api_token": session.health.get("api_token", ""),
        "last_target_dir": session.health.get("last_target_dir", ""),
    }


@app.post("/local/ssh/connect")
async def connect_ssh(payload: SSHConnectRequest):
    try:
        result = await asyncio.to_thread(_connect_and_bootstrap, payload)
        return result
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="SSH 连接或远程部署代理准备失败：" + str(exc)) from exc


@app.post("/local/ssh/disconnect")
async def disconnect_ssh():
    await asyncio.to_thread(_disconnect_current)
    return {"ok": True, "connected": False}


async def proxy_request(
    request: Request,
    target_port: int,
    upstream_path: str,
    buffer_body: bool = False,
):
    with SESSION_LOCK:
        session = SESSION
    if session is None:
        raise HTTPException(status_code=503, detail="本机尚未建立 SSH 隧道，请先连接 GPU 服务器。")

    upstream_url = f"http://127.0.0.1:{target_port}{upstream_path}"
    if request.url.query:
        upstream_url += "?" + request.url.query
    headers = {
        name: value
        for name, value in request.headers.items()
        if name.lower() in {"authorization", "content-type", "accept", "range"}
    }
    try:
        body = await request.body() if buffer_body else request.stream()
        upstream_request = HTTP_CLIENT.build_request(
            request.method,
            upstream_url,
            headers=headers,
            content=body,
        )
        upstream = await HTTP_CLIENT.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="SSH 隧道转发失败：" + str(exc)) from exc

    response_headers = {
        name: value
        for name, value in upstream.headers.items()
        if name.lower()
        in {
            "content-type",
            "content-disposition",
            "content-length",
            "cache-control",
            "accept-ranges",
            "last-modified",
        }
    }
    return StreamingResponse(
        upstream.aiter_raw(),
        status_code=upstream.status_code,
        headers=response_headers,
        background=BackgroundTask(upstream.aclose),
    )


@app.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
)
async def proxy_app_api(path: str, request: Request):
    return await proxy_request(request, SESSION.api_port if SESSION else APP_PORT, "/api/" + path)


@app.api_route("/deploy/{path:path}", methods=["GET", "POST", "OPTIONS"])
async def proxy_deployer_api(path: str, request: Request):
    # The small stdlib deployment agent reads Content-Length before parsing JSON.
    return await proxy_request(
        request,
        SESSION.deploy_port if SESSION else DEPLOY_AGENT_PORT,
        "/" + path,
        buffer_body=True,
    )


from backend.video_studio import router as video_studio_router

app.include_router(video_studio_router)
app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


@app.on_event("shutdown")
async def close_http_client() -> None:
    await HTTP_CLIENT.aclose()


def main() -> None:
    if not FRONTEND_DIR.is_dir():
        raise SystemExit("frontend/ directory is missing. Run this app from the cahngge repository.")
    print(f"Cahngge local console: http://{LOCAL_HOST}:{LOCAL_PORT}", flush=True)
    print("SSH credentials are used in memory only; no public server port is opened.", flush=True)
    threading.Thread(
        target=lambda: (time.sleep(1.2), webbrowser.open(f"http://{LOCAL_HOST}:{LOCAL_PORT}")),
        daemon=True,
    ).start()
    try:
        uvicorn.run(app, host=LOCAL_HOST, port=LOCAL_PORT, log_level="info")
    finally:
        _disconnect_current()


if __name__ == "__main__":
    main()
