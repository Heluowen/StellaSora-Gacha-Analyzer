"""横向彩色五星出金间隔序列条组件（对标并超越星铁分析器可视化）。"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, StrongBodyLabel

from stella_gacha.analytics.stats import FiveStarPull
from stella_gacha.models.schema import PoolType
from stella_gacha.ui.widgets.kpi_card import BadgeLabel

POOL_TAG_STYLES: dict[PoolType, tuple[str, str, str, str]] = {
    PoolType.LIMITED_TREKKER: (
        "旅人限定",
        "rgba(167,139,250,42)",
        "#A78BFA",
        "rgba(167,139,250,120)",
    ),
    PoolType.LIMITED_DISC: (
        "秘纹限定",
        "rgba(244,114,182,42)",
        "#F472B6",
        "rgba(244,114,182,120)",
    ),
    PoolType.STANDARD_TREKKER: (
        "常驻旅人",
        "rgba(96,165,250,42)",
        "#60A5FA",
        "rgba(96,165,250,120)",
    ),
    PoolType.STANDARD_DISC: (
        "常驻秘纹",
        "rgba(56,189,248,42)",
        "#38BDF8",
        "rgba(56,189,248,120)",
    ),
    PoolType.BEGINNER: (
        "新手启程",
        "rgba(52,211,153,42)",
        "#34D399",
        "rgba(52,211,153,120)",
    ),
}


def _color_for_pull_interval(pulls: int) -> tuple[str, str]:
    if pulls <= 30:
        return "#10B981", "#34D399"
    if pulls <= 60:
        return "#0EA5E9", "#60A5FA"
    if pulls <= 100:
        return "#F59E0B", "#FBBF24"
    return "#EF4444", "#F87171"


class FiveStarTimelineWidget(QWidget):
    """展示五星出货历史轨迹（卡池标签 + 名称 + UP/歪/保底徽标 + 彩色进度条 + 抽数 + 日期）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)

    def _clear(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def set_pulls(
        self,
        pulls: Sequence[FiveStarPull],
        *,
        hard_pity_limits: dict[PoolType, int],
        max_rows: int | None = None,
        newest_first: bool = True,
    ) -> None:
        self._clear()

        if not pulls:
            empty = CaptionLabel("当前暂无五星出货记录，快去采集或导入存档解锁金色轨迹吧～", self)
            empty.setContentsMargins(4, 12, 4, 12)
            self._layout.addWidget(empty)
            return

        ordered = sorted(pulls, key=lambda p: (p.pulled_at, p.pull_index), reverse=newest_first)
        visible = ordered[:max_rows] if max_rows is not None else ordered

        for idx, item in enumerate(visible):
            row_widget = QWidget(self)
            row_widget.setObjectName("timelineRow")
            bg_alpha = "rgba(139, 92, 246, 18)" if idx % 2 == 0 else "rgba(148, 163, 184, 12)"
            row_widget.setStyleSheet(
                f"""
                QWidget#timelineRow {{
                    background-color: {bg_alpha};
                    border-radius: 10px;
                }}
                QWidget#timelineRow:hover {{
                    background-color: rgba(139, 92, 246, 32);
                }}
                """
            )
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(10, 6, 12, 6)
            row.setSpacing(10)

            # 卡池标签
            ptxt, pbg, pfg, pbd = POOL_TAG_STYLES[item.pool_type]
            pool_badge = BadgeLabel(
                ptxt, bg_rgba=pbg, fg_hex=pfg, border_rgba=pbd, parent=row_widget
            )
            pool_badge.setFixedWidth(78)
            row.addWidget(pool_badge)

            # 名称（强制纯文本，防止外部名称触发富文本渲染）
            name_lbl = StrongBodyLabel(item.item_name, row_widget)
            name_lbl.setTextFormat(Qt.TextFormat.PlainText)
            name_lbl.setFixedWidth(118)
            row.addWidget(name_lbl)

            # UP / 歪 / 硬保底 / 常规
            if item.triggered_hard_pity:
                status = BadgeLabel(
                    "硬保底",
                    bg_rgba="rgba(248,113,113,44)",
                    fg_hex="#F87171",
                    border_rgba="rgba(248,113,113,150)",
                    parent=row_widget,
                )
            elif item.is_rate_up is True:
                status = BadgeLabel(
                    "UP",
                    bg_rgba="rgba(246,200,95,44)",
                    fg_hex="#F59E0B",
                    border_rgba="rgba(246,200,95,155)",
                    parent=row_widget,
                )
            elif item.is_rate_up is False:
                status = BadgeLabel(
                    "歪",
                    bg_rgba="rgba(248,113,113,40)",
                    fg_hex="#F87171",
                    border_rgba="rgba(248,113,113,135)",
                    parent=row_widget,
                )
            else:
                status = BadgeLabel(
                    "常规",
                    bg_rgba="rgba(148,163,184,36)",
                    fg_hex="#94A3B8",
                    border_rgba="rgba(148,163,184,100)",
                    parent=row_widget,
                )
            status.setFixedWidth(58)
            row.addWidget(status)

            # 横向彩色进度条
            c0, c1 = _color_for_pull_interval(item.pulls_since_last_5star)
            scale_max = max(hard_pity_limits.get(item.pool_type, 160), item.pulls_since_last_5star)
            bar = QProgressBar(row_widget)
            bar.setTextVisible(False)
            bar.setFixedHeight(14)
            bar.setRange(0, scale_max)
            bar.setValue(max(item.pulls_since_last_5star, max(1, scale_max // 20)))
            bar.setStyleSheet(
                f"""
                QProgressBar {{
                    background-color: rgba(148, 163, 184, 40);
                    border: none;
                    border-radius: 7px;
                }}
                QProgressBar::chunk {{
                    border-radius: 7px;
                    background: qlineargradient(
                        x1: 0, y1: 0, x2: 1, y2: 0,
                        stop: 0 {c0}, stop: 1 {c1}
                    );
                }}
                """
            )
            row.addWidget(bar, stretch=1)

            # 抽数
            pulls_lbl = BodyLabel(f"{item.pulls_since_last_5star} 抽", row_widget)
            pulls_lbl.setFixedWidth(62)
            pulls_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            pulls_lbl.setStyleSheet(f"color: {c1}; font-weight: 700;")
            row.addWidget(pulls_lbl)

            # 日期
            date_lbl = CaptionLabel(item.pulled_at[:10], row_widget)
            date_lbl.setFixedWidth(84)
            date_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(date_lbl)

            self._layout.addWidget(row_widget)

        if max_rows is not None and len(ordered) > max_rows:
            more = CaptionLabel(
                f"… 共 {len(ordered)} 条五星记录，仅展示最新 {max_rows} 条"
                "（前往“卡池深度分析”查看全部）",
                self,
            )
            more.setContentsMargins(8, 4, 8, 2)
            self._layout.addWidget(more)
