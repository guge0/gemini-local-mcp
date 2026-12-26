"""Core configuration, path security, filesystem tools, and async CLI worker manager."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
IGNORED_DIR_NAMES = frozenset({".git", "node_modules", "__pycache__", ".venv"})
TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
DEFAULT_TOKEN_PLACEHOLDER = "请替换为32位以上高强度随机密钥"

_STATE_LOCK = threading.Lock()
_AUDIT_LOCK = threading.Lock()
_ACTIVE_TASKS: dict[str, dict[str, Any]] = {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_config_path() -> Path:
    override = os.environ.get("MCP_CONFIG_PATH")
    if override:
        return Path(override).expanduser().resolve()
    local_cfg = BASE_DIR / "config.json"
    if local_cfg.exists():
        return local_cfg
    return BASE_DIR / "config.example.json"


def get_workers_path() -> Path:
    override = os.environ.get("MCP_WORKERS_PATH")
    if override:
        return Path(override).expanduser().resolve()
    local_workers = BASE_DIR / "workers.json"
    if local_workers.exists():
        return local_workers
    return BASE_DIR / "workers.example.json"


def get_runtime_dir() -> Path:
    override = os.environ.get("MCP_RUNTIME_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return BASE_DIR / ".runtime"


def get_tasks_dir() -> Path:
    tasks_dir = get_runtime_dir() / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    return tasks_dir


def load_config() -> dict[str, Any]:
    """Hot-load gateway configuration from config.json (or config.example.json)."""
    cfg_path = get_config_path()
    data: dict[str, Any] = {}
    if cfg_path.exists():
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))

    env_token = os.environ.get("MCP_AUTH_TOKEN")
    auth_token = env_token if env_token else str(data.get("auth_token", ""))

    return {
        "config_path": str(cfg_path),
        "host": str(data.get("host", "127.0.0.1")),
        "port": int(data.get("port", 8765)),
        "auth_token": auth_token,
        "allowed_roots": [str(p) for p in data.get("allowed_roots", [])],
        "max_read_chars": max(100, int(data.get("max_read_chars", 30000))),
        "default_worker_timeout_sec": max(1, int(data.get("default_worker_timeout_sec", 600))),
    }


def load_workers() -> dict[str, dict[str, Any]]:
    """Hot-load worker definitions from workers.json (or workers.example.json)."""
    workers_path = get_workers_path()
    if not workers_path.exists():
        raise FileNotFoundError(f"Workers configuration not found: {workers_path}")

    raw = json.loads(workers_path.read_text(encoding="utf-8-sig"))
    workers_list = raw.get("workers", [])
    if not isinstance(workers_list, list):
        raise ValueError("workers.json must contain a 'workers' array.")

    result: dict[str, dict[str, Any]] = {}
    for entry in workers_list:
        worker_id = str(entry.get("id", "")).strip()
        if not worker_id:
            continue
        cmd = entry.get("command")
        if not isinstance(cmd, list) or not cmd:
            raise ValueError(f"Worker '{worker_id}' must define a non-empty 'command' list.")
        result[worker_id] = {
            "id": worker_id,
            "display_name": str(entry.get("display_name", worker_id)),
            "description": str(entry.get("description", "")),
            "strengths": [str(s) for s in entry.get("strengths", [])],
            "cost_tier": str(entry.get("cost_tier", "medium")),
            "command": [str(arg) for arg in cmd],
            "env": {str(k): str(v) for k, v in dict(entry.get("env") or {}).items()},
        }
    return result


def validate_startup_config() -> list[str]:
    """Validate startup config and return non-fatal warning messages."""
    cfg = load_config()
    warnings: list[str] = []

    token = cfg["auth_token"]
    if not token or token == DEFAULT_TOKEN_PLACEHOLDER or token == "请替换为高强度随机密钥":
        warnings.append(
            "auth_token is unset or still using the default placeholder. "
            "Set a strong random secret in config.json or MCP_AUTH_TOKEN before exposing via tunnel."
        )

    if not cfg["allowed_roots"]:
        warnings.append("allowed_roots is empty; all file and worker operations will be denied.")
    else:
        for root in cfg["allowed_roots"]:
            resolved = Path(root).expanduser().resolve()
            if not resolved.exists():
                warnings.append(f"Configured allowed_root does not exist: {resolved}")
            elif not resolved.is_dir():
                warnings.append(f"Configured allowed_root is not a directory: {resolved}")

    return warnings


def write_audit_log(tool_name: str, target: str, status: str, detail: str = "") -> None:
    """Append a structured audit record to .runtime/audit.log."""
    try:
        runtime_dir = get_runtime_dir()
        runtime_dir.mkdir(parents=True, exist_ok=True)
        audit_path = runtime_dir / "audit.log"
        record = {
            "timestamp": _utc_now_iso(),
            "tool": tool_name,
            "target": target,
            "status": status,
        }
        if detail:
            record["detail"] = detail[:500]
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with _AUDIT_LOCK:
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception:
        # Audit failures must never break primary tool execution.
        pass


def resolve_allowed_roots(cfg: dict[str, Any] | None = None) -> list[Path]:
    config = cfg if cfg is not None else load_config()
    roots = [Path(r).expanduser().resolve() for r in config.get("allowed_roots", []) if str(r).strip()]
    if not roots:
        raise PermissionError("No allowed_roots configured; access denied.")
    return roots


def validate_path(raw_path: str, cfg: dict[str, Any] | None = None) -> Path:
    """Resolve a path and enforce strict containment inside allowed_roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Path must be a non-empty string.")
    if "\x00" in raw_path:
        raise ValueError("Path contains invalid null byte.")

    roots = resolve_allowed_roots(cfg)
    candidate = Path(raw_path).expanduser()
    resolved = candidate.resolve()

    if not any(resolved.is_relative_to(root) for root in roots):
        allowed_str = ", ".join(str(r) for r in roots)
        raise PermissionError(
            f"Access denied: '{raw_path}' (resolved to '{resolved}') is outside allowed_roots [{allowed_str}]."
        )
    return resolved


