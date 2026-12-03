# gemini-local-mcp

> **中文** | [English](README_EN.md)
>
> Windows 10/11 · Python 3.11+ · FastMCP (Streamable HTTP) · OAuth 2.1 + PKCE · MIT License

让云端 **Gemini App（Custom Connected App）** 安全直连你的 Windows 电脑：在白名单目录内读写代码，并异步调度本地 CLI Worker（如 Claude Code、Antigravity CLI `agy`、Codex 等）。

**无需买域名、无需租服务器**：配合免费 **Tailscale Funnel** + 一键双击 `Start-MCP.bat`，几分钟即可跑通完整链路。

```text
云端 Gemini App -> Tailscale Funnel (免费固定 HTTPS) -> 本地 FastMCP (127.0.0.1:8765) -> 白名单目录 / 本地 CLI Worker
```

---

## 核心特性

- **Agent-Ready 开箱即配**：把本仓库地址直接发给你的本地编程 Agent（Claude Code / Cursor / Antigravity 等），即可按文档自动完成环境初始化、密钥生成、隧道映射与连通性自检。
- **一键双击启停**：提供 `Start-MCP.bat` 与 `Stop-MCP.bat`，首次启动自动创建 `.venv`、安装依赖、生成本地配置并自动清理端口残留进程（防止 502 / 端口冲突）。
- **零域名成本公网 HTTPS**：默认对接 **Tailscale Funnel**，免费获得固定 `https://<device>.<tailnet>.ts.net` 公网域名与自动 TLS 证书。
- **完整 OAuth 2.1 + 双模式鉴权**：内置 RFC 9728 / RFC 8414 发现端点、PKCE `S256`、`refresh_token`、本地口令确认页与 `/oauth/revoke`，同时兼容静态 Bearer Token，所有操作写入 `.runtime/audit.log`。
- **强目录白名单隔离**：所有文件工具（`fs_list` / `fs_read` / `fs_write` / `fs_patch`）与 Worker `cwd` 均经 `Path.resolve()` + `is_relative_to()` 校验，拦截 `..` 路径穿越与越界符号链接。
- **配置热加载 & 异步防超时**：`config.json` 与 `workers.json` 每次调用实时热加载；`dispatch_worker` 立即返回 `task_id` 后台执行（禁用 `shell=True`），完成后触发 Windows 桌面通知。

---

## 方式一：发给你的本地 AI Agent 自动部署（最省心）

如果你电脑上已经装了 **Claude Code / Cursor / Antigravity** 等本地 Agent，直接把下面这段话连同本仓库链接发给它即可：

> 请克隆并阅读 `gemini-local-mcp` 仓库的 `README.md`，严格按照其中的「Agent 自动部署清单」在我本机完成配置、启动与连通性自检，最后只给我一份可直接粘贴进 Gemini App 的 4 项连接信息。

### Agent 自动部署清单（Agent Runbook）

本地 Agent 收到仓库后，**面向普通用户用通俗语言交互**，按以下 7 步顺序执行即可帮用户安全连上 Gemini：

1. **检查前置环境与本机磁盘**：
   - 检查 Python 3.11+（`py -3.12` 或 `python --version`）与 `tailscale`（`tailscale status`）。
   - 检测本机实际有哪些可用盘符（如 `C:\`、`D:\`、`E:\`）和常见工作目录，以及已安装的本地 CLI（`claude`、`agy`、`codex` 等是否在 `PATH` 或本地路径）。
   - 若用户尚未登录 Tailscale，先用一句话引导用户在电脑端登录。
2. **开启 Tailscale Funnel 映射 `8765` 端口**：
   ```powershell
   tailscale funnel --bg 8765
   tailscale funnel status
   ```
   - 如果终端提示 Funnel 尚未开启并给出一个网页链接，**直接把链接发给用户点击“Enable”开启**，开启后再重跑一次上述命令，从中提取公网 HTTPS 域名 `https://<device>.<tailnet>.ts.net`。
