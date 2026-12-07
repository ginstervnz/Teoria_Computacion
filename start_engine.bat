@echo off
cd /d "%~dp0"
title Unified Formal Workflow Engine Launcher

echo [*] Checking Docker status...
docker info >nul 2>&1
if %errorlevel% neq 0 (
    echo [!] Docker Desktop is not running. Please start Docker Desktop and try again.
    pause
    exit /b 1
)

echo [*] Building and starting MySQL + Streamlit containers...
docker compose up -d --build
if %errorlevel% neq 0 (
    echo.
    echo [!] Failed to start containers.
    echo [!] Verify that ports 3307 (MySQL) and 8501 (Streamlit) are not already in use,
    echo     or check container logs with "docker compose logs".
    pause
    exit /b 1
)

echo [*] Waiting for Streamlit UI on http://localhost:8501 ...
timeout /t 5 /nobreak >nul
start "" "http://localhost:8501"
echo [+] Engine is running. Run "docker compose down" to stop containers.