def _resolve_executable(executable: str) -> str | None:
    candidate = Path(executable)
    if candidate.is_absolute() or os.sep in executable or "/" in executable:
        if candidate.is_file():
            return str(candidate.resolve())
        return None
    return shutil.which(executable)


def get_capabilities_info() -> dict[str, Any]:
    """Return hot-loaded workers, allowed_roots, and CLI availability in PATH."""
    cfg = load_config()
    workers = load_workers()

    roots_info = []
    for raw_root in cfg["allowed_roots"]:
        resolved = Path(raw_root).expanduser().resolve()
        roots_info.append({
            "path": str(resolved),
            "exists": resolved.exists() and resolved.is_dir(),
        })

    worker_items = []
    for w in workers.values():
        cmd_bin = w["command"][0]
        resolved_bin = _resolve_executable(cmd_bin)
        worker_items.append({
            "id": w["id"],
            "display_name": w["display_name"],
            "description": w["description"],
            "strengths": w["strengths"],
            "cost_tier": w["cost_tier"],
            "executable": cmd_bin,
            "available": resolved_bin is not None,
            "executable_path": resolved_bin,
        })

    return {
        "allowed_roots": roots_info,
        "max_read_chars": cfg["max_read_chars"],
        "default_worker_timeout_sec": cfg["default_worker_timeout_sec"],
        "workers": worker_items,
    }