3. **主动用选择题向用户确认 3 项权限与偏好（不要替用户默认放开高危权限）**：
   - **① 开放哪些磁盘/文件夹（`allowed_roots`）**：列出第 1 步查到的本机盘符，建议用户**优先只选工作文件夹**（例如 `D:\Workspace` 或桌面），明确提醒**非必要不要直接开放整个 `C:\`**，并告知用户以后随时可以改 `config.json` 增删，改完立刻生效无需重启。
   - **② 本地 Worker 权限级别（`workers.json`）**：用大白话向用户解释并确认：
     - *保守模式（默认推荐）*：Claude Code 使用 `--permission-mode acceptEdits`，只允许改写代码/文档，**不会**自动执行系统命令；
     - *增强模式（按需开启）*：是否需要让 Agent 具备跑测试/执行终端命令的能力（如调整 CLI 权限参数，或额外启用 `local_shell` PowerShell Worker，启用前必须口头告知：`allowed_roots` 无法限制 PowerShell 内部命令越界）。
   - **③ 日常启动方式**：询问用户是否顺手在桌面创建 `Start-MCP` / `Stop-MCP` 快捷方式，或直接注册为 Windows 登录自动后台启动（免去每次重启电脑后手动点开）。
4. **生成本地配置文件**（禁止提交到 Git）：
   - 复制 `config.example.json` 为 `config.json`，复制 `workers.example.json` 为 `workers.json`。
   - 为 `auth_token`、`oauth_client_secret`、`oauth_passcode` 各自生成 32 位以上高强度随机字符串。
   - 将 `public_base_url` 设为第 2 步获取的 `https://<device>.<tailnet>.ts.net`，按用户第 3 步的选择写入 `allowed_roots`（JSON 路径注意双反斜杠）并按实测 CLI 路径更新 `workers.json`。
5. **启动服务并做双端健康检查**：
   - 运行 `powershell -ExecutionPolicy Bypass -File .\start_server.ps1`（或提示用户双击 `Start-MCP.bat`）。
   - 验证以下两个接口均返回 `{"status": "ok", "service": "local-orchestrator-mcp"}`：
     - `http://127.0.0.1:8765/health`
     - `https://<device>.<tailnet>.ts.net/health`
   - 验证 `https://<device>.<tailnet>.ts.net/.well-known/oauth-protected-resource` 返回 `200`。
6. **按用户选择落盘快捷方式 / 开机自启**：
   - 若用户需要桌面快捷方式，指向项目内的 `Start-MCP.bat` 与 `Stop-MCP.bat`；若需要开机自启，按本文档「日常使用与开机自启」注册 Windows 任务计划程序。
7. **向用户输出 4 项连接信息与极简接入指引**：
   - **MCP 服务器 URL**：`https://<device>.<tailnet>.ts.net/mcp`（提醒用户末尾必须带 `/mcp`）
   - **OAuth Client ID**：`config.json` 中的 `oauth_client_id`
   - **OAuth Client Secret**：`config.json` 中的 `oauth_client_secret`
   - **浏览器弹窗确认口令**：`config.json` 中的 `oauth_passcode`（提醒用户仅在跳转后的授权网页中输入，**不要**填在 Gemini 设置表单里）
   - 明确告知用户：入口在 Gemini App **设置 -> Connected Apps（已关联的应用）-> `+ 自定义`**；首次在对话里调用工具时 Gemini 会弹窗要求确认，点允许即可；如未配开机自启，以后重启电脑或关闭窗口后需重新双击 `Start-MCP.bat`。

---

## 方式二：手动三步极速上手（Tailscale Funnel）

> **前置环境**：Windows 10/11、Python 3.11+（安装时勾选 Add to PATH）、Tailscale 账号。

### 第一步：用 Tailscale Funnel 获取免费固定 HTTPS 域名

1. 下载安装 Windows 版 Tailscale 并登录你的 Tailnet。
2. 打开 Tailscale Admin Console -> **DNS** 开启 **MagicDNS** 与 **HTTPS Certificates**，并在 **Access Controls (ACL)** 中为当前设备启用 Funnel 权限。
3. 在 PowerShell 中映射本地 `8765` 端口：

