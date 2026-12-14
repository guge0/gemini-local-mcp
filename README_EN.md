# gemini-local-mcp

[![M8ven Score](https://m8ven.ai/badge/mcp/guge0/gemini-local-mcp)](https://m8ven.ai/mcp/guge0/gemini-local-mcp?s=readme)

> [中文](README.md) | **English**
>
> Windows 10/11 · Python 3.11+ · FastMCP (Streamable HTTP) · OAuth 2.1 + PKCE · MIT License

Connect cloud **Gemini App (Custom Connected App)** securely to your local Windows machine: read and edit files inside whitelisted directories and dispatch local CLI workers asynchronously (Claude Code, Antigravity CLI `agy`, Codex, etc.).

**No custom domain or cloud server required**: pair free **Tailscale Funnel** with one-click `Start-MCP.bat` to get a permanent HTTPS endpoint in minutes.

```text
Cloud Gemini App -> Tailscale Funnel (Free Fixed HTTPS) -> Local FastMCP (127.0.0.1:8765) -> Whitelisted Roots / Local CLI Workers
```

---

## Key Features

- **Agent-Ready Setup**: Share this repository URL with your local coding agent (Claude Code / Cursor / Antigravity) to automate environment setup, secret generation, Tailscale Funnel mapping, and health checks.
- **One-Click Windows Launch & Stop**: Double-click `Start-MCP.bat` to auto-create `.venv`, install dependencies, initialize configs, and clear stale port-holding processes (preventing 502 / port conflicts). Double-click `Stop-MCP.bat` to shut down cleanly.
- **Zero-Cost Fixed HTTPS**: Uses **Tailscale Funnel** out of the box for a permanent `https://<device>.<tailnet>.ts.net` URL with automatic TLS certificates.
- **Full OAuth 2.1 + Dual Auth**: Built-in RFC 9728 / RFC 8414 discovery endpoints, PKCE `S256`, `refresh_token`, local passcode confirmation page, and `/oauth/revoke`, plus static Bearer Token support and `.runtime/audit.log` auditing.
- **Strict Directory Whitelist**: All filesystem tools (`fs_list` / `fs_read` / `fs_write` / `fs_patch`) and worker `cwd` paths are validated via `Path.resolve()` + `is_relative_to()`, blocking `..` traversal and escaping symlinks.
- **Hot Reload & Async Execution**: `config.json` and `workers.json` hot-reload on every call. `dispatch_worker` returns a `task_id` immediately (`shell=False`), persists logs under `.runtime/tasks/`, and sends a Windows desktop notification on completion.

---

## Option 1: Let Your Local AI Agent Deploy It (Recommended)

If you use **Claude Code / Cursor / Antigravity**, send this repository URL along with the prompt below:

> Clone `gemini-local-mcp`, read `README_EN.md`, and follow the **Agent Runbook** step-by-step to configure, start, and verify the MCP gateway on my machine. At the end, give me only the 4 values I need to paste into Gemini App.

### Agent Runbook

After cloning this repository, **guide the user in plain, non-technical language** through the following 7 steps:

1. **Inspect prerequisites, drives, and installed CLIs**:
   - Check Python 3.11+ (`py -3.12` or `python --version`) and `tailscale` (`tailscale status`).
   - List the user's actual local drives (e.g., `C:\`, `D:\`, `E:\`), common workspace folders, and installed local CLIs (`claude`, `agy`, `codex`, etc. in `PATH` or absolute paths).
   - If Tailscale is not signed in yet, ask the user to sign in on their desktop app first.
2. **Expose port `8765` via Tailscale Funnel**:
   ```powershell
   tailscale funnel --bg 8765
   tailscale funnel status
   ```
   - If the terminal says Funnel is not enabled yet and prints an enablement URL, **give that exact link to the user to click "Enable"**, then re-run the command and extract `https://<device>.<tailnet>.ts.net`.
3. **Discuss and confirm 3 choices with the user (do not preset answers or decide on their behalf)**:
   - **① Which folders or drives to allow (`allowed_roots`)**: Show the drives and common folders detected in Step 1, neutrally explain the scope difference between allowing specific folders vs. an entire drive (including `C:\`), and let the user decide which paths to include (noting that `config.json` hot-reloads immediately without restarting).
   - **② Local worker capabilities & permissions (`workers.json`)**: Neutrally explain the difference between file-edit-only flags (e.g., Claude Code's `--permission-mode acceptEdits` in the template, which blocks shell commands) and allowing test/shell execution (adjusting CLI flags or adding the optional `local_shell` PowerShell worker, noting clearly that `allowed_roots` only constrains the initial `cwd` and cannot restrict PowerShell commands from accessing other paths). Let the user decide what fits their workflow.
   - **③ Daily launch preference**: Explain the difference between manually double-clicking `Start-MCP.bat`, adding Desktop shortcuts (`Start-MCP` / `Stop-MCP`), and registering Windows login auto-start, then set up whichever the user prefers.
4. **Generate local config files** (never commit to Git):
   - Copy `config.example.json` to `config.json` and `workers.example.json` to `workers.json`.
   - Generate 32+ character random secrets for `auth_token`, `oauth_client_secret`, and `oauth_passcode`.
   - Set `public_base_url` to `https://<device>.<tailnet>.ts.net`, write the user's chosen `allowed_roots` (using double backslashes `\\` in JSON), and update `workers.json` with detected CLI paths and chosen permission level.
5. **Start and verify both local & public endpoints**:
   - Run `powershell -ExecutionPolicy Bypass -File .\start_server.ps1` (or have the user double-click `Start-MCP.bat`).
   - Verify both endpoints return `{"status": "ok", "service": "local-orchestrator-mcp"}`:
     - `http://127.0.0.1:8765/health`
     - `https://<device>.<tailnet>.ts.net/health`
   - Verify `https://<device>.<tailnet>.ts.net/.well-known/oauth-protected-resource` returns HTTP `200`.
6. **Set up shortcuts / auto-start if requested**:
   - Create Desktop shortcuts pointing to `Start-MCP.bat` and `Stop-MCP.bat`, and/or register the Windows Task Scheduler login task from the "Daily Usage & Auto-Start" section.
7. **Return the 4 connection values and simple user instructions**:
   - **MCP Server URL**: `https://<device>.<tailnet>.ts.net/mcp` (remind the user the `/mcp` suffix is required)
   - **OAuth Client ID**: `oauth_client_id` from `config.json`
   - **OAuth Client Secret**: `oauth_client_secret` from `config.json`
   - **Browser Confirmation Passcode**: `oauth_passcode` from `config.json` (remind the user to enter it only on the popup browser authorization page, **not** in Gemini's settings form)
   - Explicitly tell the user: open Gemini App -> **Settings -> Connected Apps -> Add Custom Connected App**; Gemini will ask for permission the first time each tool runs (just click Allow); if auto-start is not enabled, they need to double-click `Start-MCP.bat` again after rebooting or closing the terminal.

---

## Option 2: Manual 3-Step Setup (Tailscale Funnel)

> **Prerequisites**: Windows 10/11, Python 3.11+ (with Add to PATH), and a Tailscale account.

### Step 1: Get a Free Fixed HTTPS URL via Tailscale Funnel

1. Install Windows Tailscale and sign in to your Tailnet.
2. In Tailscale Admin Console -> **DNS**, enable **MagicDNS** and **HTTPS Certificates**, and allow Funnel in **Access Controls (ACL)** for your device.
3. Map local port `8765` in PowerShell:

```powershell
tailscale funnel --bg 8765
```

Note the output URL: `https://<your-device>.<your-tailnet>.ts.net`.

### Step 2: Configure `config.json` and Double-Click `Start-MCP.bat`

1. Copy the example templates (`config.json` and `workers.json` are git-ignored):

```powershell
Copy-Item config.example.json config.json
Copy-Item workers.example.json workers.json
```

2. Edit `config.json` with your Tailscale URL, strong random secrets, and `allowed_roots`:

```json
{
  "host": "127.0.0.1",
  "port": 8765,
  "auth_token": "replace-with-32plus-char-random-secret",
  "public_base_url": "https://<your-device>.<your-tailnet>.ts.net",
  "oauth_client_id": "gemini-local-mcp",
  "oauth_client_secret": "replace-with-strong-oauth-client-secret",
  "oauth_passcode": "replace-with-local-authorize-passcode",
  "allowed_roots": [
    "D:\\Workspace"
  ],
  "max_read_chars": 30000,
  "default_worker_timeout_sec": 600
}
```

> Generate a 40-char random secret in PowerShell:
> ```powershell
> -join ((48..57 + 65..90 + 97..122) | Get-Random -Count 40 | ForEach-Object {[char]$_})
> ```

3. Double-click **`Start-MCP.bat`** (and **`Stop-MCP.bat`** whenever you want to stop it). Verify connectivity in a new PowerShell window:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health
Invoke-RestMethod https://<your-device>.<your-tailnet>.ts.net/health
```

### Step 3: Add the MCP Server in Cloud Gemini App

1. **Open the Custom Connected App menu**
   Open Gemini App (Desktop or Web) -> **Settings** -> **Connected Apps** -> click **Add Custom Connected App** (`+ Custom`).
   > Exact menu labels may vary slightly across Gemini App updates; look for the custom MCP connector option under Connected Apps.

2. **Fill in the connection form**
   - **Name**: Any friendly name, e.g. `Local Orchestrator MCP`.
   - **MCP Server URL**: `https://<your-device>.<your-tailnet>.ts.net/mcp` (**must end with `/mcp`**).
   - **Authentication**: Choose **OAuth**, then fill in the client credentials:
     - **Client ID**: `oauth_client_id` from `config.json` (default `gemini-local-mcp`).
     - **Client Secret**: `oauth_client_secret` from `config.json`.
     - *Note: Do **not** enter `auth_token` or `oauth_passcode` in this form.*

3. **Approve in the browser popup**
   After saving/connecting, your browser opens your local `/oauth/authorize` confirmation page:
   - Enter **`oauth_passcode`** from `config.json` and click approve.
   - Once redirected back to Gemini, tokens are persisted in `.runtime/oauth_tokens.json` so normal gateway restarts will not require re-authorizing.

4. **Verify in a new chat & tool approval prompts**
   - Start a new Gemini chat and ask: `Call get_capabilities to show my local workspace and available workers.`
   - **First-time permission prompts**: Gemini App prompts for confirmation the first time each tool (`fs_read`, `fs_write`, `dispatch_worker`, etc.) is used. Click **Allow** or **Always Allow** as needed. Writing executable scripts like `.bat` files may still trigger a client-side confirmation prompt—this is normal client security behavior, not an MCP misconfiguration.

---

## Daily Usage & Auto-Start (Important)

Knowing how the two components behave prevents most `HTTP 502` errors:

- **Tailscale Funnel (Public URL)**: Running `tailscale funnel --bg 8765` persists the rule. As long as Tailscale starts with Windows, your public HTTPS URL stays active without re-running commands.
- **Local MCP Gateway (`Start-MCP.bat`)**: **Only runs while its terminal window stays open.** If you close the window or reboot Windows, local port `8765` stops listening and Gemini will return `HTTP 502`.

Choose whichever workflow fits you best:

### Workflow A: Start on Demand (Safest for Occasional Use)

- Double-click **`Start-MCP.bat`** before using Gemini with your local files.
- Once it prints `Launching local-orchestrator-mcp on port 8765...`, **minimize** the window (do not close it).
- When finished, double-click **`Stop-MCP.bat`** or close the window to disconnect immediately.

### Workflow B: Auto-Start Silently on Windows Login (Hands-Free)

To avoid manually launching `Start-MCP.bat` after every reboot, run this in PowerShell inside the repository folder to register a hidden login task (auto-restarts on failure and preserves your user `PATH` for `claude` / `agy`):

```powershell
$Action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PWD\start_server.ps1`"" `
  -WorkingDirectory "$PWD"
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "GeminiLocalMCP" -Action $Action -Trigger $Trigger -Settings $Settings -Force
```

To remove the auto-start task later:

```powershell
Unregister-ScheduledTask -TaskName "GeminiLocalMCP" -Confirm:$false
```

---

## Disk & Permission Settings Explained

Local access is controlled across **3 clear layers**. What to allow is entirely up to you (or something you can decide together with your local agent during setup):

### 1. Allowed Folders & Drives (`allowed_roots` in `config.json`)

Gemini's file tools can only read or edit files inside folders listed in `allowed_roots`. Everything else is blocked with `PermissionError`.

- **JSON path syntax**: Always use **double backslashes** (`\\`) for Windows paths in JSON:
  ```json
  "allowed_roots": [
    "D:\\Workspace",
    "E:\\",
    "C:\\Users\\YourName\\Desktop"
  ]
  ```
- **Choose your own scope**: You can list a single project folder, multiple folders, or entire drives (opening a system drive like `"C:\\"` grants access to all files on that drive—weigh this based on how you use it).
- **Hot reload**: Any change you save in `config.json` takes effect immediately—**no need to restart `Start-MCP.bat`**.

### 2. Local Worker Permissions (`workers.json`)

When Gemini dispatches local CLI tools via `dispatch_worker`, what they can do is controlled by the command flags in `workers.json`:

- **File edits only vs. command execution**: The template's Claude Code entries include `--permission-mode acceptEdits` (allows file edits, blocks shell commands). If you want workers to run tests or terminal commands, adjust the CLI flags or add the optional `local_shell` (PowerShell) entry shown in the Advanced section.
- **Hot reload**: Edits to `workers.json` take effect immediately without restarting (restart `Start-MCP.bat` only if you just installed a new CLI and updated your Windows `PATH`).

### 3. Built-in Guidance During Daily Chats

If you ask Gemini to touch a folder outside `allowed_roots` or use a CLI that isn't installed yet, the MCP server's built-in instructions prompt Gemini to **tell you in plain language exactly which path or setting to add in `config.json` / `workers.json`** so you can fix it on the spot.

---

## Secrets & Passcode Reference

| Field | Purpose | Where to Set |
| --- | --- | --- |
| `auth_token` | Static Bearer Token (`Authorization: Bearer <token>`) for scripts or non-OAuth clients | `config.json` (or `MCP_AUTH_TOKEN`); **not needed in Gemini OAuth UI**, still set a 32+ char secret |
| `oauth_client_id` | OAuth 2.1 Client ID (default `gemini-local-mcp`) | **Must match on both sides**: `config.json` + Gemini Connected App **Client ID** |
| `oauth_client_secret` | OAuth 2.1 Client Secret for `/oauth/token` | **Must match on both sides**: `config.json` (or `MCP_OAUTH_CLIENT_SECRET`) + Gemini Connected App **Client Secret** |
| `oauth_passcode` | Local browser confirmation passcode on `/oauth/authorize` | `config.json` (or `MCP_OAUTH_PASSCODE`); **do not put in Gemini settings** — type it in the browser prompt |

---

## Project Structure

```text
gemini-local-mcp/
├── server.py               # FastMCP Streamable HTTP gateway + OAuth 2.1 / Bearer auth
├── worker_manager.py       # Whitelist path security, filesystem tools, async CLI workers
├── start_server.ps1        # Auto-venv, dependency install, config init, stale port cleanup
├── Start-MCP.bat           # One-click Windows launcher
├── Stop-MCP.bat            # One-click Windows stopper
├── config.example.json     # Sanitized gateway config template
├── workers.example.json    # Sanitized worker template (AI coding CLIs only by default)
├── requirements.txt        # Python dependencies
├── test_suite.py           # 8 end-to-end tests (security, fs, async workers, OAuth 2.1)
├── .gitignore              # Ignores .runtime/, .venv/, config.json, workers.json
├── LICENSE                 # MIT License
├── README.md               # Chinese documentation
└── README_EN.md            # English documentation
```

---

## MCP Tools Overview

| Tool | Description |
| --- | --- |
| `get_capabilities` | Hot-reload configs and return workers, CLI PATH availability, and `allowed_roots` |
| `fs_list` | List directory tree inside `allowed_roots` (ignores `.git`, `node_modules`, `__pycache__`, `.venv`) |
| `fs_read` | Read UTF-8 file by 1-based line range with `max_read_chars` cap |
| `fs_write` | Create or overwrite UTF-8 files inside `allowed_roots` (auto-creates parent folders) |
| `fs_patch` | Exact unique search-and-replace inside `allowed_roots` |
| `dispatch_worker` | Asynchronously launch a local CLI worker and return `task_id` immediately |
| `get_task_status` | Poll task status, duration, exit code, and trailing log output (`tail_chars`) |
| `cancel_task` | Terminate a running worker process tree cleanly |

---

## Advanced Configuration & Security

### 1. Custom CLI Workers (`workers.json`)

`workers.json` hot-reloads on every call without restarting the server. By default, `workers.example.json` includes only AI coding CLIs (`claude_fast`, `claude_reasoning`, `agy_cli`):

- `command` must be an **argument array** (never a shell string); `{prompt}` is substituted and executed with `shell=False`.
- If a CLI like `agy` is not on `PATH`, set `command[0]` to its absolute path (e.g. `C:\\Users\\<YourUsername>\\AppData\\Local\\agy\\bin\\agy.exe`).
- Sensitive fields can be overridden via `MCP_AUTH_TOKEN`, `MCP_OAUTH_CLIENT_SECRET`, and `MCP_OAUTH_PASSCODE`.

### 2. Optional `local_shell` (PowerShell Worker)

Removed from the default template for safety. If you need direct PowerShell execution on your own machine, add this entry to your local `workers.json`:

```json
{
  "id": "local_shell",
  "display_name": "Windows PowerShell",
  "description": "Run local PowerShell commands or scripts inside allowed_roots",
  "strengths": ["Shell commands", "Test scripts", "Process diagnostics"],
  "cost_tier": "low",
  "command": ["powershell", "-NoProfile", "-NonInteractive", "-Command", "{prompt}"],
  "env": {}
}
```

> **Security Warning: Enabling `local_shell` grants trusted callers direct PowerShell execution on your machine. `allowed_roots` only constrains the initial working directory (`cwd`) and cannot stop PowerShell commands (such as `cd`, absolute paths, or system calls) from accessing resources outside `allowed_roots`. Intended strictly for personal local use — do not enable unless needed.**

### 3. Run Automated Tests

```powershell
.\.venv\Scripts\pytest.exe test_suite.py -v
```

---

## Troubleshooting

- **External requests return `HTTP 502`**: Confirm `Start-MCP.bat` is running and `tailscale funnel status` is active. If a stale process holds port `8765`, re-run `Start-MCP.bat` to auto-clean and restart.
- **CLI shows `available: false` in `get_capabilities()`**: Ensure the CLI is on your user `PATH`, then restart `Start-MCP.bat` to refresh environment variables (or use an absolute path in `workers.json`).
- **Multiline prompts truncated by Windows `.CMD` wrappers**: Wrapper scripts like `claude.CMD` can truncate arguments at the first newline. Write long instructions to a local `.md` file via `fs_write`, then pass a single-line prompt telling the worker to read that file.

---

## Alternative: Cloudflare Named Tunnel

If you already manage a custom domain on Cloudflare DNS (e.g. `https://mcp.yourdomain.com`), you can use `cloudflared` instead of Tailscale Funnel:

1. Install and authenticate: `winget install --id Cloudflare.cloudflared -e`, then run `cloudflared tunnel login`, `cloudflared tunnel create local-mcp`, and `cloudflared tunnel route dns local-mcp mcp.yourdomain.com`.
2. Point `mcp.yourdomain.com` to `http://127.0.0.1:8765` in `C:\Users\<YourUsername>\.cloudflared\config.yml` and run `cloudflared tunnel run local-mcp`.
3. Update `public_base_url` in `config.json` and the Gemini App MCP Server URL accordingly.