def list_directory(path: str, max_depth: int = 2) -> dict[str, Any]:
    """List directory tree inside allowed_roots while ignoring noisy build/VCS folders."""
    if max_depth < 0 or max_depth > 10:
        raise ValueError("max_depth must be between 0 and 10.")

    cfg = load_config()
    roots = resolve_allowed_roots(cfg)
    target = validate_path(path, cfg)

    if not target.exists():
        raise FileNotFoundError(f"Directory does not exist: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {target}")

    entries: list[dict[str, Any]] = []
    max_entries = 1000
    truncated = False

    def _walk(current: Path, depth: int) -> None:
        nonlocal truncated
        if depth > max_depth or truncated:
            return
        try:
            children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return

        for child in children:
            if child.name in IGNORED_DIR_NAMES:
                continue
            if len(entries) >= max_entries:
                truncated = True
                return

            try:
                resolved_child = child.resolve()
                if not any(resolved_child.is_relative_to(r) for r in roots):
                    # Skip symlinks escaping allowed_roots
                    continue
            except OSError:
                continue

            rel_path = child.relative_to(target).as_posix()
            is_symlink = child.is_symlink()
            is_dir = child.is_dir()

            item: dict[str, Any] = {
                "path": rel_path,
                "type": "dir" if is_dir else "file",
            }
            if is_symlink:
                item["symlink"] = True
            if not is_dir:
                try:
                    item["size_bytes"] = child.stat().st_size
                except OSError:
                    item["size_bytes"] = None

            entries.append(item)
            if is_dir and not is_symlink and depth < max_depth:
                _walk(child, depth + 1)

    if max_depth >= 1:
        _walk(target, 1)

    return {
        "root": str(target),
        "max_depth": max_depth,
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


def read_file_range(path: str, start_line: int = 1, end_line: int = 200) -> dict[str, Any]:
    """Read UTF-8 text lines in [start_line, end_line] with max_read_chars protection."""
    if start_line < 1:
        raise ValueError("start_line must be >= 1.")
    if end_line < start_line:
        raise ValueError("end_line must be >= start_line.")

    cfg = load_config()
    target = validate_path(path, cfg)

    if not target.exists():
        raise FileNotFoundError(f"File does not exist: {target}")
    if not target.is_file():
        raise IsADirectoryError(f"Path is not a file: {target}")

    text = target.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    if total_lines == 0 or start_line > total_lines:
        return {
            "path": str(target),
            "total_lines": total_lines,
            "start_line": start_line,
            "end_line": min(end_line, total_lines),
            "truncated": False,
            "content": "",
        }

    actual_end = min(end_line, total_lines)
    numbered = [
        f"{lineno}: {lines[lineno - 1]}"
        for lineno in range(start_line, actual_end + 1)
    ]
    joined = "\n".join(numbered)

    max_chars = cfg["max_read_chars"]
    truncated = False
    if len(joined) > max_chars:
        joined = joined[:max_chars] + "\n... [truncated due to max_read_chars limit]"
        truncated = True

    return {
        "path": str(target),
        "total_lines": total_lines,
        "start_line": start_line,
        "end_line": actual_end,
        "truncated": truncated,
        "content": joined,
    }


def write_file_content(
    path: str,
    content: str,
    overwrite: bool = True,
    append: bool = False,
) -> dict[str, Any]:
    """Write or append UTF-8 text content inside allowed_roots, creating parent directories if needed."""
    cfg = load_config()
    target = validate_path(path, cfg)

    existed = target.exists()
    if existed:
        if target.is_dir():
            raise IsADirectoryError(f"Target path is an existing directory: {target}")
        if not append and not overwrite:
            raise FileExistsError(f"File already exists and overwrite=False: {target}")

    target.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = content.encode("utf-8")
    if append and existed:
        with target.open("ab") as fh:
            fh.write(raw_bytes)
    else:
        target.write_bytes(raw_bytes)

    return {
        "path": str(target),
        "bytes_written": len(raw_bytes),
        "overwritten": existed and not append,
        "appended": append and existed,
    }


def patch_file_content(path: str, old_text: str, new_text: str) -> dict[str, Any]:
    """Replace an exact unique substring in a UTF-8 file inside allowed_roots."""
    if not old_text:
        raise ValueError("old_text must be non-empty.")

    cfg = load_config()
    target = validate_path(path, cfg)

    if not target.exists():
        raise FileNotFoundError(f"File does not exist: {target}")
    if not target.is_file():
        raise IsADirectoryError(f"Path is not a file: {target}")

    original = target.read_text(encoding="utf-8")
    match_count = original.count(old_text)
    if match_count == 0:
        raise ValueError("old_text not found in file; patch aborted.")
    if match_count > 1:
        raise ValueError(
            f"old_text matched {match_count} times (must match uniquely); provide more surrounding context."
        )

    updated = original.replace(old_text, new_text, 1)
    raw_bytes = updated.encode("utf-8")
    target.write_bytes(raw_bytes)

    return {
        "path": str(target),
        "bytes_written": len(raw_bytes),
        "replacements": 1,
    }


def _task_json_path(task_id: str) -> Path:
    if not TASK_ID_PATTERN.match(task_id):
        raise ValueError(f"Invalid task_id format: '{task_id}'")
    return get_tasks_dir() / f"{task_id}.json"


def _write_task_state(task_id: str, state: dict[str, Any]) -> None:
    json_path = _task_json_path(task_id)
    tmp_path = json_path.with_suffix(".json.tmp")
    payload = json.dumps(state, ensure_ascii=False, indent=2)
    with _STATE_LOCK:
        tmp_path.write_text(payload, encoding="utf-8")
        tmp_path.replace(json_path)


def _read_task_state(task_id: str) -> dict[str, Any]:
    json_path = _task_json_path(task_id)
    if not json_path.exists():
        raise FileNotFoundError(f"Task not found: {task_id}")
    with _STATE_LOCK:
        return json.loads(json_path.read_text(encoding="utf-8"))


def _kill_process_tree(pid: int) -> None:
    """Terminate a process and all its descendants (Windows-safe)."""
    if pid <= 0:
        return
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=creationflags,
        )
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def send_windows_toast(title: str, message: str) -> None:
    """Best-effort Windows desktop toast notification; fails silently on error."""
    if os.environ.get("MCP_DISABLE_TOAST") == "1" or os.name != "nt":
        return
    try:
        ps_script = (
            "$ErrorActionPreference = 'Stop'; "
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
            "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
            "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$nodes = $template.GetElementsByTagName('text'); "
            "$nodes.Item(0).AppendChild($template.CreateTextNode($env:MCP_TOAST_TITLE)) | Out-Null; "
            "$nodes.Item(1).AppendChild($template.CreateTextNode($env:MCP_TOAST_MSG)) | Out-Null; "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
            "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('LocalOrchestratorMCP'); "
            "$notifier.Show($toast);"
        )
        env = os.environ.copy()
        env["MCP_TOAST_TITLE"] = title[:120]
        env["MCP_TOAST_MSG"] = message[:240]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
            shell=False,
            env=env,
            capture_output=True,
            timeout=5,
            check=False,
            creationflags=creationflags,
        )
    except Exception:
        pass


