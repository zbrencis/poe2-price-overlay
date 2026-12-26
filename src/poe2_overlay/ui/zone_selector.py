"""Fullscreen drag-to-select zone calibrator with live grid preview."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from ..models import ScanZone


class ZoneSelectorDialog(QWidget):
    """Fullscreen overlay letting the user drag a box over Ritual / Inventory / Stash."""

    zone_selected = pyqtSignal(object)  # emits ScanZone
    cancelled = pyqtSignal()

    def __init__(self, zone_name: str, cols: int = 12, rows: int = 10) -> None:
        super().__init__(None)
        self.zone_name = zone_name
        self.cols = cols
        self.rows = rows
        self._origin: QPoint | None = None
        self._current: QPoint | None = None

        self.setWindowTitle(f"Calibrar zona: {zone_name}")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())
        else:
            self.setGeometry(0, 0, 1920, 1080)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            self.close()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.pos()
            self._current = event.pos()
            self.update()
        elif event.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
            self.close()

    def mouseMoveEvent(self, event) -> None:
        if self._origin is not None:
            self._current = event.pos()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._origin is not None and self._current is not None:
            rect = QRect(self._origin, self._current).normalized()
            if rect.width() >= 60 and rect.height() >= 60:
                dpr = float(self.devicePixelRatioF()) or 1.0
                zone = ScanZone(
                    name=self.zone_name,
                    x=int(round((rect.x() + self.x()) * dpr)),
                    y=int(round((rect.y() + self.y()) * dpr)),
                    width=int(round(rect.width() * dpr)),
                    height=int(round(rect.height() * dpr)),
                    cols=self.cols,
                    rows=self.rows,
                    enabled=True,
                )
                self.zone_selected.emit(zone)
            else:
                self.cancelled.emit()
            self.close()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Dim backdrop
        painter.fillRect(self.rect(), QColor(6, 9, 15, 130))

        # Top instruction banner
        banner = QRect(int(self.width() * 0.2), 24, int(self.width() * 0.6), 46)
        painter.fillRect(banner, QColor(11, 15, 25, 235))
        painter.setPen(QPen(QColor("#C9A25B"), 1.5))
        painter.drawRect(banner)
        painter.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        painter.setPen(QColor("#F8FAFC"))
        painter.drawText(
            banner,
            Qt.AlignmentFlag.AlignCenter,
            f"Arrastra sobre la cuadrícula de {self.zone_name} ({self.cols}×{self.rows}) · ESC o Clic derecho para cancelar",
        )

        # Live selection rectangle with grid lines
        if self._origin is not None and self._current is not None:
            rect = QRect(self._origin, self._current).normalized()
            painter.fillRect(rect, QColor(201, 162, 91, 35))

            grid_pen = QPen(QColor(250, 204, 21, 130), 1.0)
            painter.setPen(grid_pen)
            if rect.width() > 20 and rect.height() > 20:
                cw = rect.width() / max(1, self.cols)
                ch = rect.height() / max(1, self.rows)
                for c in range(1, self.cols):
                    x = int(round(rect.x() + c * cw))
                    painter.drawLine(x, rect.top(), x, rect.bottom())
                for r in range(1, self.rows):
                    y = int(round(rect.y() + r * ch))
                    painter.drawLine(rect.left(), y, rect.right(), y)

            painter.setPen(QPen(QColor("#FBBF24"), 2.2))
            painter.drawRect(rect)

        painter.end()
