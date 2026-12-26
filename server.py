"""Unified local MCP gateway (Streamable HTTP + Bearer Auth + async CLI workers)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import parse_qs, parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

import uvicorn
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from worker_manager import (
    cancel_worker_task,
    dispatch_worker_task,
    get_capabilities_info,
    get_runtime_dir,
    get_task_status_info,
    list_directory,
    load_config,
    patch_file_content,
    read_file_range,
    validate_startup_config,
    write_audit_log,
    write_file_content,
)

T = TypeVar("T")

OAUTH_CODE_TTL_SEC = 300
OAUTH_ACCESS_TOKEN_TTL_SEC = 86400 * 7
_OAUTH_LOCK = threading.Lock()
_AUTH_CODES: dict[str, dict[str, Any]] = {}

mcp = FastMCP(
    name="local-orchestrator-mcp",
    instructions=(
        "新对话请先调用 get_capabilities() 了解当前可用的 CLI Worker、成本等级与允许访问的目录白名单。"
        "所有文件读写（fs_list/fs_read/fs_write/fs_patch）和任务派发（dispatch_worker）仅在 allowed_roots "
        "白名单目录内执行；长耗时任务请使用 dispatch_worker 异步启动并通过 get_task_status() 轮询进度。"
        "当遇到 PermissionError（目标路径不在 allowed_roots 内）时，请主动用通俗语言告知用户具体缺少哪个目录或盘符，"
        "并提示用户将其添加到项目 config.json 的 allowed_roots 数组中（Windows 路径需写双反斜杠，如 \"E:\\\\Workspace\" 或 \"E:\\\\\"），"
        "保存后立即热生效，无需重启 Start-MCP.bat。"
        "当目标 CLI Worker 显示 available=false 或执行命令被权限模式拦截时，请主动说明原因并指引用户检查 workers.json "
        "中的可执行文件路径或权限参数（修改 workers.json 同样热生效；若新安装了 CLI 并修改系统 PATH，则需重启 Start-MCP.bat）。"
    ),
)


def _run_audited(tool_name: str, target: str, fn: Callable[[], T]) -> T:
    try:
        result = fn()
        write_audit_log(tool_name, target, "ok")
        return result
    except PermissionError as exc:
        write_audit_log(tool_name, target, "denied", str(exc))
        raise
    except Exception as exc:
        write_audit_log(tool_name, target, "error", str(exc))
        raise


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def get_capabilities() -> dict[str, Any]:
    """Hot-reload workers.json and config.json, returning available workers, allowed_roots, and CLI PATH checks.

    Call this tool before dispatching work to discover:
    1. All configured workers (id, display_name, description, strengths, cost_tier).
    2. Whether each worker's CLI binary (e.g. `claude`, `agy`) is currently available in PATH.
    3. The active `allowed_roots` directory whitelist, `max_read_chars`, and `default_worker_timeout_sec`.
    Changes made to `workers.json` or `config.json` take effect immediately without restarting the server.
    """
    return _run_audited("get_capabilities", "workers.json", get_capabilities_info)


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def fs_list(path: str, max_depth: int = 2) -> dict[str, Any]:
    """List directory contents inside allowed_roots up to max_depth.

    Automatically ignores `.git`, `node_modules`, `__pycache__`, and `.venv`, as well as
    symlinks whose targets escape `allowed_roots`.

    Args:
        path: Absolute directory path inside one of `allowed_roots`.
        max_depth: Traversal depth (0 to 10, default 2).
    Returns:
        Dictionary containing `root`, `count`, `truncated`, and `entries` (`path`, `type`, `size_bytes`).
    """
    return _run_audited("fs_list", path, lambda: list_directory(path=path, max_depth=max_depth))


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def fs_read(path: str, start_line: int = 1, end_line: int = 200) -> dict[str, Any]:
    """Read a UTF-8 text file by 1-based line range inside allowed_roots.

    Automatically handles decoding errors, prefixes each line with its line number,
    and enforces `max_read_chars` from config.json to avoid overflowing context.

    Args:
        path: Absolute file path inside one of `allowed_roots`.
        start_line: 1-based inclusive start line (default 1).
        end_line: 1-based inclusive end line (default 200).
    Returns:
        Dictionary with `path`, `total_lines`, `start_line`, `end_line`, `truncated`, and `content`.
    """
    return _run_audited(
        "fs_read",
        f"{path}:{start_line}-{end_line}",
        lambda: read_file_range(path=path, start_line=start_line, end_line=end_line),
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def fs_write(path: str, content: str, overwrite: bool = True, append: bool = False) -> dict[str, Any]:
    """Create, overwrite, or append UTF-8 content to a file inside allowed_roots.

    Automatically creates parent directories. For very large content (>100KB), split into
    multiple calls using `append=False` for the first chunk and `append=True` for subsequent chunks.

    Args:
        path: Absolute destination file path inside one of `allowed_roots`.
        content: UTF-8 text content to write or append.
        overwrite: If False (and append=False), fail when the file already exists (default True).
        append: If True, append `content` to the end of the file instead of overwriting (default False).
    Returns:
        Dictionary with `path`, `bytes_written`, `overwritten`, and `appended`.
    """
    return _run_audited(
        "fs_write",
        path,
        lambda: write_file_content(path=path, content=content, overwrite=overwrite, append=append),
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": False,
    }
)
def fs_patch(path: str, old_text: str, new_text: str) -> dict[str, Any]:
    """Perform an exact, unique search-and-replace edit on a UTF-8 file inside allowed_roots.

    Fails safely if `old_text` is not found or matches more than once, preventing unintended edits.

    Args:
        path: Absolute file path inside one of `allowed_roots`.
        old_text: Exact substring that must appear uniquely in the file.
        new_text: Replacement text.
    Returns:
        Dictionary with `path`, `bytes_written`, and `replacements`.
    """
    return _run_audited(
        "fs_patch",
        path,
        lambda: patch_file_content(path=path, old_text=old_text, new_text=new_text),
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    }
)
def dispatch_worker(
    worker_id: str,
    workdir: str,
    task_prompt: str,
    timeout_sec: int | None = None,
) -> dict[str, Any]:
    """Asynchronously dispatch a configured CLI worker inside a whitelisted working directory.

    This tool NEVER blocks waiting for the CLI subprocess to finish. It validates `worker_id`
    (from hot-loaded `workers.json`) and `workdir` (must be inside `allowed_roots`), spawns the
    subprocess safely with `shell=False` and UTF-8 logging, and immediately returns a `task_id`.
    Use `get_task_status(task_id)` to monitor progress and inspect output.

    Args:
        worker_id: Worker ID defined in `workers.json` (e.g. `claude_fast`, `claude_reasoning`, `agy_cli`).
        workdir: Absolute working directory inside `allowed_roots` used as subprocess `cwd`.
        task_prompt: Prompt/instruction passed via the `{prompt}` argument placeholder.
        timeout_sec: Optional execution timeout in seconds (defaults to `default_worker_timeout_sec`).
    Returns:
        Dictionary containing `task_id`, `worker_id`, `workdir`, `status` ("running"), `pid`, and `log_file`.
    """
    return _run_audited(
        "dispatch_worker",
        f"{worker_id}@{workdir}",
        lambda: dispatch_worker_task(
            worker_id=worker_id,
            workdir=workdir,
            task_prompt=task_prompt,
            timeout_sec=timeout_sec,
        ),
    )


@mcp.tool(
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def get_task_status(task_id: str, tail_chars: int = 4000) -> dict[str, Any]:
    """Query status, duration, exit code, and trailing stdout/stderr output for a dispatched worker task.

    Args:
        task_id: Task ID returned by `dispatch_worker`.
        tail_chars: Maximum trailing characters of stdout/stderr log to return (default 4000).
    Returns:
        Dictionary with `status` (`running` | `completed` | `failed` | `timeout` | `cancelled`),
        `duration_sec`, `exit_code`, `log_file`, `error`, and `output_tail`.
    """
    return _run_audited(
        "get_task_status",
        task_id,
        lambda: get_task_status_info(task_id=task_id, tail_chars=tail_chars),
    )


@mcp.tool(
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
def cancel_task(task_id: str) -> dict[str, Any]:
    """Cancel a running worker task by terminating its Windows/POSIX process tree and updating state.

    Args:
        task_id: Task ID returned by `dispatch_worker`.
    Returns:
        Dictionary indicating whether the task was cancelled and its updated status.
    """
    return _run_audited("cancel_task", task_id, lambda: cancel_worker_task(task_id=task_id))


@mcp.custom_route("/health", methods=["GET"])
async def health_check(_request: Request) -> JSONResponse:
    """Unauthenticated liveness probe for local monitoring and Cloudflare Tunnel checks."""
    return JSONResponse({"status": "ok", "service": "local-orchestrator-mcp"})


def _load_oauth_config() -> dict[str, str]:
    """Load OAuth 2.1 settings from config.json with env var overrides."""
    cfg = load_config()
    cfg_path = Path(cfg["config_path"])
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))

    env_secret = os.environ.get("MCP_OAUTH_CLIENT_SECRET")
    oauth_secret = env_secret if env_secret else str(raw.get("oauth_client_secret", ""))

    env_passcode = os.environ.get("MCP_OAUTH_PASSCODE")
    oauth_passcode = env_passcode if env_passcode else str(raw.get("oauth_passcode", ""))

    return {
        "public_base_url": str(raw.get("public_base_url", "")).strip().rstrip("/"),
        "oauth_client_id": str(raw.get("oauth_client_id", "gemini-local-mcp")).strip(),
        "oauth_client_secret": oauth_secret,
        "oauth_passcode": oauth_passcode,
    }


def _resolve_public_base_url(headers: list[tuple[bytes, bytes]], scheme: str = "http") -> str:
    """Return configured public_base_url or infer it from Host + X-Forwarded-Proto."""
    oauth_cfg = _load_oauth_config()
    if oauth_cfg["public_base_url"]:
        return oauth_cfg["public_base_url"]

    header_map: dict[str, str] = {}
    for raw_name, raw_val in headers:
        header_map[raw_name.decode("latin-1").lower()] = raw_val.decode("latin-1")

    proto = header_map.get("x-forwarded-proto", scheme).split(",")[0].strip() or "http"
    host = header_map.get("x-forwarded-host") or header_map.get("host", "")
    host = host.split(",")[0].strip()
    if not host:
        cfg = load_config()
        host = f"{cfg['host']}:{cfg['port']}"
    return f"{proto}://{host}".rstrip("/")


def _is_allowed_redirect_uri(redirect_uri: str) -> bool:
    """Allow only Google Connected Apps callback or loopback URLs."""
    if not redirect_uri:
        return False
    parsed = urlsplit(redirect_uri)
    if parsed.scheme == "https" and parsed.netloc == "oauth-redirect.googleusercontent.com":
        return redirect_uri.startswith("https://oauth-redirect.googleusercontent.com/")
    if parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost", "::1"):
        return True
    return False


def _oauth_tokens_path() -> Path:
    runtime_dir = get_runtime_dir()
    runtime_dir.mkdir(parents=True, exist_ok=True)
    return runtime_dir / "oauth_tokens.json"


def _load_oauth_tokens_unlocked() -> list[dict[str, Any]]:
    path = _oauth_tokens_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        tokens = data.get("tokens", [])
        return tokens if isinstance(tokens, list) else []
    except Exception:
        return []


def _save_oauth_tokens_unlocked(tokens: list[dict[str, Any]]) -> None:
    path = _oauth_tokens_path()
    tmp_path = path.with_suffix(".json.tmp")
    payload = json.dumps({"tokens": tokens}, ensure_ascii=False, indent=2)
    tmp_path.write_text(payload, encoding="utf-8")
    tmp_path.replace(path)


def _is_valid_oauth_access_token(token: str) -> bool:
    if not token:
        return False
    now = time.time()
    with _OAUTH_LOCK:
        for entry in _load_oauth_tokens_unlocked():
            if entry.get("revoked"):
                continue
            stored = str(entry.get("access_token", ""))
            if stored and hmac.compare_digest(token, stored):
                return float(entry.get("expires_at", 0)) > now
    return False


def _extract_client_credentials(request: Request, form: dict[str, str]) -> tuple[str, str]:
    """Support both client_secret_basic (Basic Auth header) and client_secret_post."""
    auth_header = request.headers.get("authorization", "").strip()
    if auth_header[:6].lower() == "basic ":
        try:
            decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
            if ":" in decoded:
                cid, csec = decoded.split(":", 1)
                return unquote_plus(cid), unquote_plus(csec)
        except Exception:
            return "", ""
    return form.get("client_id", ""), form.get("client_secret", "")


def _verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool:
    if not code_verifier or not code_challenge or not (43 <= len(code_verifier) <= 128):
        return False
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(computed, code_challenge)


def _render_authorize_html(params: dict[str, str], error_msg: str = "") -> HTMLResponse:
    error_html = (
        f'<p style="color:#c62828;background:#ffebee;padding:10px;border-radius:6px;">'
        f"{html.escape(error_msg)}</p>"
        if error_msg
        else ""
    )
    hidden_fields = "\n".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}" />'
        for k, v in params.items()
    )
    body = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>授权确认 - Local Orchestrator MCP</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #f5f7fa; color: #1f2937; margin: 0; padding: 32px 16px; }}
    .card {{ max-width: 420px; margin: 40px auto; background: #fff; padding: 28px; border-radius: 12px; box-shadow: 0 6px 24px rgba(0,0,0,0.08); }}
    h1 {{ font-size: 1.25rem; margin: 0 0 12px; }}
    p.meta {{ font-size: 0.9rem; color: #4b5563; line-height: 1.5; }}
    label {{ display: block; font-size: 0.9rem; font-weight: 600; margin: 16px 0 6px; }}
    input[type=password] {{ width: 100%; box-sizing: border-box; padding: 10px 12px; border: 1px solid #d1d5db; border-radius: 8px; font-size: 1rem; }}
    button {{ margin-top: 18px; width: 100%; padding: 11px; border: 0; border-radius: 8px; background: #1a73e8; color: #fff; font-size: 1rem; font-weight: 600; cursor: pointer; }}
    button:hover {{ background: #1557b0; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Local Orchestrator MCP 授权确认</h1>
    <p class="meta">客户端 <strong>{html.escape(params.get("client_id", ""))}</strong> 请求访问本地工作区文件与 CLI Worker 调度能力。</p>
    {error_html}
    <form method="post" action="/oauth/authorize">
      {hidden_fields}
      <label for="passcode">本地授权口令（oauth_passcode）</label>
      <input id="passcode" name="passcode" type="password" required autofocus autocomplete="current-password" />
      <button type="submit">确认授权</button>
    </form>
  </div>
</body>
</html>"""
    return HTMLResponse(content=body, status_code=403 if error_msg else 200)


