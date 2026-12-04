"""应用全局等比例缩放引擎：启动期原生 Qt 高分屏缩放 + 运行期字体/图标/组件实时无漂移缩放。"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sqlite3
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QLayout,
    QTableWidget,
    QWidget,
)
from qfluentwidgets import IconWidget

from stella_gacha.paths import get_app_paths, is_unc_or_device_path

UI_SCALE_PRESETS: tuple[float, ...] = (0.75, 0.85, 1.0, 1.15, 1.25, 1.5, 1.75, 2.0)
MIN_UI_SCALE = 0.75
MAX_UI_SCALE = 2.0
DEFAULT_UI_SCALE = 1.0

_SCALE_QSS_BEGIN = "/* STELLA_SCALE_BEGIN */"
_SCALE_QSS_END = "/* STELLA_SCALE_END */"
_SCALE_QSS_BLOCK_RE = re.compile(
    r"\s*/\* STELLA_SCALE_BEGIN \*/.*?/\* STELLA_SCALE_END \*/\s*",
    re.DOTALL,
)
_QSS_FONT_PX_RE = re.compile(r"(font-size\s*:\s*)(\d+(?:\.\d+)?)px")

_STARTUP_UI_SCALE: float = DEFAULT_UI_SCALE


def clamp_ui_scale(value: object) -> float:
    """将缩放比例安全收敛至 [0.75, 2.00] 并保留两位小数。"""
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_UI_SCALE
    if not math.isfinite(num):
        return DEFAULT_UI_SCALE
    return round(max(MIN_UI_SCALE, min(MAX_UI_SCALE, num)), 2)


def format_ui_scale_label(scale: float) -> str:
    """将缩放倍率格式化为百分比显示文案（如 1.25 -> '125%'）。"""
    return f"{round(clamp_ui_scale(scale) * 100)}%"


def get_startup_ui_scale() -> float:
    """返回本次进程启动时已由 Qt 原生应用的缩放基准。"""
    return _STARTUP_UI_SCALE


def read_persisted_ui_scale(db_path: Path | None = None) -> float:
    """在 QApplication 初始化前轻量只读 SQLite 获取已保存的全局缩放比例（安全编码 URI）。"""
    target = db_path if db_path is not None else get_app_paths().db_path
    if is_unc_or_device_path(target) or target.is_symlink() or not target.is_file():
        return DEFAULT_UI_SCALE
    try:
        ro_uri = f"{target.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(ro_uri, uri=True, timeout=1.0)
        try:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'ui_scale'"
            ).fetchone()
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, OSError):
        return DEFAULT_UI_SCALE
    if row is None:
        return DEFAULT_UI_SCALE
    try:
        parsed = json.loads(str(row[0]))
    except (json.JSONDecodeError, TypeError):
        return DEFAULT_UI_SCALE
    return clamp_ui_scale(parsed)


def configure_startup_qt_scale(db_path: Path | None = None) -> float:
    """在创建 QApplication 前配置 QT_SCALE_FACTOR，确保启动即享全向量原生高清等比缩放。"""
    global _STARTUP_UI_SCALE
    saved = read_persisted_ui_scale(db_path)
    _STARTUP_UI_SCALE = saved
    if abs(saved - 1.0) >= 0.005:
        os.environ["QT_SCALE_FACTOR"] = f"{saved:.2f}"
    else:
        os.environ.pop("QT_SCALE_FACTOR", None)
    return saved


def _strip_scale_qss_block(qss: str) -> str:
    return _SCALE_QSS_BLOCK_RE.sub("", qss).strip()


def _apply_font_scale(widget: QWidget, ratio: float) -> int:
    """按首次采集的基准字号等比例缩放控件字体，返回缩放后的像素字号。"""
    base_px = widget.property("_stella_base_font_px")
    base_pt = widget.property("_stella_base_font_pt")
    font = widget.font()

    if base_px is None and base_pt is None:
        px = font.pixelSize()
        if px > 0:
            base_px = int(px)
            widget.setProperty("_stella_base_font_px", base_px)
        else:
            pt = font.pointSizeF()
            base_pt = float(pt) if pt > 0 else 10.5
            widget.setProperty("_stella_base_font_pt", base_pt)

    if isinstance(base_px, int) and base_px > 0:
        scaled_px = max(8, round(base_px * ratio))
        font.setPixelSize(scaled_px)
        widget.setFont(font)
        return scaled_px

    pt_val = float(base_pt) if isinstance(base_pt, (int, float)) else 10.5
    scaled_pt = max(6.5, round(pt_val * ratio, 1))
    font.setPointSizeF(scaled_pt)
    widget.setFont(font)
    return max(8, round(scaled_pt * 1.33))


def _apply_qss_font_override(widget: QWidget, scaled_px: int, ratio: float) -> None:
    """对自带像素字号样式的 Fluent 控件与自定义标签同步缩放 QSS 字号，绝不破坏明暗主题。"""
    cur_qss = widget.styleSheet()
    clean_qss = _strip_scale_qss_block(cur_qss)

    # 1. 对于无 Fluent 复杂主题表、仅设了 font-size: NNpx 的轻量自定义标签，直接缩放字号
    if isinstance(widget, (QAbstractButton, QComboBox, QTableWidget)):
        if abs(ratio - 1.0) < 0.005:
            if cur_qss != clean_qss:
                widget.setStyleSheet(clean_qss)
            return
        block = f"\n{_SCALE_QSS_BEGIN}\nfont-size: {scaled_px}px;\n{_SCALE_QSS_END}"
        new_qss = f"{clean_qss}{block}" if clean_qss else block.strip()
        if new_qss != cur_qss:
            widget.setStyleSheet(new_qss)
        return

    if clean_qss and "font-size" in clean_qss and len(clean_qss) < 260:
        base_qss = widget.property("_stella_base_inline_qss")
        if not isinstance(base_qss, str):
            base_qss = clean_qss
            widget.setProperty("_stella_base_inline_qss", base_qss)
        scaled_qss = _QSS_FONT_PX_RE.sub(
            lambda m: f"{m.group(1)}{max(8, round(float(m.group(2)) * ratio))}px",
            base_qss,
        )
        if scaled_qss != cur_qss:
            widget.setStyleSheet(scaled_qss)


def _apply_icon_scale(widget: QWidget, ratio: float) -> None:
    """按首次采集的基准图标尺寸等比例缩放按钮、下拉框与独立图标控件。"""
    if isinstance(widget, (QAbstractButton, QComboBox)):
        base_size = widget.property("_stella_base_icon_size")
        if not isinstance(base_size, QSize):
            cur = widget.iconSize()
            if cur.width() > 0 and cur.height() > 0:
                base_size = QSize(cur.width(), cur.height())
                widget.setProperty("_stella_base_icon_size", base_size)
        if isinstance(base_size, QSize) and base_size.width() > 0:
            w = max(10, round(base_size.width() * ratio))
            h = max(10, round(base_size.height() * ratio))
            widget.setIconSize(QSize(w, h))
        return

    if isinstance(widget, IconWidget):
        base_wh = widget.property("_stella_base_fixed_icon")
        if not isinstance(base_wh, QSize):
            cur_w = widget.width() if widget.width() > 0 else 16
            cur_h = widget.height() if widget.height() > 0 else 16
            base_wh = QSize(cur_w, cur_h)
            widget.setProperty("_stella_base_fixed_icon", base_wh)
        widget.setFixedSize(
            max(10, round(base_wh.width() * ratio)),
            max(10, round(base_wh.height() * ratio)),
        )


def _apply_layout_scale(layout: QLayout, ratio: float) -> None:
    """按比例微调布局内边距与间距，防止放大后拥挤或缩小后过度留白。"""
    base_margins = layout.property("_stella_base_margins")
    if base_margins is None:
        m = layout.contentsMargins()
        base_margins = (m.left(), m.top(), m.right(), m.bottom())
        layout.setProperty("_stella_base_margins", base_margins)
    if isinstance(base_margins, tuple) and len(base_margins) == 4:
        left, top, right, bottom = base_margins
        layout.setContentsMargins(
            round(left * ratio),
            round(top * ratio),
            round(right * ratio),
            round(bottom * ratio),
        )

    base_sp = layout.property("_stella_base_spacing")
    if base_sp is None:
        sp = layout.spacing()
        if sp >= 0:
            base_sp = int(sp)
            layout.setProperty("_stella_base_spacing", base_sp)
    if isinstance(base_sp, int) and base_sp >= 0:
        layout.setSpacing(max(0, round(base_sp * ratio)))


def apply_runtime_ui_scale(root: QWidget, ratio: float) -> None:
    """对窗口及全部后代控件执行无漂移的实时等比例缩放（字体、图标、自定义组件与布局）。"""
    safe_ratio = max(0.5, min(2.5, float(ratio)))

    # 1. 先处理实现专属 apply_scale(ratio) 协议的自定义视觉组件
    widgets = [root, *root.findChildren(QWidget)]
    for widget in widgets:
        custom_fn = getattr(widget, "apply_scale", None)
        if callable(custom_fn):
            with contextlib.suppress(Exception):
                custom_fn(safe_ratio)

    # 2. 统一缩放所有标准与 Fluent 控件的字体、图标与表格行高
    for widget in widgets:
        if widget.property("_stella_skip_auto_scale"):
            continue
        scaled_px = _apply_font_scale(widget, safe_ratio)
        _apply_qss_font_override(widget, scaled_px, safe_ratio)
        _apply_icon_scale(widget, safe_ratio)

        if isinstance(widget, QTableWidget):
            v_header = widget.verticalHeader()
            if v_header is not None:
                base_row_h = widget.property("_stella_base_row_h")
                if not isinstance(base_row_h, int):
                    cur_h = v_header.defaultSectionSize()
                    base_row_h = cur_h if cur_h > 0 else 36
                    widget.setProperty("_stella_base_row_h", base_row_h)
                v_header.setDefaultSectionSize(max(24, round(base_row_h * safe_ratio)))

    # 3. 同步缩放布局间距与边距
    for layout in root.findChildren(QLayout):
        _apply_layout_scale(layout, safe_ratio)

    root.updateGeometry()
    root.update()
