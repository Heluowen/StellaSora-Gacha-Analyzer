"""卡池深度分析页面：五大卡池 Pivot 标签切换、图表与出金序列。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    FluentIcon,
    Pivot,
    ScrollArea,
    SubtitleLabel,
    TitleLabel,
)

from stella_gacha.analytics.luck_engine import expected_pulls_per_5star
from stella_gacha.models.schema import PoolType
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.charts import FluentChartCanvas
from stella_gacha.ui.widgets.kpi_card import KpiMetricCard
from stella_gacha.ui.widgets.pull_bar import FiveStarTimelineWidget
from stella_gacha.ui.widgets.roster_planner import FiveStarRosterWallWidget, PullPlannerCard

POOL_ORDER: list[PoolType] = [
    PoolType.LIMITED_TREKKER,
    PoolType.LIMITED_DISC,
    PoolType.STANDARD_TREKKER,
    PoolType.STANDARD_DISC,
    PoolType.BEGINNER,
]


class AnalyticsInterface(ScrollArea):
    """分卡池统计与可视化图表页。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._active_pool: PoolType = PoolType.LIMITED_TREKKER
        self.setObjectName("analytics_interface")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(16)

        root.addWidget(TitleLabel("卡池分析", container))

        self.pivot = Pivot(container)
        for pt in POOL_ORDER:
            name = self.state.config.rules.pools[pt].display_name
            self.pivot.addItem(
                routeKey=pt.value,
                text=name,
                onClick=lambda _checked=False, pool=pt: self._select_pool(pool),
            )
        self.pivot.setCurrentItem(PoolType.LIMITED_TREKKER.value)
        root.addWidget(self.pivot)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(14)
        self.card_pulls = KpiMetricCard(
            "总抽数", "#8B5CF6", container, icon=FluentIcon.PIE_SINGLE, accent_end_hex="#6366F1"
        )
        self.card_gold = KpiMetricCard(
            "五星 / 均抽",
            "#F59E0B",
            container,
            icon=FluentIcon.BRIGHTNESS,
            accent_end_hex="#FDE047",
        )
        self.card_pity = KpiMetricCard(
            "硬保底", "#38BDF8", container, icon=FluentIcon.HISTORY, accent_end_hex="#818CF8"
        )
        self.card_win = KpiMetricCard(
            "UP / 井", "#10B981", container, icon=FluentIcon.CERTIFICATE, accent_end_hex="#34D399"
        )
        for card in (self.card_pulls, self.card_gold, self.card_pity, self.card_win):
            kpi_row.addWidget(card, stretch=1)
        root.addLayout(kpi_row)

        # 离线抽数与保底/井规划器
        self.planner_card = PullPlannerCard(container)
        root.addWidget(self.planner_card)

        chart_row = QHBoxLayout()
        chart_row.setSpacing(14)

        donut_card = CardWidget(container)
        d_layout = QVBoxLayout(donut_card)
        d_layout.setContentsMargins(14, 12, 14, 12)
        self.donut_chart = FluentChartCanvas(min_height=260, parent=donut_card)
        d_layout.addWidget(self.donut_chart)
        chart_row.addWidget(donut_card, stretch=4)

        bar_card = CardWidget(container)
        b_layout = QVBoxLayout(bar_card)
        b_layout.setContentsMargins(14, 12, 14, 12)
        self.bar_chart = FluentChartCanvas(min_height=260, parent=bar_card)
        b_layout.addWidget(self.bar_chart)
        chart_row.addWidget(bar_card, stretch=6)
        root.addLayout(chart_row)

        # 五星持有汇总墙（头像 + 抽取次数 + 均抽）
        roster_card = CardWidget(container)
        ro_layout = QVBoxLayout(roster_card)
        ro_layout.setContentsMargins(18, 14, 18, 14)
        ro_layout.setSpacing(10)
        ro_head = QHBoxLayout()
        ro_head.addWidget(SubtitleLabel("五星持有汇总", roster_card))
        ro_head.addStretch(1)
        self.roster_summary_lbl = CaptionLabel("按获取次数排序 · 悬停查看历次抽数", roster_card)
        ro_head.addWidget(self.roster_summary_lbl)
        ro_layout.addLayout(ro_head)

        self.roster_wall = FiveStarRosterWallWidget(roster_card)
        ro_layout.addWidget(self.roster_wall)
        root.addWidget(roster_card)

        seq_card = CardWidget(container)
        s_layout = QVBoxLayout(seq_card)
        s_layout.setContentsMargins(18, 16, 18, 16)
        s_layout.setSpacing(10)

        seq_head = QHBoxLayout()
        seq_head.addWidget(SubtitleLabel("五星序列", seq_card))
        seq_head.addStretch(1)
        seq_head.addWidget(CaptionLabel("≤30 欧 · ≤60 稳 · ≤100 非 · >100 警", seq_card))
        s_layout.addLayout(seq_head)

        self.timeline = FiveStarTimelineWidget(seq_card)
        s_layout.addWidget(self.timeline)
        root.addWidget(seq_card)
        root.addStretch(1)

        self.state.data_changed.connect(self.refresh)
        self.state.theme_changed.connect(lambda _mode: self.refresh())
        self.refresh()

    def _select_pool(self, pool_type: PoolType) -> None:
        self._active_pool = pool_type
        self.refresh()

    def refresh(self) -> None:
        stats = self.state.current_stats
        ps = stats.pools[self._active_pool]
        rule = self.state.config.rules.pools[self._active_pool]
        exp_t = expected_pulls_per_5star(rule)

        self.card_pulls.set_metric(
            f"{ps.total_pulls:,} 抽",
            f"{ps.estimated_currency:,} {stats.currency_name}",
        )
        avg_str = (
            f"{ps.average_pulls_per_5star:.1f}"
            if ps.average_pulls_per_5star is not None
            else "--"
        )
        self.card_gold.set_metric(
            f"{ps.five_star_count} / {avg_str}",
            f"{ps.five_star_rate * 100:.2f}% · 期望 {exp_t:.1f}",
            value_color="#F59E0B",
        )
        self.card_pity.set_metric(
            f"{ps.current_hard_pity} / {ps.hard_pity_limit}",
            f"差 {ps.remaining_to_hard_pity} 抽 · 满底 {ps.hard_pity_hit_count}",
        )

        if rule.rate_up_share_5star is not None:
            win_txt = (
                f"{ps.rate_up_win_rate * 100:.1f}%"
                if ps.rate_up_win_rate is not None
                else "--"
            )
            spark_txt = (
                f"井 {ps.active_spark.pulls_in_banner}/{ps.active_spark.spark_threshold}"
                if ps.active_spark is not None
                else f"UP {ps.rate_up_5star_count} / 歪 {ps.off_banner_5star_count}"
            )
            self.card_win.set_metric(win_txt, spark_txt, value_color="#10B981")
        else:
            self.card_win.set_metric(
                f"4★ {ps.four_star_count}",
                f"四星 {ps.four_star_rate * 100:.2f}%",
            )

        self.planner_card.set_context(
            pool_stats=ps,
            rule=rule,
            per_pull=self.state.config.rules.pull_cost.per_pull,
            currency_name=stats.currency_name,
        )

        self.donut_chart.draw_rarity_donut(
            ps.five_star_count, ps.four_star_count, ps.three_star_count
        )
        self.bar_chart.draw_pity_bar_chart(ps.five_star_history, expected_pulls=exp_t)

        self.roster_wall.set_pulls(ps.five_star_history)
        unique_cnt = len({p.item_name for p in ps.five_star_history})
        self.roster_summary_lbl.setText(
            f"共 {unique_cnt} 种 · {ps.five_star_count} 次 · 悬停查看历次抽数"
            if ps.five_star_count > 0
            else "按获取次数排序 · 悬停查看历次抽数"
        )

        limits = {pt: pool.hard_pity_limit for pt, pool in stats.pools.items()}
        self.timeline.set_pulls(ps.five_star_history, hard_pity_limits=limits, max_rows=None)