def _validate_authorize_params(params: dict[str, str]) -> str | None:
    oauth_cfg = _load_oauth_config()
    client_id = params.get("client_id", "")
    if not oauth_cfg["oauth_client_id"] or not hmac.compare_digest(client_id, oauth_cfg["oauth_client_id"]):
        return "invalid_client: client_id is not registered."
    if params.get("response_type") != "code":
        return "unsupported_response_type: only 'code' is supported."
    if not _is_allowed_redirect_uri(params.get("redirect_uri", "")):
        return "invalid_request: redirect_uri is not allowed."
    if not params.get("code_challenge"):
        return "invalid_request: code_challenge is required."
    if params.get("code_challenge_method", "") != "S256":
        return "invalid_request: code_challenge_method must be 'S256'."
    return None


async def _parse_form_body(request: Request) -> dict[str, str]:
    raw_bytes = await request.body()
    parsed = parse_qs(raw_bytes.decode("utf-8", errors="replace"), keep_blank_values=True)
    return {k: v[0] for k, v in parsed.items() if v}


@mcp.custom_route("/.well-known/oauth-protected-resource", methods=["GET"])
async def oauth_protected_resource(request: Request) -> JSONResponse:
    """RFC 9728 OAuth Protected Resource Metadata."""
    base_url = _resolve_public_base_url(request.headers.raw, request.url.scheme)
    return JSONResponse({
        "resource": f"{base_url}/mcp",
        "authorization_servers": [base_url],
        "bearer_methods_supported": ["header"],
    })


