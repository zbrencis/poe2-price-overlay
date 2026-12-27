"""Application entry point for PoE 2 Price Overlay (GUI + headless test mode)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

# Keep background CV/BLAS work lightweight so it never causes CPU spikes or game stutter
for _env_var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_env_var, "2")

from .config import OverlayConfig


def _run_headless_image_test(args: argparse.Namespace) -> int:
    import cv2

    from .models import format_price
    from .preview_renderer import render_overlay_on_image
    from .pricing import PricingClient
    from .scanner import GridItemScanner

    img_path = Path(args.test_image)
    if not img_path.exists():
        print(f"Error: no se encontró la imagen {img_path}", file=sys.stderr)
        return 1

    img = cv2.imread(str(img_path))
    if img is None:
        print(f"Error: no se pudo leer la imagen {img_path}", file=sys.stderr)
        return 1

    H, W = img.shape[:2]
    data_dir = Path(args.data_dir) if args.data_dir else None
    client = PricingClient(data_dir=data_dir)

    league = args.league
    if not league:
        leagues = client.fetch_leagues()
        league = leagues[0]

    catalog = client.load_catalog(
        league=league,
        source=args.source,
        force_refresh=args.refresh,
        progress_cb=print,
    )
    client.ensure_icons(catalog, min_exalted=0.0, progress_cb=print)
    scanner = GridItemScanner(catalog, min_catalog_exalted=0.0)

    zones = OverlayConfig.default_zones_for_resolution(W, H)
    refined_zones = []
    all_detections = []

    for z in zones:
        if not z.enabled:
            continue
        rz, dets = scanner.scan_zone(
            img,
            z,
            match_threshold=args.threshold,
            min_exalted=args.min_exalted,
            check_open=True,
            read_stacks=True,
            mark_best_pick=True,
        )
        refined_zones.append(rz)
        all_detections.extend(dets)
        print(f"\n=== {rz.name} ({len(dets)} ítems) ===")
        for d in dets:
            lbl, tier = format_price(d.total_exalted, d.total_divine, display_unit=args.unit)
            stack_txt = f" x{d.stack_size}" if d.stack_size > 1 else ""
            top_txt = " [TOP]" if d.is_best_pick else ""
            print(
                f"  [{d.col},{d.row} {d.grid_w}x{d.grid_h}] conf={d.confidence:.3f} "
                f"| {d.entry.name}{stack_txt} ({d.entry.category}) -> {lbl} ({d.total_exalted:.1f} ex){top_txt}"
            )

    if args.out:
        out_img = render_overlay_on_image(
            img,
            refined_zones,
            all_detections,
            display_unit=args.unit,
            show_item_names=True,
        )
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_path), out_img)
        print(f"\nVista previa guardada en: {out_path}")

    return 0


def _run_gui() -> int:
    try:
        import cv2

        cv2.setNumThreads(2)
    except Exception:
        pass

    from PyQt6.QtWidgets import QApplication

    from .screen_capture import get_primary_screen_size
    from .ui.control_panel import ControlPanelWindow

    app = QApplication(sys.argv)
    app.setApplicationName("PoE2 Price Overlay")
    app.setQuitOnLastWindowClosed(False)

    sw, sh = get_primary_screen_size()
    config = OverlayConfig.load(screen_w=sw, screen_h=sh)
    window = ControlPanelWindow(config)
    window.show()
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Path of Exile 2 Hybrid Price Overlay")
    parser.add_argument("--test-image", help="Modo prueba sin GUI: escanea una captura de PoE 2")
    parser.add_argument("--out", help="Ruta de salida PNG para la vista previa anotada")
    parser.add_argument("--league", default="", help="Liga de PoE 2 (por defecto: liga actual)")
    parser.add_argument("--source", default="poe.ninja", choices=["poe.ninja", "poe2scout"])
    parser.add_argument("--unit", default="auto", choices=["auto", "exalted", "divine"])
    parser.add_argument("--min-exalted", type=float, default=0.5, help="Precio mínimo en Exalted a mostrar")
    parser.add_argument("--threshold", type=float, default=0.68, help="Umbral de confianza visual (0-1)")
    parser.add_argument("--refresh", action="store_true", help="Forzar actualización de precios desde la API")
    parser.add_argument("--data-dir", default="", help="Carpeta personalizada de caché y configuración")
    parser.add_argument("--self-check", action="store_true", help="Verifica imports y sale con código 0")
    parser.add_argument("--debug", action="store_true", help="Activar logs detallados")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if args.self_check:
        from . import alerts, clipboard_parser, config, defer_tracker, expedition_scanner, grid_detector, hotkeys, models, pricing, scanner, screen_capture, session_tracker, stack_reader, trade_api, updater
        from .ui import control_panel, currency_icons, overlay_window, price_check_popup, zone_selector

        _ = (
            alerts,
            clipboard_parser,
            config,
            defer_tracker,
            expedition_scanner,
            grid_detector,
            hotkeys,
            models,
            pricing,
            scanner,
            screen_capture,
            session_tracker,
            stack_reader,
            trade_api,
            updater,
            control_panel,
            currency_icons,
            overlay_window,
            price_check_popup,
            zone_selector,
        )
        return 0

    if args.test_image:
        return _run_headless_image_test(args)
    return _run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
