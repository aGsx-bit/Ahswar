from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image
from PyQt6.QtCore import QBuffer, QIODevice, QPointF, Qt
from PyQt6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    c = hex_color.lstrip("#")
    if len(c) != 6:
        return (102, 45, 145)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)

def _folder_path_qt(size: int) -> QPainterPath:
    u = size / 100.0
    r = 5.5 * u
    path = QPainterPath()
    path.moveTo(6.0 * u + r, 20.0 * u)
    path.lineTo(35.0 * u, 20.0 * u)
    path.quadTo(38.0 * u, 20.0 * u, 40.0 * u, 22.0 * u)
    path.lineTo(48.5 * u, 30.5 * u)
    path.quadTo(50.5 * u, 32.5 * u, 53.5 * u, 32.5 * u)
    path.lineTo(94.0 * u - r, 32.5 * u)
    path.quadTo(94.0 * u, 32.5 * u, 94.0 * u, 32.5 * u + r)
    path.lineTo(94.0 * u, 85.0 * u - r)
    path.quadTo(94.0 * u, 85.0 * u, 94.0 * u - r, 85.0 * u)
    path.lineTo(6.0 * u + r, 85.0 * u)
    path.quadTo(6.0 * u, 85.0 * u, 6.0 * u, 85.0 * u - r)
    path.lineTo(6.0 * u, 20.0 * u + r)
    path.quadTo(6.0 * u, 20.0 * u, 6.0 * u + r, 20.0 * u)
    path.closeSubpath()
    return path

def _bolt_path_qt(size: int) -> QPainterPath:
    u = size / 100.0
    pts = [
        (56.0, 39.0),
        (34.0, 60.5),
        (49.5, 60.5),
        (44.0, 79.0),
        (67.0, 56.5),
        (51.5, 56.5),
    ]
    path = QPainterPath()
    path.moveTo(pts[0][0] * u, pts[0][1] * u)
    for x, y in pts[1:]:
        path.lineTo(x * u, y * u)
    path.closeSubpath()
    return path

def _render_qimage(size: int, accent_hex: str) -> QImage:
    r, g, b = _hex_to_rgb(accent_hex)
    accent = QColor(r, g, b)
    top_col = accent.lighter(128)
    edge_col = accent.lighter(155)

    img = QImage(size, size, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    folder = _folder_path_qt(size)
    grad = QLinearGradient(QPointF(0.0, size * 0.2), QPointF(0.0, size * 0.85))
    grad.setColorAt(0.0, top_col)
    grad.setColorAt(1.0, accent)
    p.fillPath(folder, grad)

    p.setPen(QPen(edge_col, max(1.0, size * 0.032), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(folder)

    bolt = _bolt_path_qt(size)
    p.fillPath(bolt, QColor("#F3E8FF"))

    p.end()
    return img

def create_app_icon(accent_hex: str = "#662D91") -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128):
        pm = QPixmap.fromImage(_render_qimage(size, accent_hex))
        icon.addPixmap(pm)
    return icon

def _qimage_to_pil(qimg: QImage) -> Image.Image:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    qimg.save(buf, "PNG")
    raw = bytes(buf.data())
    buf.close()
    return Image.open(BytesIO(raw)).convert("RGBA")

def export_icon_assets(assets_dir: Path, accent_hex: str = "#662D91") -> tuple[Path, Path]:
    assets_dir.mkdir(parents=True, exist_ok=True)
    png_path = assets_dir / "ahswar.png"
    ico_path = assets_dir / "ahswar.ico"

    img_512 = _qimage_to_pil(_render_qimage(512, accent_hex))
    img_512.save(png_path, format="PNG")
    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [_qimage_to_pil(_render_qimage(s, accent_hex)) for s in ico_sizes]
    frames[-1].save(
        ico_path,
        format="ICO",
        append_images=frames[:-1],
    )
    return png_path, ico_path