def _monitor_worker_process(
    task_id: str,
    worker_id: str,
    proc: subprocess.Popen[bytes],
    log_handle: Any,
    log_path: Path,
    timeout_sec: int,
    start_monotonic: float,
    base_state: dict[str, Any],
) -> None:
    status = "failed"
    exit_code: int | None = None
    error_msg: str | None = None

    try:
        try:
            exit_code = proc.wait(timeout=timeout_sec)
            with _STATE_LOCK:
                cancelled = bool(_ACTIVE_TASKS.get(task_id, {}).get("cancel_requested", False))
            if cancelled:
                status = "cancelled"
                error_msg = "Cancelled by user."
            elif exit_code == 0:
                status = "completed"
            else:
                status = "failed"
        except subprocess.TimeoutExpired:
            with _STATE_LOCK:
                cancelled = bool(_ACTIVE_TASKS.get(task_id, {}).get("cancel_requested", False))
            _kill_process_tree(proc.pid)
            try:
                exit_code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                exit_code = -1
            status = "cancelled" if cancelled else "timeout"
            if status == "timeout":
                error_msg = f"Worker exceeded timeout of {timeout_sec}s."
    except Exception as exc:
        status = "failed"
        error_msg = str(exc)
    finally:
        try:
            log_handle.flush()
            log_handle.close()
        except Exception:
            pass

        with _STATE_LOCK:
            _ACTIVE_TASKS.pop(task_id, None)

        duration_sec = round(time.monotonic() - start_monotonic, 3)
        final_state = dict(base_state)
        final_state.update({
            "status": status,
            "exit_code": exit_code,
            "finished_at": _utc_now_iso(),
            "duration_sec": duration_sec,
            "log_file": str(log_path),
            "error": error_msg,
        })
        _write_task_state(task_id, final_state)
        write_audit_log("worker_finish", f"{worker_id}:{task_id}", status, error_msg or "")

        if status in ("completed", "failed", "timeout"):
            send_windows_toast(
                f"Worker {status}: {worker_id}",
                f"task_id={task_id} | duration={duration_sec}s | exit_code={exit_code}",
            )