@mcp.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])
async def oauth_authorization_server(request: Request) -> JSONResponse:
    """RFC 8414 OAuth 2.1 Authorization Server Metadata."""
    base_url = _resolve_public_base_url(request.headers.raw, request.url.scheme)
    return JSONResponse({
        "issuer": base_url,
        "authorization_endpoint": f"{base_url}/oauth/authorize",
        "token_endpoint": f"{base_url}/oauth/token",
        "revocation_endpoint": f"{base_url}/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
    })


@mcp.custom_route("/oauth/authorize", methods=["GET", "POST"])
async def oauth_authorize(request: Request):
    """OAuth 2.1 Authorization Endpoint with local passcode confirmation."""
    if request.method == "GET":
        q = request.query_params
        params = {
            "client_id": q.get("client_id", ""),
            "redirect_uri": q.get("redirect_uri", ""),
            "response_type": q.get("response_type", ""),
            "code_challenge": q.get("code_challenge", ""),
            "code_challenge_method": q.get("code_challenge_method", ""),
        }
        if "state" in q:
            params["state"] = q.get("state", "")
        if "scope" in q:
            params["scope"] = q.get("scope", "")

        err = _validate_authorize_params(params)
        if err:
            return JSONResponse({"error": "invalid_request", "error_description": err}, status_code=400)
        return _render_authorize_html(params)

    form = await _parse_form_body(request)
    params = {
        "client_id": form.get("client_id", ""),
        "redirect_uri": form.get("redirect_uri", ""),
        "response_type": form.get("response_type", ""),
        "code_challenge": form.get("code_challenge", ""),
        "code_challenge_method": form.get("code_challenge_method", ""),
    }
    if "state" in form:
        params["state"] = form["state"]
    if "scope" in form:
        params["scope"] = form["scope"]

    err = _validate_authorize_params(params)
    if err:
        return JSONResponse({"error": "invalid_request", "error_description": err}, status_code=400)

    oauth_cfg = _load_oauth_config()
    expected_passcode = oauth_cfg["oauth_passcode"]
    provided_passcode = form.get("passcode", "")
    if not expected_passcode or not provided_passcode or not hmac.compare_digest(provided_passcode, expected_passcode):
        write_audit_log("oauth_authorize", params["client_id"], "denied", "invalid passcode")
        return _render_authorize_html(params, error_msg="口令错误或未配置 oauth_passcode，请重试。")

    code = secrets.token_urlsafe(32)
    with _OAUTH_LOCK:
        now = time.time()
        expired = [k for k, v in _AUTH_CODES.items() if v["expires_at"] < now]
        for k in expired:
            _AUTH_CODES.pop(k, None)
        _AUTH_CODES[code] = {
            "client_id": params["client_id"],
            "redirect_uri": params["redirect_uri"],
            "code_challenge": params["code_challenge"],
            "expires_at": now + OAUTH_CODE_TTL_SEC,
        }

    parts = urlsplit(params["redirect_uri"])
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    query_pairs.append(("code", code))
    if "state" in params:
        query_pairs.append(("state", params["state"]))
    redirect_target = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_pairs), parts.fragment))

    write_audit_log("oauth_authorize", params["client_id"], "ok")
    return RedirectResponse(url=redirect_target, status_code=302)


