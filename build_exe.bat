@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creando entorno virtual...
    python -m venv .venv
    .venv\Scripts\pip install --upgrade pip
    .venv\Scripts\pip install -r requirements.txt
)

echo Empaquetando PoE2PriceOverlay.exe con PyInstaller...
.venv\Scripts\pyinstaller --noconfirm --clean poe2_overlay.spec

if errorlevel 1 (
    echo ERROR al generar el ejecutable.
    pause
    exit /b 1
)

echo.
echo Listo! Ejecutable generado en: dist\PoE2PriceOverlay\PoE2PriceOverlay.exe
pause
