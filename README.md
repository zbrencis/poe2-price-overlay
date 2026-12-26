# PoE 2 Price Overlay v2

Overlay híbrido, ligero y **100% pasivo** (sin lectura de memoria del juego, compatible con los ToS de GGG) para **Path of Exile 2** en Windows que muestra el **precio estimado directamente sobre cada ítem** en **Ritual Favours**, **Inventario**, **Stash Normal (12×12)** y **Stash Quad (24×24)**.

## Novedades de v2.1

- **Auto-actualizador en 1 clic dentro de la app**: comprueba automáticamente si hay una nueva versión en GitHub Releases, muestra un botón **"Actualizar ahora (1 clic)"** con barra de progreso, instala en silencio y reinicia el overlay actualizado sin volver a entrar al navegador.
- **Instalador nativo de Windows (`PoE2PriceOverlay-Setup.exe`)** sin requerir permisos de administrador, con icono personalizado, acceso directo en el Escritorio, inicio automático opcional y desinstalador limpio (compilado automáticamente en GitHub Releases).
- **Auto-detección de paneles abiertos**: detecta automáticamente si Ritual, Inventario o Stash están abiertos y omite ventanas cerradas.
- **Auto-reescaneo al rerollear Ritual Favours**: mientras el overlay está visible, detecta el cambio de ítems tras pulsar *Reroll* y actualiza los precios automáticamente.
- **Alerta de Jackpot `≥ 1 Divine` + marca `★ TOP`**: alerta sonora y banner dorado cuando aparece un ítem de 1 Divine o más, y destaca el mejor pick de cada ventana.
- **Lectura automática de tamaños de stack (`×20`, `×10`...)**: multiplica automáticamente el valor de monedas/runas/omens apilados en el escaneo visual (sin depender de Tesseract).
- **Soporte completo para cliente de PoE 2 en Español e Inglés (`F8`)**: reconoce `Rareza`, `Tamaño de pila`, `Nivel de objeto`, `Tributo` (calculando `ex / 1k Tributo`) y mods en español.
- **Búsqueda en vivo en el Trade oficial de PoE 2 para ítems Raros (`F8`)**: consulta `pathofexile.com/api/trade2` con los mods del ítem y prepara un enlace directo con los filtros ya aplicados.
- **Soporte Stash Normal (`12×12`) y Stash Quad (`24×24`)** con valor total por pestaña.
- **Historial de sesión (Loot Tracker)**: registra tus escaneos, calcula tu ritmo en `Ex/h`, muestra el mejor drop y permite exportar a CSV.

## Instalación rápida en Windows 11 (compatible con Smart App Control — recomendado)

Si Windows 11 tiene activado **Control inteligente de aplicaciones (Smart App Control)**, los `.exe` nuevos sin certificado de firma comercial son bloqueados con `Error 4551`. Este instalador usa el **Python oficial firmado por Python Software Foundation**, crea los accesos directos con icono y mantiene el **auto-actualizador en 1 clic** sin tocar tu seguridad de Windows.

Abre **PowerShell** y pega este comando:

```powershell
irm https://raw.githubusercontent.com/zbrencis/poe2-price-overlay/main/install_windows.ps1 | iex
```

## Instalación con Setup.exe (si Smart App Control está desactivado)

1. Descarga **`PoE2PriceOverlay-Setup-v2.1.0.exe`** desde la pestaña **Releases** de este repositorio.
2. Ejecuta el instalador (instala en `%LOCALAPPDATA%\PoE2PriceOverlay` sin exigir permisos de administrador).
3. Configura **Path of Exile 2** en modo **Ventana sin bordes** (*Windowed Fullscreen*).

## Atajos por defecto

| Tecla | Acción |
|---|---|
| `F7` | Escanear paneles abiertos (Ritual / Inventario / Stash) y mostrar precios sobre cada ítem |
| `F8` | Chequear el ítem bajo el cursor (`Ctrl+C`) — ideal para Raros (con Trade2 en vivo), stacks exactos y ratio `ex / 1k Tributo` |
| `ESC` | Ocultar todas las etiquetas del overlay |

## Compilar desde código fuente en Windows

```bat
:: Ejecutar directamente con Python
run.bat

:: Compilar solo el .exe portable (PyInstaller)
build_exe.bat

:: Compilar .exe + instalador Setup.exe (requiere Inno Setup 6)
build_installer.bat
```

## Modo prueba sin juego (CLI)

```bash
PYTHONPATH=src python -m poe2_overlay --test-image captura.png --out preview.png --min-exalted 0.5
```
