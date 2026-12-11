@echo off
setlocal
if not exist "%~dp0.venv\Scripts\dictator-app.exe" (
    echo Run uv sync --locked --extra all --python 3.12 in this folder first.
    pause
    exit /b 1
)
start "" /D "%~dp0." "%~dp0.venv\Scripts\dictator-app.exe"