@mcp.custom_route("/oauth/token", methods=["POST"])
async def oauth_token(request: Request) -> JSONResponse:
    """OAuth 2.1 Token Endpoint supporting authorization_code (PKCE S256) and refresh_token."""
    form = await _parse_form_body(request)
    client_id, client_secret = _extract_client_credentials(request, form)
    oauth_cfg = _load_oauth_config()

    if (
        not oauth_cfg["oauth_client_id"]
        or not oauth_cfg["oauth_client_secret"]
        or not hmac.compare_digest(client_id, oauth_cfg["oauth_client_id"])
        or not hmac.compare_digest(client_secret, oauth_cfg["oauth_client_secret"])
    ):
        write_audit_log("oauth_token", client_id or "unknown", "denied", "invalid client credentials")
        return JSONResponse({"error": "invalid_client"}, status_code=401)

    grant_type = form.get("grant_type", "")
    headers = {"Cache-Control": "no-store", "Pragma": "no-cache"}

    if grant_type == "authorization_code":
        code = form.get("code", "")
        redirect_uri = form.get("redirect_uri", "")
        code_verifier = form.get("code_verifier", "")

        with _OAUTH_LOCK:
            code_record = _AUTH_CODES.pop(code, None)

        if not code_record or time.time() > float(code_record["expires_at"]):
            return JSONResponse({"error": "invalid_grant", "error_description": "Invalid or expired code."}, status_code=400)
        if not hmac.compare_digest(client_id, code_record["client_id"]) or redirect_uri != code_record["redirect_uri"]:
            return JSONResponse({"error": "invalid_grant", "error_description": "Client or redirect_uri mismatch."}, status_code=400)
        if not _verify_pkce_s256(code_verifier, code_record["code_challenge"]):
            return JSONResponse({"error": "invalid_grant", "error_description": "PKCE code_verifier mismatch."}, status_code=400)

        now = time.time()
        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(40)
        with _OAUTH_LOCK:
            tokens = _load_oauth_tokens_unlocked()
            tokens.append({
                "access_token": access_token,
                "refresh_token": refresh_token,
                "client_id": client_id,
                "created_at": now,
                "expires_at": now + OAUTH_ACCESS_TOKEN_TTL_SEC,
                "revoked": False,
            })
            _save_oauth_tokens_unlocked(tokens)

        write_audit_log("oauth_token", client_id, "ok", "grant_type=authorization_code")
        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": OAUTH_ACCESS_TOKEN_TTL_SEC,
                "refresh_token": refresh_token,
            },
            headers=headers,
        )

    if grant_type == "refresh_token":
        provided_refresh = form.get("refresh_token", "")
        if not provided_refresh:
            return JSONResponse({"error": "invalid_request", "error_description": "refresh_token is required."}, status_code=400)

        now = time.time()
        new_access = secrets.token_urlsafe(32)
        new_refresh = secrets.token_urlsafe(40)

        with _OAUTH_LOCK:
            tokens = _load_oauth_tokens_unlocked()
            matched_idx: int | None = None
            for idx, entry in enumerate(tokens):
                if entry.get("revoked"):
                    continue
                if entry.get("client_id") != client_id:
                    continue
                stored_rt = str(entry.get("refresh_token", ""))
                if stored_rt and hmac.compare_digest(provided_refresh, stored_rt):
                    matched_idx = idx
                    break

            if matched_idx is None:
                return JSONResponse({"error": "invalid_grant", "error_description": "Invalid or revoked refresh_token."}, status_code=400)

            tokens[matched_idx] = {
                "access_token": new_access,
                "refresh_token": new_refresh,
                "client_id": client_id,
                "created_at": now,
                "expires_at": now + OAUTH_ACCESS_TOKEN_TTL_SEC,
                "revoked": False,
            }
            _save_oauth_tokens_unlocked(tokens)

        write_audit_log("oauth_token", client_id, "ok", "grant_type=refresh_token")
        return JSONResponse(
            {
                "access_token": new_access,
                "token_type": "Bearer",
                "expires_in": OAUTH_ACCESS_TOKEN_TTL_SEC,
                "refresh_token": new_refresh,
            },
            headers=headers,
        )

    return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)