```powershell
tailscale funnel --bg 8765
```

命令会输出你的免费固定公网域名，形如 `https://<your-device>.<your-tailnet>.ts.net`。

### 第二步：填写 `config.json` 并双击 `Start-MCP.bat`

1. 复制模板为本地配置（`config.json` 与 `workers.json` 均已加入 `.gitignore`，不会误提交）：

```powershell
Copy-Item config.example.json config.json
Copy-Item workers.example.json workers.json
```

2. 编辑 `config.json`，填入你的 Tailscale Funnel 域名、强随机密钥与允许访问的工作目录 `allowed_roots`：

```json
{
  "host": "127.0.0.1",
  "port": 8765,
  "auth_token": "请替换为32位以上高强度随机密钥",
  "public_base_url": "https://<your-device>.<your-tailnet>.ts.net",
  "oauth_client_id": "gemini-local-mcp",
  "oauth_client_secret": "请替换为高强度OAuth客户端密钥",
  "oauth_passcode": "请替换为本地授权确认口令",
  "allowed_roots": [
    "D:\\Workspace"
  ],
  "max_read_chars": 30000,
  "default_worker_timeout_sec": 600
}
```

> 在 PowerShell 中快速生成 40 位随机密钥：
> ```powershell
> -join ((48..57 + 65..90 + 97..122) | Get-Random -Count 40 | ForEach-Object {[char]$_})
> ```

3. 直接双击 **`Start-MCP.bat`** 启动服务（需要关闭时双击 **`Stop-MCP.bat`**）。首次启动会自动建 `.venv`、装依赖并清理旧端口进程。新开 PowerShell 验证连通性：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health
Invoke-RestMethod https://<your-device>.<your-tailnet>.ts.net/health
```

返回 `{"status": "ok", "service": "local-orchestrator-mcp"}` 即表示就绪。

### 第三步：在云端 Gemini App 中添加 MCP（逐项对照）

1. **找到自定义连接器入口**
   打开 Gemini App（桌面端或网页端）-> 左下角 **设置（Settings）** -> **Connected Apps（已关联的应用 / 应用）** -> 点击 **`+ 自定义`（Add Custom Connected App / 添加自定义 MCP）**。
   > 不同版本客户端的菜单文案可能略有差异，认准「Connected Apps / 已关联的应用」里的自定义 MCP 入口即可。

2. **逐格填写连接表单**
   - **名称（Name）**：自定义一个好记的名字，例如 `Local Orchestrator MCP`。
   - **MCP 服务器 URL（Server URL）**：填写 `https://<your-device>.<your-tailnet>.ts.net/mcp`（**注意末尾必须带 `/mcp`**，不要漏掉，也不要多加斜杠）。
   - **认证方式（Authentication）**：选择 **OAuth**，展开客户端凭据输入框：
     - **Client ID**：填入 `config.json` 中的 `oauth_client_id`（默认 `gemini-local-mcp`）。
     - **Client Secret**：填入 `config.json` 中的 `oauth_client_secret`。
     - *注意：`auth_token` 和 `oauth_passcode` 都**不要**填在这个表单里。*

3. **完成浏览器弹窗授权**
   点击保存/连接后，系统会自动打开浏览器跳转到你本机的 `/oauth/authorize` 确认页：
   - 在输入框中填入 `config.json` 里的 **`oauth_passcode`**，点击 **确认授权**。
   - 页面自动跳转回 Gemini 并显示“已连接”即完成。授权令牌会持久化保存在本地 `.runtime/oauth_tokens.json`，后续正常重启网关无需反复重新授权。

4. **首次对话验证与权限弹窗提示**
   - 在 Gemini 新建一个对话，发一句：`调用 get_capabilities 查看本地目录和可用 Worker`。
   - **关于首次确认弹窗**：出于安全保护，Gemini 客户端在你第一次调用每个新工具（读文件、写文件、派发任务等）时，会弹出授权提示框。按需点击 **允许** 或 **始终允许** 即可；写入 `.bat` 等可执行脚本时，客户端可能会额外强制二次确认，这属于客户端侧正常安全机制，并非 MCP 配置故障。

