# Instalador Windows 11 compatible con Smart App Control (usa Python oficial firmado, sin .exe sin firmar)
# Uso en PowerShell:
#   irm https://raw.githubusercontent.com/zbrencis/poe2-price-overlay/main/install_windows.ps1 | iex

$ErrorActionPreference = "Stop"

$AppName = "PoE 2 Price Overlay"
$Repo = "zbrencis/poe2-price-overlay"
$InstallDir = Join-Path $env:LOCALAPPDATA "PoE2PriceOverlay"
$LibsDir = Join-Path $InstallDir "libs"

Write-Host ""
Write-Host "=== Instalando $AppName (compatible con Smart App Control) ===" -ForegroundColor Yellow

function Find-SignedPython {
    # 1. Try py launcher
    $pyCmd = Get-Command py -ErrorAction SilentlyContinue
    if ($pyCmd) {
        try {
            $exe = & py -3 -c "import sys; print(sys.executable)" 2>$null
            if ($exe -and (Test-Path $exe)) { return $exe.Trim() }
        } catch {}
    }
    # 2. Try python on PATH (skip WindowsApps stub)
    foreach ($cand in (Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($cand.Source -and ($cand.Source -notlike "*WindowsApps*") -and (Test-Path $cand.Source)) {
            return $cand.Source
        }
    }
    # 3. Common user install paths
    $patterns = @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "C:\Program Files\Python3*\python.exe"
    )
    foreach ($pat in $patterns) {
        $found = Get-Item $pat -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}

$PythonExe = Find-SignedPython
if (-not $PythonExe) {
    Write-Host "[1/4] Instalando Python 3.12 oficial (firmado por Python Software Foundation)..." -ForegroundColor Cyan
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) {
        throw "No se encontro Python ni winget. Instala Python 3.12 desde https://www.python.org/downloads/ y vuelve a ejecutar este comando."
    }
    & winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
    Start-Sleep -Seconds 2
    $PythonExe = Find-SignedPython
    if (-not $PythonExe) {
        throw "Python se instalo pero no se encontro en esta sesion. Cierra PowerShell, abre uno nuevo y vuelve a ejecutar el comando."
    }
}

$PythonDir = Split-Path -Parent $PythonExe
$PythonWExe = Join-Path $PythonDir "pythonw.exe"
if (-not (Test-Path $PythonWExe)) { $PythonWExe = $PythonExe }
Write-Host "[1/4] Usando Python oficial firmado: $PythonExe" -ForegroundColor Green

Write-Host "[2/4] Descargando ultima version desde GitHub ($Repo)..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$ZipPath = Join-Path $env:TEMP "poe2_price_overlay_latest.zip"
$ExtractDir = Join-Path $env:TEMP "poe2_price_overlay_extract"
if (Test-Path $ExtractDir) { Remove-Item -Recurse -Force $ExtractDir }

Invoke-WebRequest -Uri "https://github.com/$Repo/archive/refs/heads/main.zip" -OutFile $ZipPath -UseBasicParsing
Expand-Archive -Path $ZipPath -DestinationPath $ExtractDir -Force
$SubDir = Get-ChildItem -Path $ExtractDir -Directory | Select-Object -First 1

foreach ($folder in @("src", "assets")) {
    $srcF = Join-Path $SubDir.FullName $folder
    $dstF = Join-Path $InstallDir $folder
    if (Test-Path $srcF) {
        if (Test-Path $dstF) { Remove-Item -Recurse -Force $dstF }
        Copy-Item -Recurse -Force $srcF $dstF
    }
}
foreach ($file in @("launcher.py", "requirements.txt", "README.md")) {
    $srcFile = Join-Path $SubDir.FullName $file
    if (Test-Path $srcFile) { Copy-Item -Force $srcFile (Join-Path $InstallDir $file) }
}
Remove-Item -Force $ZipPath -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force $ExtractDir -ErrorAction SilentlyContinue

Write-Host "[3/4] Instalando dependencias en $LibsDir (sin crear .exe sin firmar)..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $LibsDir | Out-Null
$RuntimeDeps = @(
    "PyQt6>=6.7.0",
    "opencv-python-headless>=4.10.0",
    "numpy>=1.26.0",
    "Pillow>=10.4.0",
    "requests>=2.32.0",
    "mss>=9.0.1",
    "pynput>=1.7.7",
    "pyperclip>=1.9.0"
)
& $PythonExe -m pip install --upgrade --quiet --target "$LibsDir" @RuntimeDeps

# Create clean no-console Python launcher (.pyw)
$StartPyw = Join-Path $InstallDir "start_overlay.pyw"
@"
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for p in (ROOT / "libs", ROOT / "src"):
    s = str(p)
    if s not in sys.path:
        sys.path.insert(0, s)

from poe2_overlay.main import main

if __name__ == "__main__":
    raise SystemExit(main())
"@ | Set-Content -Path $StartPyw -Encoding UTF8

Write-Host "[4/4] Creando accesos directos en Escritorio y Menu Inicio..." -ForegroundColor Cyan
$WshShell = New-Object -ComObject WScript.Shell
$IconFile = Join-Path $InstallDir "assets\icon.ico"

$DesktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "$AppName.lnk"
$sc1 = $WshShell.CreateShortcut($DesktopLnk)
$sc1.TargetPath = $PythonWExe
$sc1.Arguments = "`"$StartPyw`""
$sc1.WorkingDirectory = $InstallDir
if (Test-Path $IconFile) { $sc1.IconLocation = $IconFile }
$sc1.Save()

$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) $AppName
New-Item -ItemType Directory -Force -Path $StartMenuDir | Out-Null
$MenuLnk = Join-Path $StartMenuDir "$AppName.lnk"
$sc2 = $WshShell.CreateShortcut($MenuLnk)
$sc2.TargetPath = $PythonWExe
$sc2.Arguments = "`"$StartPyw`""
$sc2.WorkingDirectory = $InstallDir
if (Test-Path $IconFile) { $sc2.IconLocation = $IconFile }
$sc2.Save()

Write-Host ""
Write-Host "Instalacion completada! Abriendo $AppName..." -ForegroundColor Green
Start-Process -FilePath $PythonWExe -ArgumentList "`"$StartPyw`"" -WorkingDirectory $InstallDir
