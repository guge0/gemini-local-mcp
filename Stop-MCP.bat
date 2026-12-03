@echo off
chcp 65001 >nul
title Stop Local Orchestrator MCP
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$port = 8765; $cfg = Join-Path (Get-Location) 'config.json'; if (Test-Path $cfg) { try { $j = Get-Content $cfg -Raw -Encoding UTF8 | ConvertFrom-Json; if ($j.port) { $port = [int]$j.port } } catch {} }; $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue; if (-not $conns) { Write-Host ('[INFO] Port ' + $port + ' is not in use.') -ForegroundColor Yellow } else { $pids = $conns | Select-Object -ExpandProperty OwningProcess -Unique; foreach ($p in $pids) { if ($p -gt 0) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue; Write-Host ('[OK] Stopped PID ' + $p + ' on port ' + $port + '.') -ForegroundColor Green } } }"
echo.
pause
