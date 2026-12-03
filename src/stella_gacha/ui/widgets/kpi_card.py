"""Fluent 风格核心指标 KPI 卡片（带圆形图标徽章与悬停高亮）及发光双轨保底卡片。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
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
    """圆角发光胶囊徽标（UP / 歪 / 硬保底 / 规则标签）。"""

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
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            f"""
            QLabel {{
                background-color: {bg_rgba};
                color: {fg_hex};
                border: 1px solid {border_rgba};
                border-radius: 10px;
                padding: 2px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            """
        )


class KpiMetricCard(CardWidget):
    """升级版 KPI 指标卡片：双色顶部微光条 + 圆形图标徽章 + 醒目数值。"""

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
        self.setMinimumHeight(124)
        end_hex = accent_end_hex or accent_hex

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 18, 16)
        layout.setSpacing(6)

        # 顶部渐变微光短条
        accent = QFrame(self)
        accent.setFixedSize(48, 4)
        accent.setStyleSheet(
            f"""
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:0,
                stop:0 {accent_hex}, stop:1 {end_hex}
            );
            border-radius: 2px;
            """
        )
        layout.addWidget(accent, alignment=Qt.AlignmentFlag.AlignLeft)

        # 标题 + 右侧微光圆形图标徽章
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 2, 0, 0)
        self.title_label = CaptionLabel(title, self)
        top_row.addWidget(self.title_label)
        top_row.addStretch(1)

        icon_holder = QFrame(self)
        icon_holder.setFixedSize(32, 32)
        icon_holder.setStyleSheet(
            f"""
            QFrame {{
                background-color: rgba(139, 92, 246, 26);
                border: 1px solid {accent_hex};
                border-radius: 16px;
            }}
            """
        )
        ih_layout = QHBoxLayout(icon_holder)
        ih_layout.setContentsMargins(7, 7, 7, 7)
        icon_widget = IconWidget(icon, icon_holder)
        icon_widget.setFixedSize(16, 16)
        ih_layout.addWidget(icon_widget)
        top_row.addWidget(icon_holder)
        layout.addLayout(top_row)

        self.value_label = TitleLabel("--", self)
        self.value_label.setTextFormat(Qt.TextFormat.PlainText)
        self.sub_label = CaptionLabel("", self)
        self.sub_label.setTextFormat(Qt.TextFormat.PlainText)

        layout.addWidget(self.value_label)
        layout.addWidget(self.sub_label)
        layout.addStretch(1)

    def set_metric(self, value: str, subtitle: str = "", value_color: str | None = None) -> None:
        self.value_label.setText(value)
        self.sub_label.setText(subtitle)
        if value_color:
            self.value_label.setStyleSheet(f"color: {value_color};")
        else:
            self.value_label.setStyleSheet("")


class PityTrackCard(CardWidget):
    """升级版双轨保底 / 120 井发光仪表卡片（带刻度发光进度条 + 规则胶囊标签）。"""

    def __init__(
        self,
        title: str,
        gradient_start: str = "#8B5CF6",
        gradient_end: str = "#F6C85F",
        parent: QWidget | None = None,
        *,
        tag_text: str = "保底轨道",
        ticks: tuple[int, ...] = (),
    ) -> None:
        super().__init__(parent)
        self.setMinimumHeight(118)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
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
        self.count_label.setStyleSheet(f"font-weight: 800; color: {gradient_end}; font-size: 15px;")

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
        self.detail_label = CaptionLabel("暂无抽取进度", self)
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self.percent_label = CaptionLabel("0%", self)
        self.percent_label.setStyleSheet("font-weight: 700; color: #94A3B8;")
        footer.addWidget(self.detail_label, stretch=1)
        footer.addWidget(self.percent_label)
        layout.addLayout(footer)

    def set_progress(self, current: int, limit: int, detail: str) -> None:
        safe_limit = max(1, limit)
        self.progress.set_range_and_value(current, safe_limit)
        self.count_label.setText(f"{current} / {safe_limit}")
        self.detail_label.setText(detail)
        pct = min(100.0, (current / float(safe_limit)) * 100.0)
        self.percent_label.setText(f"{pct:.0f}%")