---

## 日常使用与开机自启（必看）

理解两个后台组件的生命周期，可以避免 90% 的 `HTTP 502` 报错：

- **Tailscale Funnel（公网入口）**：执行过 `tailscale funnel --bg 8765` 后规则会持久化保存；只要 Windows 里的 Tailscale 随开机自启，公网域名就一直在线，无需重复敲命令。
- **本地 MCP 网关（`Start-MCP.bat`）**：**仅在命令行黑框运行期间在线**。如果你关闭了窗口或重启了电脑，本地 `8765` 端口就会停止监听，此时在 Gemini 里调用工具会立刻报 `HTTP 502`。

按你的使用习惯二选一即可：

### 习惯 A：随用随开（最安全，推荐轻度用户）

- 每次准备让 Gemini 操作本机前，双击 **`Start-MCP.bat`**。
- 看到 `Launching local-orchestrator-mcp on port 8765...` 后，把窗口**最小化**（不要点右上角关闭）。
- 用完想断开本地连接时，双击 **`Stop-MCP.bat`** 或直接关闭窗口即可。

### 习惯 B：Windows 开机自动后台运行（免去每次手动点）

如果你每天都要用，不想每次重启电脑都手动双击 `Start-MCP.bat`，可以在项目目录内打开 PowerShell，运行下面这段命令注册为**当前用户登录时自动后台启动**（无黑框弹窗、异常退出自动重启，且完整保留用户 `PATH` 中的 `claude` / `agy`）：

```powershell
$Action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PWD\start_server.ps1`"" `
  -WorkingDirectory "$PWD"
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "GeminiLocalMCP" -Action $Action -Trigger $Trigger -Settings $Settings -Force
```

以后想取消开机自启，在 PowerShell 中执行一行即可移除：

```powershell
Unregister-ScheduledTask -TaskName "GeminiLocalMCP" -Confirm:$false
```

---

## 磁盘目录与权限设置速查（新手必读）

很多用户最关心“**Gemini 到底能碰我电脑上的哪些东西？怎么调权限？**”——这套网关把权限分成 **3 层**，全部由你本机的配置文件掌控：

### 1. 磁盘与目录白名单（`config.json` 里的 `allowed_roots`）

只有写进 `allowed_roots` 的文件夹或磁盘，Gemini 才能查看和读写；其余路径会被网关直接拒绝。

- **写法注意**：JSON 文件里的 Windows 反斜杠必须写**两个**（`\\`），否则会报格式错误：
  ```json
  "allowed_roots": [
    "D:\\Workspace",
    "E:\\",
    "C:\\Users\\你的用户名\\Desktop"
  ]
  ```
- **开放文件夹 vs 开放整个盘符**：
  - 优先建议**只开放你的工作文件夹**（如 `"D:\\Workspace"`）或非系统盘（如 `"E:\\"`）。
  - 如果你的电脑只有 C 盘，建议开放具体的项目文件夹或桌面，**非必要不要直接写 `"C:\\"`**（避免误读系统或隐私目录）。
- **改完立刻生效**：随时增删 `allowed_roots` 并保存 `config.json` 即可，**不需要重启 `Start-MCP.bat`**。

### 2. 本地 Worker 权限级别（`workers.json`）

当你让云端 Gemini 通过 `dispatch_worker` 调用本机编码工具时，权限由 `workers.json` 决定：

- **默认安全模式（推荐）**：模板里 Claude Code 默认带 `--permission-mode acceptEdits`——它**只能读取和修改允许目录里的代码/文档，所有终端命令都会被自动拦截**，不会擅自装软件或删系统文件。
- **需要跑测试/执行命令时**：如确需让 Agent 自动运行 `pytest` 或本地脚本，可以按需在 `workers.json` 中调整对应 CLI 的权限参数，或按文末进阶说明手动开启 `local_shell`（PowerShell）。
- **改完立刻生效**：修改 `workers.json` 同样热加载，无需重启网关（仅新安装 CLI 并修改系统 `PATH` 后需要重启一次 `Start-MCP.bat`）。

