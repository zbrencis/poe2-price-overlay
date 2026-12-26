@echo off
setlocal
cd /d "%~dp0"

echo [1/2] Compilando PoE2PriceOverlay.exe con PyInstaller...
call build_exe.bat
if errorlevel 1 exit /b 1

echo [2/2] Generando instalador de Windows con Inno Setup 6...
set "ISCC=iscc"
where iscc >nul 2>&1
if errorlevel 1 (
    if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" (
        set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
    ) else (
        echo ERROR: No se encontro Inno Setup 6. Instalalo desde https://jrsoftware.org/isinfo.php
        pause
        exit /b 1
    )
)

"%ISCC%" "installer\poe2_overlay.iss"
if errorlevel 1 (
    echo ERROR generando el instalador.
    pause
    exit /b 1
)

echo.
echo Listo! Instalador generado en: dist\installer\PoE2PriceOverlay-Setup-v2.0.0.exe
pause
