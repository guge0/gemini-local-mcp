"""Automated test suite for local-orchestrator-mcp."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

import server
import worker_manager


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create isolated workspace, config.json, workers.json, and .runtime directory."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("top secret", encoding="utf-8")

    runtime_dir = tmp_path / ".runtime"
    config_path = tmp_path / "config.json"
    workers_path = tmp_path / "workers.json"

    config_data = {
        "host": "127.0.0.1",
        "port": 8765,
        "auth_token": "test-super-secret-token-123",
        "public_base_url": "https://mcp.example.com",
        "oauth_client_id": "gemini-local-mcp",
        "oauth_client_secret": "test-oauth-client-secret-456",
        "oauth_passcode": "pass-998877",
        "allowed_roots": [str(workspace)],
        "max_read_chars": 500,
        "default_worker_timeout_sec": 30,
    }
    workers_data = {
        "workers": [
            {
                "id": "py_echo",
                "display_name": "Python Runner",
                "description": "Local test runner",
                "strengths": ["testing"],
                "cost_tier": "low",
                "command": [sys.executable, "-c", "{prompt}"],
                "env": {},
            }
        ]
    }

    config_path.write_text(json.dumps(config_data), encoding="utf-8")
    workers_path.write_text(json.dumps(workers_data), encoding="utf-8")

    monkeypatch.setenv("MCP_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("MCP_WORKERS_PATH", str(workers_path))
    monkeypatch.setenv("MCP_RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setenv("MCP_DISABLE_TOAST", "1")
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("MCP_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("MCP_OAUTH_PASSCODE", raising=False)

    return {
        "workspace": workspace,
        "outside": outside,
        "runtime_dir": runtime_dir,
        "config_path": config_path,
        "workers_path": workers_path,
        "token": config_data["auth_token"],
        "public_base_url": config_data["public_base_url"],
        "oauth_client_id": config_data["oauth_client_id"],
        "oauth_client_secret": config_data["oauth_client_secret"],
        "oauth_passcode": config_data["oauth_passcode"],
    }


def test_path_traversal_blocked(isolated_env):
    ws: Path = isolated_env["workspace"]
    outside: Path = isolated_env["outside"]

    traversal_inputs = [
        "../../Windows/System32",
        str(ws / ".." / ".." / "Windows" / "System32"),
        str(ws / ".." / "outside" / "secret.txt"),
        str(outside / "secret.txt"),
    ]

    for bad_path in traversal_inputs:
        with pytest.raises(PermissionError):
            server.fs_read(bad_path)
        with pytest.raises(PermissionError):
            server.fs_write(bad_path, "evil")
        with pytest.raises(PermissionError):
            server.fs_patch(bad_path, "a", "b")
        with pytest.raises(PermissionError):
            server.fs_list(bad_path)
        with pytest.raises(PermissionError):
            server.dispatch_worker("py_echo", bad_path, "print('ok')")


def test_fs_write_read_patch_list_roundtrip(isolated_env):
    ws: Path = isolated_env["workspace"]

    # Create ignored directories to verify fs_list skips them
    for ignored in (".git", "node_modules", "__pycache__", ".venv"):
        d = ws / ignored
        d.mkdir()
        (d / "ignored.txt").write_text("skip", encoding="utf-8")

    target = ws / "sub" / "demo.txt"
    write_res = server.fs_write(str(target), "line1\nhello world\nline3\n", overwrite=False)
    assert write_res["bytes_written"] > 0
    assert write_res["overwritten"] is False

    # overwrite=False must reject existing file
    with pytest.raises(FileExistsError):
        server.fs_write(str(target), "new", overwrite=False)

    # Read lines
    read_res = server.fs_read(str(target), start_line=1, end_line=10)
    assert read_res["total_lines"] == 3
    assert "2: hello world" in read_res["content"]

    # Patch unique match
    patch_res = server.fs_patch(str(target), "hello world", "hello mcp")
    assert patch_res["replacements"] == 1
    assert "2: hello mcp" in server.fs_read(str(target), 1, 10)["content"]

    # Patch non-existent match must fail
    with pytest.raises(ValueError, match="not found"):
        server.fs_patch(str(target), "does_not_exist", "x")

    # Patch ambiguous duplicate match must fail
    dup_file = ws / "dup.txt"
    server.fs_write(str(dup_file), "repeat\nrepeat\n")
    with pytest.raises(ValueError, match="matched 2 times"):
        server.fs_patch(str(dup_file), "repeat", "once")

    # List directory and confirm ignored dirs are excluded
    list_res = server.fs_list(str(ws), max_depth=3)
    listed_paths = {item["path"] for item in list_res["entries"]}
    assert "sub" in listed_paths
    assert "sub/demo.txt" in listed_paths
    assert "dup.txt" in listed_paths
    assert not any(p.startswith((".git", "node_modules", "__pycache__", ".venv")) for p in listed_paths)

    # Verify max_read_chars truncation
    big_file = ws / "big.txt"
    server.fs_write(str(big_file), ("A" * 200 + "\n") * 10)
    big_read = server.fs_read(str(big_file), 1, 20)
    assert big_read["truncated"] is True


def test_workers_hot_reload_without_restart(isolated_env):
    caps_before = server.get_capabilities()
    ids_before = [w["id"] for w in caps_before["workers"]]
    assert ids_before == ["py_echo"]
    assert caps_before["workers"][0]["available"] is True

    # Modify workers.json dynamically
    workers_path: Path = isolated_env["workers_path"]
    new_workers = {
        "workers": [
            {
                "id": "py_echo",
                "display_name": "Python Runner",
                "description": "Updated description",
                "strengths": ["testing"],
                "cost_tier": "low",
                "command": [sys.executable, "-c", "{prompt}"],
            },
            {
                "id": "hot_added_worker",
                "display_name": "Hot Added Worker",
                "description": "Added dynamically without restart",
                "strengths": ["hot-reload"],
                "cost_tier": "high",
                "command": ["nonexistent_cli_xyz_123", "-p", "{prompt}"],
            },
        ]
    }
    workers_path.write_text(json.dumps(new_workers), encoding="utf-8")

    caps_after = server.get_capabilities()
    by_id = {w["id"]: w for w in caps_after["workers"]}
    assert "hot_added_worker" in by_id
    assert by_id["py_echo"]["description"] == "Updated description"
    assert by_id["hot_added_worker"]["available"] is False


def test_dispatch_worker_async_completion_and_no_shell_injection(isolated_env):
    ws: Path = isolated_env["workspace"]
    runtime_dir: Path = isolated_env["runtime_dir"]

    # Prompt contains shell metacharacters; with shell=False it runs literally inside Python -c
    prompt = "print('ok & echo INJECTED')"
    dispatched = server.dispatch_worker("py_echo", str(ws), prompt)
    task_id = dispatched["task_id"]
    assert dispatched["status"] == "running"

    # Poll until finished
    deadline = time.monotonic() + 10
    status_res = None
    while time.monotonic() < deadline:
        status_res = server.get_task_status(task_id)
        if status_res["status"] != "running":
            break
        time.sleep(0.05)

    assert status_res is not None
    assert status_res["status"] == "completed"
    assert status_res["exit_code"] == 0
    assert "ok & echo INJECTED" in status_res["output_tail"]

    # Verify persistence files and audit log
    task_json = runtime_dir / "tasks" / f"{task_id}.json"
    assert task_json.exists()
    assert (runtime_dir / "audit.log").exists()


def test_dispatch_worker_timeout(isolated_env):
    ws: Path = isolated_env["workspace"]
    dispatched = server.dispatch_worker(
        "py_echo",
        str(ws),
        "import time; print('sleeping', flush=True); time.sleep(10)",
        timeout_sec=1,
    )
    task_id = dispatched["task_id"]

    deadline = time.monotonic() + 10
    status_res = None
    while time.monotonic() < deadline:
        status_res = server.get_task_status(task_id)
        if status_res["status"] != "running":
            break
        time.sleep(0.1)

    assert status_res is not None
    assert status_res["status"] == "timeout"
    assert "sleeping" in status_res["output_tail"]


def test_dispatch_worker_cancel(isolated_env):
    ws: Path = isolated_env["workspace"]
    dispatched = server.dispatch_worker(
        "py_echo",
        str(ws),
        "import time; time.sleep(15)",
        timeout_sec=30,
    )
    task_id = dispatched["task_id"]
    time.sleep(0.2)

    cancel_res = server.cancel_task(task_id)
    assert cancel_res["cancelled"] is True
    assert cancel_res["status"] == "cancelled"

    time.sleep(0.2)
    final_status = server.get_task_status(task_id)
    assert final_status["status"] == "cancelled"


def test_http_bearer_auth_and_streamable_http_mcp(isolated_env):
    token = isolated_env["token"]

    async def _run():
        app = server.create_app()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
                # 1. /health works without token
                health = await client.get("/health")
                assert health.status_code == 200
                assert health.json()["status"] == "ok"

                init_payload = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest-client", "version": "1.0"},
                    },
                }
                mcp_headers = {
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                }

                # 2. Missing token -> 401 with RFC 9728 WWW-Authenticate header
                unauth = await client.post("/mcp", json=init_payload, headers=mcp_headers)
                assert unauth.status_code == 401
                assert (
                    unauth.headers.get("www-authenticate")
                    == f'Bearer resource_metadata="{isolated_env["public_base_url"]}/.well-known/oauth-protected-resource"'
                )

                # 3. Wrong token -> 401
                wrong_auth = await client.post(
                    "/mcp",
                    json=init_payload,
                    headers={**mcp_headers, "Authorization": "Bearer wrong-token"},
                )
                assert wrong_auth.status_code == 401

                # 4. Valid token -> 200 & MCP initialize + tools/list + tools/call succeed
                ok_auth = await client.post(
                    "/mcp",
                    json=init_payload,
                    headers={**mcp_headers, "Authorization": f"Bearer {token}"},
                )
                assert ok_auth.status_code == 200
                assert "local-orchestrator-mcp" in ok_auth.text

                session_id = ok_auth.headers.get("mcp-session-id")
                session_headers = {**mcp_headers, "Authorization": f"Bearer {token}"}
                if session_id:
                    session_headers["mcp-session-id"] = session_id

                # Send initialized notification
                notif_res = await client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    headers=session_headers,
                )
                assert notif_res.status_code in (200, 202, 204)

                # Call tools/list
                list_res = await client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    headers=session_headers,
                )
                assert list_res.status_code == 200
                for expected_tool in (
                    "get_capabilities",
                    "fs_list",
                    "fs_read",
                    "fs_write",
                    "fs_patch",
                    "dispatch_worker",
                    "get_task_status",
                    "cancel_task",
                ):
                    assert expected_tool in list_res.text

                # Call get_capabilities over MCP HTTP
                call_res = await client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "get_capabilities", "arguments": {}},
                    },
                    headers=session_headers,
                )
                assert call_res.status_code == 200
                assert "py_echo" in call_res.text

    asyncio.run(_run())


def test_oauth21_end_to_end_flow(isolated_env):
    public_base = isolated_env["public_base_url"]
    client_id = isolated_env["oauth_client_id"]
    client_secret = isolated_env["oauth_client_secret"]
    passcode = isolated_env["oauth_passcode"]
    runtime_dir: Path = isolated_env["runtime_dir"]

    code_verifier = secrets.token_urlsafe(48)
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    redirect_uri = "https://oauth-redirect.googleusercontent.com/r/test-app"
    state = "st_abc+123/=?&"

    async def _run():
        app = server.create_app()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
                # 1. Discovery endpoints (unauthenticated)
                prm = await client.get("/.well-known/oauth-protected-resource")
                assert prm.status_code == 200
                prm_json = prm.json()
                assert prm_json["resource"] == f"{public_base}/mcp"
                assert prm_json["authorization_servers"] == [public_base]

                asm = await client.get("/.well-known/oauth-authorization-server")
                assert asm.status_code == 200
                asm_json = asm.json()
                assert asm_json["issuer"] == public_base
                assert asm_json["authorization_endpoint"] == f"{public_base}/oauth/authorize"
                assert asm_json["token_endpoint"] == f"{public_base}/oauth/token"
                assert asm_json["revocation_endpoint"] == f"{public_base}/oauth/revoke"
                assert asm_json["response_types_supported"] == ["code"]
                assert asm_json["grant_types_supported"] == ["authorization_code", "refresh_token"]
                assert asm_json["code_challenge_methods_supported"] == ["S256"]
                assert set(asm_json["token_endpoint_auth_methods_supported"]) == {
                    "client_secret_post",
                    "client_secret_basic",
                }

                # 2. Disallowed redirect_uri rejected
                bad_redir = await client.get(
                    "/oauth/authorize",
                    params={
                        "client_id": client_id,
                        "redirect_uri": "https://evil.example.com/steal",
                        "response_type": "code",
                        "code_challenge": code_challenge,
                        "code_challenge_method": "S256",
                    },
                )
                assert bad_redir.status_code == 400

                # 3. GET /oauth/authorize renders HTML confirmation page without X-Frame-Options
                auth_get = await client.get(
                    "/oauth/authorize",
                    params={
                        "client_id": client_id,
                        "redirect_uri": redirect_uri,
                        "response_type": "code",
                        "code_challenge": code_challenge,
                        "code_challenge_method": "S256",
                        "state": state,
                    },
                )
                assert auth_get.status_code == 200
                assert "x-frame-options" not in {k.lower() for k in auth_get.headers.keys()}
                assert "确认授权" in auth_get.text

                # 4. Wrong passcode rejected with 403
                bad_pass = await client.post(
                    "/oauth/authorize",
                    data={
                        "client_id": client_id,
                        "redirect_uri": redirect_uri,
                        "response_type": "code",
                        "code_challenge": code_challenge,
                        "code_challenge_method": "S256",
                        "state": state,
                        "passcode": "wrong-passcode",
                    },
                )
                assert bad_pass.status_code == 403

                # 5. Correct passcode -> 302 redirect preserving exact state
                ok_authz = await client.post(
                    "/oauth/authorize",
                    data={
                        "client_id": client_id,
                        "redirect_uri": redirect_uri,
                        "response_type": "code",
                        "code_challenge": code_challenge,
                        "code_challenge_method": "S256",
                        "state": state,
                        "passcode": passcode,
                    },
                    follow_redirects=False,
                )
                assert ok_authz.status_code == 302
                location = ok_authz.headers["location"]
                assert location.startswith(redirect_uri)
                query = parse_qs(urlsplit(location).query, keep_blank_values=True)
                assert query["state"] == [state]
                auth_code = query["code"][0]

                # 6. Exchange code -> access_token + refresh_token (client_secret_post)
                tok_res = await client.post(
                    "/oauth/token",
                    data={
                        "grant_type": "authorization_code",
                        "code": auth_code,
                        "redirect_uri": redirect_uri,
                        "code_verifier": code_verifier,
                        "client_id": client_id,
                        "client_secret": client_secret,
                    },
                )
                assert tok_res.status_code == 200
                assert tok_res.headers["content-type"].startswith("application/json")
                tok_json = tok_res.json()
                assert tok_json["token_type"] == "Bearer"
                assert tok_json["expires_in"] > 0
                access_token = tok_json["access_token"]
                refresh_token = tok_json["refresh_token"]
                assert access_token and refresh_token

                # Persisted to .runtime/oauth_tokens.json
                assert (runtime_dir / "oauth_tokens.json").exists()

                # 7. Use OAuth access_token to call /mcp
                mcp_headers = {
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {access_token}",
                }
                mcp_init = await client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "gemini-oauth", "version": "1.0"},
                        },
                    },
                    headers=mcp_headers,
                )
                assert mcp_init.status_code == 200
                assert "local-orchestrator-mcp" in mcp_init.text

                # 8. Refresh token using client_secret_basic
                basic_b64 = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
                ref_res = await client.post(
                    "/oauth/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                    },
                    headers={"Authorization": f"Basic {basic_b64}"},
                )
                assert ref_res.status_code == 200
                ref_json = ref_res.json()
                new_access_token = ref_json["access_token"]
                new_refresh_token = ref_json["refresh_token"]
                assert new_access_token != access_token
                assert ref_json["token_type"] == "Bearer"

                # Verify new access_token works on /mcp
                mcp_init_2 = await client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "gemini-oauth", "version": "1.0"},
                        },
                    },
                    headers={**mcp_headers, "Authorization": f"Bearer {new_access_token}"},
                )
                assert mcp_init_2.status_code == 200

                # 9. Revoke token -> 200, then /mcp returns 401
                rev_res = await client.post(
                    "/oauth/revoke",
                    data={"token": new_refresh_token},
                    headers={"Authorization": f"Basic {basic_b64}"},
                )
                assert rev_res.status_code == 200

                after_revoke = await client.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "gemini-oauth", "version": "1.0"},
                        },
                    },
                    headers={**mcp_headers, "Authorization": f"Bearer {new_access_token}"},
                )
                assert after_revoke.status_code == 401

    asyncio.run(_run())


def test_tool_annotations_explicit_booleans() -> None:
    """Every MCP tool must declare all four standard ToolAnnotations hints as explicit booleans."""
    expected = {
        "get_capabilities": (True, False, True, False),
        "fs_list": (True, False, True, False),
        "fs_read": (True, False, True, False),
        "get_task_status": (True, False, True, False),
        "fs_write": (False, True, True, False),
        "fs_patch": (False, True, False, False),
        "dispatch_worker": (False, True, False, True),
        "cancel_task": (False, True, True, False),
    }

    async def _run() -> None:
        tools = await server.mcp.list_tools()
        by_name = {t.name: t for t in tools}
        assert set(by_name.keys()) == set(expected.keys())
        for name, (ro, dest, idem, open_world) in expected.items():
            ann = by_name[name].annotations
            assert ann is not None, f"{name} missing annotations"
            dumped = ann.model_dump(by_alias=True)
            for field, exp_val in (
                ("readOnlyHint", ro),
                ("destructiveHint", dest),
                ("idempotentHint", idem),
                ("openWorldHint", open_world),
            ):
                actual = dumped.get(field)
                assert type(actual) is bool, f"{name}.{field} must be bool, got {actual!r}"
                assert actual is exp_val, f"{name}.{field} expected {exp_val}, got {actual}"

    asyncio.run(_run())