### 3. 日常报错时的自动引导

如果以后你在对话里让 Gemini 访问了白名单之外的文件夹，或者某个 CLI 尚未安装，网关已内置引导指令：**Gemini 会主动告诉你需要把哪个路径加进 `config.json` 或检查 `workers.json` 哪一项**，照着改完保存即可继续。

---

## 4 个密钥/口令字段对照表

| 字段名 | 用途说明 | 填在哪里 |
| --- | --- | --- |
| `auth_token` | 静态 Bearer Token（`Authorization: Bearer <token>`），用于脚本或不支持 OAuth 的客户端直接调用 | 仅填在 `config.json`（或环境变量 `MCP_AUTH_TOKEN`）；**使用 Gemini App OAuth 时无需填入 Gemini 界面**，建议设为 32 位以上随机密钥 |
| `oauth_client_id` | OAuth 2.1 客户端标识（默认 `gemini-local-mcp`） | **两边都要填且必须一致**：`config.json` + Gemini App 自定义连接器的 **Client ID** |
| `oauth_client_secret` | OAuth 2.1 客户端密钥（用于 `/oauth/token` 换取令牌） | **两边都要填且必须一致**：`config.json`（或环境变量 `MCP_OAUTH_CLIENT_SECRET`）+ Gemini App 自定义连接器的 **Client Secret** |
| `oauth_passcode` | 本地网页授权确认口令（防止第三方恶意触发授权） | 仅配置在 `config.json`（或环境变量 `MCP_OAUTH_PASSCODE`）；**不要填在 Gemini 设置页**，而是在连接跳转弹出的浏览器授权页中手动输入 |

---

## 项目结构

```text
gemini-local-mcp/
├── server.py               # FastMCP Streamable HTTP 网关 + OAuth 2.1 / Bearer 鉴权
├── worker_manager.py       # 目录白名单安全校验、文件工具与异步 CLI 调度器
├── start_server.ps1        # 自动建 .venv、装依赖、初始化配置与端口防冲突启动脚本
├── Start-MCP.bat           # Windows 双击一键启动
├── Stop-MCP.bat            # Windows 双击一键停止
├── config.example.json     # 脱敏网关配置模板
├── workers.example.json    # 脱敏 Worker 配置模板（默认仅含 AI 编码 CLI）
├── requirements.txt        # Python 依赖清单
├── test_suite.py           # 8 项端到端自动化测试（安全、文件、异步调度、OAuth 2.1）
├── .gitignore              # 排除 .runtime/、.venv/、config.json、workers.json
├── LICENSE                 # MIT License
├── README.md               # 中文文档
└── README_EN.md            # English documentation
```

---

## 提供的 MCP Tools 一览

| Tool | 用途 |
| --- | --- |
| `get_capabilities` | 热加载配置，返回 Worker 列表、CLI PATH 可用性及 `allowed_roots` |
| `fs_list` | 列出白名单目录树（自动忽略 `.git`、`node_modules`、`__pycache__`、`.venv`） |
| `fs_read` | 按行号读取 UTF-8 文件，受 `max_read_chars` 上限保护 |
| `fs_write` | 在白名单路径内创建或覆盖文件（自动创建父目录） |
| `fs_patch` | 唯一匹配精确局部替换，不唯一或未命中时安全报错 |
| `dispatch_worker` | 异步派发本地 CLI Worker，立即返回 `task_id` 与日志路径 |
| `get_task_status` | 查询任务状态、耗时、退出码及末尾日志摘要（`tail_chars`） |
| `cancel_task` | 安全终止运行中的任务（含 Windows 进程树清理） |

---

## 进阶配置与安全说明

### 1. 自定义本地 CLI Worker（热加载 `workers.json`）

