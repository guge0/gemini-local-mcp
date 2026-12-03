<#
.SYNOPSIS
    One-click Windows launcher for local-orchestrator-mcp.
.DESCRIPTION
    Checks Python 3.11+, ensures .venv and required packages are installed,
    initializes config.json / workers.json from example templates if missing,
    cleans up stale processes occupying the configured port, and starts server.py.
#>

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$VenvDir = Join-Path $PSScriptRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

function Invoke-NativeQuiet {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @()
    )
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & $FilePath @ArgumentList 2>&1
        $code = $LASTEXITCODE
        return @{ ExitCode = $code; Output = ($output -join "`n") }
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Invoke-NativeStream {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @()
    )
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @ArgumentList
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Resolve-Python311Plus {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($ver in @("3.14", "3.13", "3.12", "3.11")) {
            $res = Invoke-NativeQuiet -FilePath "py" -ArgumentList @("-$ver", "-c", "import sys; print(sys.executable)")
            if ($res.ExitCode -eq 0 -and $res.Output.Trim()) {
                return $res.Output.Trim()
            }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $res = Invoke-NativeQuiet -FilePath "python" -ArgumentList @("-c", "import sys; print(int(sys.version_info >= (3, 11)))")
        if ($res.ExitCode -eq 0 -and $res.Output.Trim() -eq "1") {
            return (Get-Command python).Source
        }
    }
    throw "Python 3.11+ was not found. Please install Python 3.11 or newer."
}

if (-not (Test-Path $VenvPython)) {
    Write-Host "[INFO] Creating virtual environment in .venv..." -ForegroundColor Cyan
    $BasePython = Resolve-Python311Plus
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        $code = Invoke-NativeStream -FilePath "uv" -ArgumentList @("venv", "--python", $BasePython, $VenvDir)
    } else {
        $code = Invoke-NativeStream -FilePath $BasePython -ArgumentList @("-m", "venv", $VenvDir)
    }
    if ($code -ne 0) {
        throw "Failed to create virtual environment (exit code $code)."
    }
}

# Verify core dependencies
$depCheck = Invoke-NativeQuiet -FilePath $VenvPython -ArgumentList @("-c", "import fastmcp, uvicorn, httpx")
if ($depCheck.ExitCode -ne 0) {
    Write-Host "[INFO] Installing dependencies from requirements.txt..." -ForegroundColor Cyan
    $ReqPath = Join-Path $PSScriptRoot "requirements.txt"
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        $code = Invoke-NativeStream -FilePath "uv" -ArgumentList @("pip", "install", "--python", $VenvPython, "-r", $ReqPath)
    } else {
        $code = Invoke-NativeStream -FilePath $VenvPython -ArgumentList @("-m", "pip", "install", "-r", $ReqPath)
    }
    if ($code -ne 0) {
        throw "Failed to install dependencies from requirements.txt (exit code $code)."
    }
}

$ConfigFile = Join-Path $PSScriptRoot "config.json"
$ExampleConfig = Join-Path $PSScriptRoot "config.example.json"
if (-not (Test-Path $ConfigFile)) {
    Copy-Item $ExampleConfig $ConfigFile
    Write-Host "[WARN] Created config.json from config.example.json. Please update secrets and allowed_roots!" -ForegroundColor Yellow
}

$WorkersFile = Join-Path $PSScriptRoot "workers.json"
$ExampleWorkers = Join-Path $PSScriptRoot "workers.example.json"
if (-not (Test-Path $WorkersFile) -and (Test-Path $ExampleWorkers)) {
    Copy-Item $ExampleWorkers $WorkersFile
    Write-Host "[INFO] Created workers.json from workers.example.json." -ForegroundColor Cyan
}

$Port = 8765
try {
    $CfgObj = Get-Content $ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($CfgObj.port) { $Port = [int]$CfgObj.port }
    if (-not $env:MCP_AUTH_TOKEN) {
        if (-not $CfgObj.auth_token -or $CfgObj.auth_token -like "请替换*") {
            Write-Host "[WARN] auth_token in config.json is still a placeholder! Set a strong token before exposing externally." -ForegroundColor Yellow
        }
    }
} catch {}

# Clean up any stale process occupying the target port to prevent 502 / port conflict
try {
    $Listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($Listeners) {
        $Pids = $Listeners | Select-Object -ExpandProperty OwningProcess -Unique
        foreach ($ProcId in $Pids) {
            if ($ProcId -gt 0) {
                Write-Host "[WARN] Port $Port is occupied by PID $ProcId. Stopping stale process..." -ForegroundColor Yellow
                Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue
            }
        }
        Start-Sleep -Milliseconds 500
    }
} catch {}

Write-Host "[INFO] Launching local-orchestrator-mcp on port $Port..." -ForegroundColor Green
$exitCode = Invoke-NativeStream -FilePath $VenvPython -ArgumentList @((Join-Path $PSScriptRoot "server.py"))
exit $exitCode
