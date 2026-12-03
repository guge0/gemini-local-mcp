@echo off
chcp 65001 >nul
title Local Orchestrator MCP
cd /d "%~dp0"
echo [INFO] Launching Local Orchestrator MCP...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_server.ps1"
if errorlevel 1 (
    echo.
    echo [ERROR] Local Orchestrator MCP exited with error code %errorlevel%.
    pause
)