@mcp.custom_route("/oauth/revoke", methods=["POST"])
async def oauth_revoke(request: Request) -> JSONResponse:
    """RFC 7009 Token Revocation Endpoint."""
    content_type = request.headers.get("content-type", "").lower()
    if "application/json" in content_type:
        try:
            raw_json = json.loads((await request.body()).decode("utf-8"))
            form = {str(k): str(v) for k, v in raw_json.items()} if isinstance(raw_json, dict) else {}
        except Exception:
            form = {}
    else:
        form = await _parse_form_body(request)

    if request.headers.get("authorization", "").strip() or "client_secret" in form:
        client_id, client_secret = _extract_client_credentials(request, form)
        oauth_cfg = _load_oauth_config()
        if (
            not oauth_cfg["oauth_client_id"]
            or not oauth_cfg["oauth_client_secret"]
            or not hmac.compare_digest(client_id, oauth_cfg["oauth_client_id"])
            or not hmac.compare_digest(client_secret, oauth_cfg["oauth_client_secret"])
        ):
            return JSONResponse({"error": "invalid_client"}, status_code=401)

    token_to_revoke = form.get("token", "")
    revoked_count = 0
    if token_to_revoke:
        with _OAUTH_LOCK:
            tokens = _load_oauth_tokens_unlocked()
            changed = False
            for entry in tokens:
                at = str(entry.get("access_token", ""))
                rt = str(entry.get("refresh_token", ""))
                if (at and hmac.compare_digest(token_to_revoke, at)) or (rt and hmac.compare_digest(token_to_revoke, rt)):
                    if not entry.get("revoked"):
                        entry["revoked"] = True
                        changed = True
                        revoked_count += 1
            if changed:
                _save_oauth_tokens_unlocked(tokens)

    write_audit_log("oauth_revoke", "token", "ok", f"revoked={revoked_count}")
    return JSONResponse({"revoked": True}, status_code=200)


