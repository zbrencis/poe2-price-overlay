@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creando entorno virtual de Python...
    python -m venv .venv
    if errorlevel 1 (
        echo ERROR: Instala Python 3.10+ y asegurate de marcar "Add Python to PATH".
        pause
        exit /b 1
    )
    echo Instalando dependencias...
    .venv\Scripts\pip install --upgrade pip
    .venv\Scripts\pip install -r requirements.txt
)

set PYTHONPATH=%~dp0src
start "" ".venv\Scripts\pythonw.exe" -m poe2_overlay