`workers.json` 每次调用实时热加载，无需重启网关。默认模板 `workers.example.json` 出于安全默认原则仅保留了 AI 编码 CLI（`claude_fast`、`claude_reasoning`、`agy_cli`）：

- `command` 必须为**参数数组**（禁止 shell 拼接），网关将 `{prompt}` 替换为任务提示词并通过 `shell=False` 启动。
- 若 `agy` 等 CLI 未加入系统 `PATH`，可直接在 `command[0]` 填写本地绝对路径（如 `C:\\Users\\<YourUsername>\\AppData\\Local\\agy\\bin\\agy.exe`）。
- 敏感字段支持环境变量覆盖：`MCP_AUTH_TOKEN`、`MCP_OAUTH_CLIENT_SECRET`、`MCP_OAUTH_PASSCODE`。

### 2. 可选启用 `local_shell`（PowerShell Worker）

默认模板已移除 `local_shell`。如确需在个人电脑上直接运行 PowerShell 测试或排查脚本，可手动加入本地 `workers.json`：

```json
{
  "id": "local_shell",
  "display_name": "Windows PowerShell",
  "description": "在白名单目录内直接执行本地 PowerShell 命令或脚本",
  "strengths": ["终端命令执行", "脚本运行与测试", "环境与进程检查"],
  "cost_tier": "low",
  "command": ["powershell", "-NoProfile", "-NonInteractive", "-Command", "{prompt}"],
  "env": {}
}
```

> **安全风险提示：启用 `local_shell` 意味着授予受信任调用方在本机直接执行 PowerShell 命令的权限。`allowed_roots` 仅校验进程启动时的初始工作目录（`cwd`），无法限制 PowerShell 内部命令（如 `cd`、绝对路径读写、网络请求或系统调用）越界访问系统资源。本项目仅供个人本机自用，如非明确需要请勿启用。**

### 3. 运行自动化测试

```powershell
.\.venv\Scripts\pytest.exe test_suite.py -v
```

---

## 常见问题排查

- **外部调用返回 `HTTP 502`**：检查本地 `Start-MCP.bat` 窗口是否仍在运行，以及 `tailscale funnel status` 是否正常；若存在残留旧进程占用端口，直接重新双击 `Start-MCP.bat` 会自动清理并重启。
- **`get_capabilities()` 显示某个 CLI `available: false`**：说明该命令（如 `claude` 或 `agy`）不在当前用户的系统 `PATH` 中。安装并加入 `PATH` 后，**需关闭并重新双击 `Start-MCP.bat`** 刷新环境变量，或在 `workers.json` 中填写绝对路径。
- **Windows 下 `.CMD` 包装脚本换行截断**：通过 `claude.CMD` 等批处理包装器传递多行 `task_prompt` 时，`cmd.exe` 可能会在首个换行符处截断参数。建议将长任务说明先用 `fs_write` 写入本地 `.md` 文件，再给 `dispatch_worker` 传单行指令让 Worker 读取该文件执行。

---

## 可选替代方案：Cloudflare Named Tunnel

如果你已有托管在 Cloudflare 的独立域名并希望使用自定义域名（例如 `https://mcp.yourdomain.com`），也可使用 `cloudflared` 替代 Tailscale Funnel：

1. 安装并登录：`winget install --id Cloudflare.cloudflared -e`，依次执行 `cloudflared tunnel login`、`cloudflared tunnel create local-mcp` 与 `cloudflared tunnel route dns local-mcp mcp.yourdomain.com`。
2. 在 `C:\Users\<YourUsername>\.cloudflared\config.yml` 配置 `ingress` 将 `mcp.yourdomain.com` 指向 `http://127.0.0.1:8765`，运行 `cloudflared tunnel run local-mcp`。
3. 将 `config.json` 的 `public_base_url` 与 Gemini App 中的 MCP 服务器 URL 对应改为 `https://mcp.yourdomain.com` 与 `https://mcp.yourdomain.com/mcp`。