class BearerAuthMiddleware:
    """Pure ASGI Bearer authentication middleware (exempts /health, /.well-known/*, /oauth/*)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "").upper()
        if (
            (path == "/health" and method in ("GET", "HEAD"))
            or path.startswith("/.well-known/")
            or path.startswith("/oauth/")
        ):
            await self.app(scope, receive, send)
            return

        expected_token = load_config().get("auth_token", "")
        provided_token = ""
        headers = scope.get("headers", [])
        for raw_name, raw_value in headers:
            if raw_name.lower() == b"authorization":
                header_val = raw_value.decode("latin-1").strip()
                if header_val[:7].lower() == "bearer ":
                    provided_token = header_val[7:].strip()
                break

        is_static_valid = bool(expected_token and provided_token and hmac.compare_digest(provided_token, expected_token))
        is_oauth_valid = _is_valid_oauth_access_token(provided_token) if not is_static_valid else False

        if not (is_static_valid or is_oauth_valid):
            write_audit_log("http_auth", path, "denied", f"method={method}")
            base_url = _resolve_public_base_url(headers, scope.get("scheme", "http"))
            www_auth = f'Bearer resource_metadata="{base_url}/.well-known/oauth-protected-resource"'
            body = json.dumps({"error": "Unauthorized"}).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"www-authenticate", www_auth.encode("latin-1")),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(scope, receive, send)


def create_app():
    """Build the Starlette ASGI app exposing Streamable HTTP MCP at /mcp."""
    return mcp.http_app(
        transport="streamable-http",
        path="/mcp",
        stateless_http=True,
        middleware=[Middleware(BearerAuthMiddleware)],
    )


def _disable_windows_quick_edit() -> None:
    """Disable Windows console QuickEdit mode so clicking the window never freezes the server."""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        std_input_handle = -10
        enable_quick_edit = 0x0040
        enable_extended_flags = 0x0080
        handle = kernel32.GetStdHandle(std_input_handle)
        mode = ctypes.c_uint32()
        if handle and kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            new_mode = (mode.value & ~enable_quick_edit) | enable_extended_flags
            kernel32.SetConsoleMode(handle, new_mode)
    except Exception:
        pass


def main() -> None:
    _disable_windows_quick_edit()
    warnings = validate_startup_config()
    for warning in warnings:
        print(f"[WARN] {warning}", file=sys.stderr)

    cfg = load_config()
    app = create_app()
    print(f"[INFO] Starting local-orchestrator-mcp on http://{cfg['host']}:{cfg['port']}/mcp")
    uvicorn.run(
        app,
        host=cfg["host"],
        port=cfg["port"],
        log_level="info",
        timeout_keep_alive=120,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
    )


if __name__ == "__main__":
    main()
