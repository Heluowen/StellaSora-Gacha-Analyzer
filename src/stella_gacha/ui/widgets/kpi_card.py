"""Fluent 风格核心指标 KPI 卡片（带圆形图标徽章与悬停高亮）及发光双轨保底卡片。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    IconWidget,
    StrongBodyLabel,
    TitleLabel,
)

from stella_gacha.ui.widgets.starlight_art import GlowPityBar


class BadgeLabel(QLabel):
    """圆角发光胶囊徽标（UP / 歪 / 硬保底 / 规则标签），支持等比例缩放。"""

    def __init__(
        self,
        text: str,
        *,
        bg_rgba: str,
        fg_hex: str,
        border_rgba: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._bg_rgba = bg_rgba
        self._fg_hex = fg_hex
        self._border_rgba = border_rgba
        self.setProperty("_stella_skip_auto_scale", True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.apply_scale(1.0)

    def apply_scale(self, ratio: float) -> None:
        px = max(9, round(12 * ratio))
        pad_v = max(1, round(2 * ratio))
        pad_h = max(6, round(10 * ratio))
        radius = max(6, round(10 * ratio))
        self.setStyleSheet(
            f"""
            QLabel {{
                background-color: {self._bg_rgba};
                color: {self._fg_hex};
                border: 1px solid {self._border_rgba};
                border-radius: {radius}px;
                padding: {pad_v}px {pad_h}px;
                font-size: {px}px;
                font-weight: 600;
            }}
            """
        )


class KpiMetricCard(CardWidget):
    """核心 KPI 指标卡片：顶部微光条 + 圆形图标徽章 + 数值，支持等比例缩放。"""

    def __init__(
        self,
        title: str,
        accent_hex: str = "#8B5CF6",
        parent: QWidget | None = None,
        *,
        icon: FluentIcon = FluentIcon.PIE_SINGLE,
        accent_end_hex: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._accent_hex = accent_hex
        self._end_hex = accent_end_hex or accent_hex
        self._base_min_height = 118
        self.setMinimumHeight(self._base_min_height)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(6)

        self._accent = QFrame(self)
        self._accent.setProperty("_stella_skip_auto_scale", True)
        layout.addWidget(self._accent, alignment=Qt.AlignmentFlag.AlignLeft)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 2, 0, 0)
        self.title_label = CaptionLabel(title, self)
        top_row.addWidget(self.title_label)
        top_row.addStretch(1)

        self._icon_holder = QFrame(self)
        self._icon_holder.setProperty("_stella_skip_auto_scale", True)
        self._ih_layout = QHBoxLayout(self._icon_holder)
        self.icon_widget = IconWidget(icon, self._icon_holder)
        self.icon_widget.setProperty("_stella_skip_auto_scale", True)
        self._ih_layout.addWidget(self.icon_widget)
        top_row.addWidget(self._icon_holder)
        layout.addLayout(top_row)

        self.value_label = TitleLabel("--", self)
        self.value_label.setTextFormat(Qt.TextFormat.PlainText)
        self.sub_label = CaptionLabel("", self)
        self.sub_label.setTextFormat(Qt.TextFormat.PlainText)

        layout.addWidget(self.value_label)
        layout.addWidget(self.sub_label)
        layout.addStretch(1)

        self.apply_scale(1.0)

    def apply_scale(self, ratio: float) -> None:
        self.setMinimumHeight(max(86, round(self._base_min_height * ratio)))
        acc_w = max(28, round(48 * ratio))
        acc_h = max(3, round(4 * ratio))
        self._accent.setFixedSize(acc_w, acc_h)
        self._accent.setStyleSheet(
            f"""
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:0,
                stop:0 {self._accent_hex}, stop:1 {self._end_hex}
            );
            border-radius: {max(1, acc_h // 2)}px;
            """
        )

        holder_sz = max(22, round(32 * ratio))
        icon_sz = max(12, round(16 * ratio))
        pad = max(3, (holder_sz - icon_sz) // 2)
        self._icon_holder.setFixedSize(holder_sz, holder_sz)
        self._icon_holder.setStyleSheet(
            f"""
            QFrame {{
                background-color: rgba(139, 92, 246, 26);
                border: 1px solid {self._accent_hex};
                border-radius: {holder_sz // 2}px;
            }}
            """
        )
        self._ih_layout.setContentsMargins(pad, pad, pad, pad)
        self.icon_widget.setFixedSize(icon_sz, icon_sz)

    def set_metric(self, value: str, subtitle: str = "", value_color: str | None = None) -> None:
        self.value_label.setText(value)
        self.sub_label.setText(subtitle)
        if value_color:
            self.value_label.setStyleSheet(f"color: {value_color};")
        else:
            self.value_label.setStyleSheet("")


class PityTrackCard(CardWidget):
    """双轨保底 / 120 井发光仪表卡片，支持等比例缩放。"""

    def __init__(
        self,
        title: str,
        gradient_start: str = "#8B5CF6",
        gradient_end: str = "#F6C85F",
        parent: QWidget | None = None,
        *,
        tag_text: str = "保底",
        ticks: tuple[int, ...] = (),
    ) -> None:
        super().__init__(parent)
        self._gradient_end = gradient_end
        self._base_min_height = 112
        self.setMinimumHeight(self._base_min_height)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.title_label = StrongBodyLabel(title, self)
        self.tag_badge = BadgeLabel(
            tag_text,
            bg_rgba="rgba(139,92,246,34)",
            fg_hex=gradient_start,
            border_rgba="rgba(139,92,246,110)",
            parent=self,
        )
        self.count_label = BodyLabel("0 / 160", self)
        self.count_label.setProperty("_stella_skip_auto_scale", True)

        header.addWidget(self.title_label)
        header.addWidget(self.tag_badge)
        header.addStretch(1)
        header.addWidget(self.count_label)
        layout.addLayout(header)

        self.progress = GlowPityBar(
            start_hex=gradient_start,
            end_hex=gradient_end,
            ticks=ticks,
            parent=self,
        )
        layout.addWidget(self.progress)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        self.detail_label = CaptionLabel("暂无记录", self)
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self.percent_label = CaptionLabel("0%", self)
        self.percent_label.setStyleSheet("font-weight: 700; color: #94A3B8;")
        footer.addWidget(self.detail_label, stretch=1)
        footer.addWidget(self.percent_label)
        layout.addLayout(footer)

        self.apply_scale(1.0)

    def apply_scale(self, ratio: float) -> None:
        self.setMinimumHeight(max(84, round(self._base_min_height * ratio)))
        px = max(11, round(15 * ratio))
        self.count_label.setStyleSheet(
            f"font-weight: 800; color: {self._gradient_end}; font-size: {px}px;"
        )

    def set_progress(self, current: int, limit: int, detail: str) -> None:
        safe_limit = max(1, limit)
        self.progress.set_range_and_value(current, safe_limit)
        self.count_label.setText(f"{current} / {safe_limit}")
        self.detail_label.setText(detail)
        pct = min(100.0, (current / float(safe_limit)) * 100.0)
        self.percent_label.setText(f"{pct:.0f}%")