def dispatch_worker_task(
    worker_id: str,
    workdir: str,
    task_prompt: str,
    timeout_sec: int | None = None,
) -> dict[str, Any]:
    """Validate worker & workdir, launch CLI asynchronously (shell=False), and return task_id."""
    if not task_prompt or not task_prompt.strip():
        raise ValueError("task_prompt must be non-empty.")

    cfg = load_config()
    workers = load_workers()
    if worker_id not in workers:
        available = ", ".join(workers.keys())
        raise ValueError(f"Unknown worker_id '{worker_id}'. Available workers: [{available}]")

    resolved_workdir = validate_path(workdir, cfg)
    if not resolved_workdir.exists() or not resolved_workdir.is_dir():
        raise NotADirectoryError(f"workdir does not exist or is not a directory: {resolved_workdir}")

    worker = workers[worker_id]
    effective_timeout = int(timeout_sec) if timeout_sec is not None else cfg["default_worker_timeout_sec"]
    if effective_timeout < 1:
        raise ValueError("timeout_sec must be >= 1.")

    cmd_args = [arg.replace("{prompt}", task_prompt) for arg in worker["command"]]
    resolved_exe = _resolve_executable(cmd_args[0])
    if not resolved_exe:
        raise FileNotFoundError(
            f"Executable '{cmd_args[0]}' for worker '{worker_id}' was not found in system PATH."
        )
    cmd_args[0] = resolved_exe

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.update(worker.get("env", {}))

    task_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    tasks_dir = get_tasks_dir()
    log_path = tasks_dir / f"{task_id}.log"
    log_handle = log_path.open("wb")

    popen_kwargs: dict[str, Any] = {
        "cwd": str(resolved_workdir),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": log_handle,
        "stderr": subprocess.STDOUT,
        "shell": False,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd_args, **popen_kwargs)
    except Exception:
        log_handle.close()
        raise

    start_mono = time.monotonic()
    initial_state = {
        "task_id": task_id,
        "worker_id": worker_id,
        "workdir": str(resolved_workdir),
        "status": "running",
        "pid": proc.pid,
        "timeout_sec": effective_timeout,
        "started_at": _utc_now_iso(),
        "finished_at": None,
        "duration_sec": None,
        "exit_code": None,
        "log_file": str(log_path),
        "error": None,
    }

    with _STATE_LOCK:
        _ACTIVE_TASKS[task_id] = {
            "proc": proc,
            "start_monotonic": start_mono,
            "cancel_requested": False,
        }
    _write_task_state(task_id, initial_state)

    thread = threading.Thread(
        target=_monitor_worker_process,
        args=(task_id, worker_id, proc, log_handle, log_path, effective_timeout, start_mono, initial_state),
        name=f"worker-{task_id}",
        daemon=True,
    )
    thread.start()

    return {
        "task_id": task_id,
        "worker_id": worker_id,
        "workdir": str(resolved_workdir),
        "status": "running",
        "pid": proc.pid,
        "log_file": str(log_path),
    }


def get_task_status_info(task_id: str, tail_chars: int = 4000) -> dict[str, Any]:
    """Read persisted task state and the last tail_chars of UTF-8 stdout/stderr log."""
    if tail_chars < 0:
        raise ValueError("tail_chars must be >= 0.")

    state = _read_task_state(task_id)
    with _STATE_LOCK:
        active = _ACTIVE_TASKS.get(task_id)
        if active and state["status"] == "running":
            state["duration_sec"] = round(time.monotonic() - active["start_monotonic"], 3)

    log_tail = ""
    log_path = Path(state["log_file"])
    if log_path.exists() and tail_chars > 0:
        raw_text = log_path.read_text(encoding="utf-8", errors="replace")
        log_tail = raw_text[-tail_chars:] if len(raw_text) > tail_chars else raw_text

    return {
        "task_id": state["task_id"],
        "worker_id": state["worker_id"],
        "workdir": state["workdir"],
        "status": state["status"],
        "pid": state["pid"],
        "started_at": state["started_at"],
        "finished_at": state["finished_at"],
        "duration_sec": state["duration_sec"],
        "exit_code": state["exit_code"],
        "log_file": state["log_file"],
        "error": state.get("error"),
        "output_tail": log_tail,
    }


def cancel_worker_task(task_id: str) -> dict[str, Any]:
    """Terminate a running worker process tree and update its persisted status."""
    state = _read_task_state(task_id)

    with _STATE_LOCK:
        active = _ACTIVE_TASKS.get(task_id)
        if not active:
            return {
                "task_id": task_id,
                "status": state["status"],
                "cancelled": False,
                "message": f"Task is not running (current status: {state['status']}).",
            }
        active["cancel_requested"] = True
        proc: subprocess.Popen[bytes] = active["proc"]
        start_mono = float(active["start_monotonic"])

    _kill_process_tree(proc.pid)
    try:
        exit_code = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        exit_code = -1

    # Ensure state reflects cancellation promptly even before monitor thread finishes cleanup.
    duration_sec = round(time.monotonic() - start_mono, 3)
    state.update({
        "status": "cancelled",
        "exit_code": exit_code,
        "finished_at": state.get("finished_at") or _utc_now_iso(),
        "duration_sec": duration_sec,
        "error": "Cancelled by user.",
    })
    _write_task_state(task_id, state)

    return {
        "task_id": task_id,
        "status": "cancelled",
        "cancelled": True,
        "exit_code": exit_code,
        "duration_sec": duration_sec,
    }
