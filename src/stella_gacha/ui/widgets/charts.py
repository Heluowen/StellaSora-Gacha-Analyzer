"""深浅色主题与缩放同步的 Matplotlib 嵌入式图表控件（环形图 / 柱状图 / 雷达图 / 走势图）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import cast

import matplotlib
import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from matplotlib.projections.polar import PolarAxes
from PySide6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import isDarkTheme

from stella_gacha.analytics.luck_engine import LuckDimensionScores
from stella_gacha.analytics.stats import FiveStarPull
from stella_gacha.models.schema import LuckSnapshot

matplotlib.rcParams["font.sans-serif"] = [
    "Microsoft YaHei",
    "SimHei",
    "DengXian",
    "Noto Sans CJK SC",
    "DejaVu Sans",
]
matplotlib.rcParams["axes.unicode_minus"] = False


def _palette() -> dict[str, str]:
    if isDarkTheme():
        return {
            "fg": "#EEF2FF",
            "muted": "#94A3B8",
            "grid": "#334155",
            "spine": "#475569",
            "bg": "none",
        }
    return {
        "fg": "#1E293B",
        "muted": "#64748B",
        "grid": "#CBD5E1",
        "spine": "#94A3B8",
        "bg": "none",
    }


class FluentChartCanvas(QWidget):
    """封装 Matplotlib FigureCanvas，支持深浅色主题与全局缩放实时同步重绘。"""

    def __init__(self, *, min_height: int = 260, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._base_min_height = min_height
        self._scale = 1.0
        self.setProperty("_stella_skip_auto_scale", True)
        self.setMinimumHeight(min_height)
        self.figure = Figure(figsize=(5.2, 3.2), dpi=100)
        self.figure.patch.set_alpha(0.0)
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.canvas.setProperty("_stella_skip_auto_scale", True)
        self.canvas.setStyleSheet("background: transparent;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.canvas)

    def apply_scale(self, ratio: float) -> None:
        self._scale = ratio
        self.setMinimumHeight(max(160, round(self._base_min_height * ratio)))

    def _fs(self, base: float) -> float:
        return max(6.5, round(base * self._scale, 1))

    def _clear_empty(self, title: str, placeholder: str) -> None:
        pal = _palette()
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        ax.set_facecolor("none")
        ax.axis("off")
        ax.set_title(title, color=pal["fg"], fontsize=self._fs(11), fontweight="bold", pad=8)
        ax.text(
            0.5,
            0.5,
            placeholder,
            ha="center",
            va="center",
            color=pal["muted"],
            fontsize=self._fs(10),
            transform=ax.transAxes,
        )
        self.canvas.draw_idle()

    def draw_rarity_donut(self, five: int, four: int, three: int) -> None:
        total = five + four + three
        if total <= 0:
            self._clear_empty("稀有度", "暂无数据")
            return

        pal = _palette()
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        ax.set_facecolor("none")

        values = [five, four, three]
        labels = [
            f"5★ {five} ({five / total * 100:.2f}%)",
            f"4★ {four} ({four / total * 100:.1f}%)",
            f"3★ {three} ({three / total * 100:.1f}%)",
        ]
        colors = ["#F6C85F", "#A78BFA", "#38BDF8"]

        non_zero = [(v, lb, c) for v, lb, c in zip(values, labels, colors, strict=True) if v > 0]
        wedges, _ = ax.pie(
            [x[0] for x in non_zero],
            colors=[x[2] for x in non_zero],
            startangle=90,
            wedgeprops={"width": 0.36, "edgecolor": "none"},
        )
        ax.text(
            0,
            0.06,
            f"{total}",
            ha="center",
            va="center",
            color=pal["fg"],
            fontsize=self._fs(16),
            fontweight="bold",
        )
        ax.text(
            0,
            -0.18,
            "总抽数",
            ha="center",
            va="center",
            color=pal["muted"],
            fontsize=self._fs(9),
        )
        ax.legend(
            wedges,
            [x[1] for x in non_zero],
            loc="center left",
            bbox_to_anchor=(0.94, 0.5),
            frameon=False,
            labelcolor=pal["fg"],
            fontsize=self._fs(9),
        )
        ax.set_title("稀有度", color=pal["fg"], fontsize=self._fs(11), fontweight="bold", pad=6)
        self.figure.subplots_adjust(left=0.02, right=0.62, top=0.88, bottom=0.06)
        self.canvas.draw_idle()

    def draw_pity_bar_chart(
        self,
        history: Sequence[FiveStarPull],
        *,
        expected_pulls: float,
    ) -> None:
        if not history:
            self._clear_empty("出金间隔", "暂无五星")
            return

        pal = _palette()
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        ax.set_facecolor("none")

        recent = list(history[-15:])
        xs = np.arange(len(recent))
        heights = [p.pulls_since_last_5star for p in recent]
        labels = [p.item_name[:4] for p in recent]
        colors = [
            "#34D399"
            if h <= 30
            else ("#38BDF8" if h <= 60 else ("#FBBF24" if h <= 100 else "#F87171"))
            for h in heights
        ]

        bars = ax.bar(xs, heights, color=colors, width=0.58, zorder=3)
        ax.axhline(
            expected_pulls,
            color="#A78BFA",
            linestyle="--",
            linewidth=1.3,
            label=f"期望 {expected_pulls:.1f}",
            zorder=4,
        )
        for bar, val in zip(bars, heights, strict=True):
            ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                val + 1.5,
                str(val),
                ha="center",
                va="bottom",
                color=pal["fg"],
                fontsize=self._fs(8),
            )

        ax.set_xticks(xs)
        ax.set_xticklabels(
            labels, rotation=24, ha="right", color=pal["muted"], fontsize=self._fs(8)
        )
        ax.tick_params(axis="y", colors=pal["muted"], labelsize=self._fs(8))
        ax.grid(axis="y", color=pal["grid"], linestyle=":", alpha=0.6, zorder=0)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(pal["spine"])
        ax.set_ylabel("抽数", color=pal["muted"], fontsize=self._fs(9))
        ax.set_title(
            "出金间隔（近 15 金）", color=pal["fg"], fontsize=self._fs(11), fontweight="bold", pad=8
        )
        ax.legend(frameon=False, labelcolor=pal["fg"], fontsize=self._fs(8), loc="upper right")
        self.figure.tight_layout()
        self.canvas.draw_idle()

    def draw_luck_radar(self, dims: LuckDimensionScores, *, accent_hex: str = "#A78BFA") -> None:
        pal = _palette()
        self.figure.clear()
        ax = cast(PolarAxes, self.figure.add_subplot(111, polar=True))
        ax.set_facecolor("none")
        ax.set_theta_zero_location("N")
        ax.set_theta_direction(-1)

        labels = [
            f"出金\n{dims.gold_frequency:.1f}",
            f"不歪\n{dims.rate_up_accuracy:.1f}",
            f"避保底\n{dims.pity_avoidance:.1f}",
            f"四星\n{dims.four_star_luck:.1f}",
        ]
        values = [
            dims.gold_frequency,
            dims.rate_up_accuracy,
            dims.pity_avoidance,
            dims.four_star_luck,
        ]
        angles = [0.0, math.pi / 2.0, math.pi, 1.5 * math.pi]
        closed_angles = [*angles, angles[0]]
        closed_values = [*values, values[0]]

        ax.plot(closed_angles, closed_values, color=accent_hex, linewidth=2.2)
        ax.fill(closed_angles, closed_values, color=accent_hex, alpha=0.28)
        ax.scatter(angles, values, color="#F6C85F", s=max(24, round(42 * self._scale)), zorder=5)

        ax.set_ylim(0, 100)
        ax.set_yticks([25, 50, 75, 100])
        ax.set_yticklabels(["25", "50", "75", "100"], color=pal["muted"], fontsize=self._fs(7))
        ax.set_rlabel_position(45)
        ax.set_xticks(angles)
        ax.set_xticklabels(labels, color=pal["fg"], fontsize=self._fs(9), fontweight="bold")
        ax.tick_params(axis="x", pad=round(14 * self._scale))
        ax.grid(color=pal["grid"], linestyle="--", alpha=0.55)
        ax.spines["polar"].set_color(pal["spine"])
        ax.spines["polar"].set_alpha(0.5)
        self.figure.tight_layout()
        self.canvas.draw_idle()

    def draw_luck_trend(self, snapshots: Sequence[LuckSnapshot]) -> None:
        if not snapshots:
            self._clear_empty("欧气走势", "暂无历史快照")
            return

        pal = _palette()
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        ax.set_facecolor("none")

        xs = np.arange(len(snapshots))
        ys = [s.composite_score for s in snapshots]
        xlabels = [f"{s.total_pulls}抽" for s in snapshots]

        ax.plot(
            xs,
            ys,
            color="#38BDF8",
            marker="o",
            linewidth=2.2,
            markersize=max(4, round(6 * self._scale)),
            zorder=4,
        )
        ax.fill_between(xs, ys, 0, color="#38BDF8", alpha=0.14, zorder=2)
        ax.axhline(
            50.0, color="#A78BFA", linestyle="--", linewidth=1.1, alpha=0.7, label="中位线 50"
        )

        ax.set_ylim(0, 105)
        ax.set_xticks(xs)
        ax.set_xticklabels(xlabels, color=pal["muted"], fontsize=self._fs(8))
        ax.tick_params(axis="y", colors=pal["muted"], labelsize=self._fs(8))
        ax.grid(axis="y", color=pal["grid"], linestyle=":", alpha=0.6)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(pal["spine"])
        ax.set_ylabel("评分", color=pal["muted"], fontsize=self._fs(9))
        ax.set_title("欧气走势", color=pal["fg"], fontsize=self._fs(11), fontweight="bold", pad=8)
        ax.legend(frameon=False, labelcolor=pal["fg"], fontsize=self._fs(8), loc="lower right")
        self.figure.tight_layout()
        self.canvas.draw_idle()
