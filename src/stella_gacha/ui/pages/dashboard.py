"""总览仪表盘页面：星辉极光 Hero 横幅、核心 KPI 卡片、160/120 发光双轨保底与五星轨迹。"""

from __future__ import annotations

from datetime import datetime
from html import escape as html_escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SubtitleLabel,
    TitleLabel,
)

from stella_gacha.analytics.share_card import ShareCardRenderer
from stella_gacha.models.schema import PoolType, Region
from stella_gacha.paths import sanitize_filename_token
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.kpi_card import BadgeLabel, KpiMetricCard, PityTrackCard
from stella_gacha.ui.widgets.pull_bar import FiveStarTimelineWidget
from stella_gacha.ui.widgets.starlight_art import (
    ShareCardPreviewDialog,
    StarlightCrestWidget,
    StarlightHeroBanner,
)

GRADE_COLORS: dict[str, str] = {
    "EX": "#FFD166",
    "S": "#F59E0B",
    "A": "#38BDF8",
    "B": "#A78BFA",
    "C": "#FB923C",
    "D": "#EF4444",
    "-": "#94A3B8",
}

REGION_TEXT: dict[Region, str] = {
    Region.CN: "国服",
    Region.GLOBAL: "国际服",
    Region.JP: "日服",
}


class DashboardInterface(ScrollArea):
    """星辉风格总览仪表盘。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.setObjectName("dashboard_interface")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(32, 22, 32, 28)
        root.setSpacing(20)

        # 顶部星辉艺术 Hero 横幅卡
        self.hero_banner = StarlightHeroBanner(container)
        hero_outer = QHBoxLayout(self.hero_banner)
        hero_outer.setContentsMargins(24, 20, 24, 20)
        hero_outer.setSpacing(20)

        self.hero_crest = StarlightCrestWidget(size=108, parent=self.hero_banner)
        hero_outer.addWidget(self.hero_crest)

        hero_mid = QVBoxLayout()
        hero_mid.setSpacing(6)
        eyebrow = CaptionLabel("STELLA SORA  ·  星塔旅人本地抽卡分析仪", self.hero_banner)
        eyebrow.setStyleSheet("color: #A78BFA; font-weight: 700; letter-spacing: 1px;")
        hero_mid.addWidget(eyebrow)

        self.hero_title = TitleLabel("尚未启程的旅人", self.hero_banner)
        hero_mid.addWidget(self.hero_title)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        self.beat_pill = BadgeLabel(
            "超越全服 50.0% 理论玩家",
            bg_rgba="rgba(139,92,246,40)",
            fg_hex="#A78BFA",
            border_rgba="rgba(139,92,246,140)",
            parent=self.hero_banner,
        )
        self.sub_caption = CaptionLabel("本地离线数据看板", self.hero_banner)
        self.sub_caption.setTextFormat(Qt.TextFormat.PlainText)
        badge_row.addWidget(self.beat_pill)
        badge_row.addWidget(self.sub_caption)
        badge_row.addStretch(1)
        hero_mid.addLayout(badge_row)

        self.hero_quote = BodyLabel("", self.hero_banner)
        self.hero_quote.setTextFormat(Qt.TextFormat.PlainText)
        self.hero_quote.setWordWrap(True)
        hero_mid.addWidget(self.hero_quote)
        hero_outer.addLayout(hero_mid, stretch=1)

        # 右侧账号切换与快捷动作列
        hero_right = QVBoxLayout()
        hero_right.setSpacing(10)
        hero_right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.account_combo = ComboBox(self.hero_banner)
        self.account_combo.setMinimumWidth(220)
        self.account_combo.currentIndexChanged.connect(self._on_account_selected)
        hero_right.addWidget(self.account_combo)

        btn_row1 = QHBoxLayout()
        btn_row1.setSpacing(8)
        self.sync_btn = PrimaryPushButton(FluentIcon.SYNC, "采集同步", self.hero_banner)
        self.sync_btn.clicked.connect(lambda: self.state.navigate_requested.emit("collector"))
        self.sample_btn = PushButton(FluentIcon.DOCUMENT, "示例数据", self.hero_banner)
        self.sample_btn.clicked.connect(self._on_import_sample)
        btn_row1.addWidget(self.sync_btn)
        btn_row1.addWidget(self.sample_btn)
        hero_right.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        btn_row2.setSpacing(8)
        self.preview_card_btn = PushButton(FluentIcon.PHOTO, "预览战报图", self.hero_banner)
        self.preview_card_btn.clicked.connect(self._on_preview_share_card)
        self.luck_btn = PushButton(FluentIcon.CERTIFICATE, "欧非详情", self.hero_banner)
        self.luck_btn.clicked.connect(lambda: self.state.navigate_requested.emit("luck_report"))
        btn_row2.addWidget(self.preview_card_btn)
        btn_row2.addWidget(self.luck_btn)
        hero_right.addLayout(btn_row2)

        hero_outer.addLayout(hero_right)
        root.addWidget(self.hero_banner)

        # 4 枚升级版核心 KPI 卡片
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(16)
        self.kpi_total = KpiMetricCard(
            "总招募次数",
            "#8B5CF6",
            container,
            icon=FluentIcon.PIE_SINGLE,
            accent_end_hex="#6366F1",
        )
        self.kpi_gold = KpiMetricCard(
            "五星总数",
            "#F59E0B",
            container,
            icon=FluentIcon.BRIGHTNESS,
            accent_end_hex="#FDE047",
        )
        self.kpi_avg = KpiMetricCard(
            "平均出金间隔",
            "#38BDF8",
            container,
            icon=FluentIcon.HISTORY,
            accent_end_hex="#818CF8",
        )
        self.kpi_win = KpiMetricCard(
            "限定不歪胜率",
            "#10B981",
            container,
            icon=FluentIcon.CERTIFICATE,
            accent_end_hex="#34D399",
        )
        for card in (self.kpi_total, self.kpi_gold, self.kpi_avg, self.kpi_win):
            kpi_row.addWidget(card, stretch=1)
        root.addLayout(kpi_row)

        # 双轨保底发光卡片区
        pity_head = QHBoxLayout()
        pity_head.addWidget(SubtitleLabel("双轨保底与 120 井实时追踪", container))
        pity_head.addStretch(1)
        pity_head.addWidget(
            CaptionLabel("旅人限时 160 跨池共享硬保底 · 120 当期单池直领井互不干扰", container)
        )
        root.addLayout(pity_head)

        pity_row = QHBoxLayout()
        pity_row.setSpacing(16)
        self.pity_trekker_160 = PityTrackCard(
            "旅人限时 · 160 硬保底",
            "#8B5CF6",
            "#F6C85F",
            container,
            tag_text="跨池共享",
            ticks=(60, 120),
        )
        self.pity_trekker_120 = PityTrackCard(
            "当期旅人 · 120 直领井",
            "#38BDF8",
            "#818CF8",
            container,
            tag_text="单池独立",
            ticks=(60,),
        )
        self.pity_disc_120 = PityTrackCard(
            "秘纹限时 · 120 硬保底",
            "#F472B6",
            "#FBBF24",
            container,
            tag_text="秘纹专轨",
            ticks=(60,),
        )
        for pcard in (self.pity_trekker_160, self.pity_trekker_120, self.pity_disc_120):
            pity_row.addWidget(pcard, stretch=1)
        root.addLayout(pity_row)

        # 最新五星出金轨迹卡片
        timeline_card = CardWidget(container)
        tl_layout = QVBoxLayout(timeline_card)
        tl_layout.setContentsMargins(20, 18, 20, 18)
        tl_layout.setSpacing(12)

        tl_header = QHBoxLayout()
        tl_header.addWidget(SubtitleLabel("最新五星出金轨迹", timeline_card))
        tl_header.addStretch(1)
        self.more_analytics_btn = PushButton(FluentIcon.PIE_SINGLE, "全部卡池分析", timeline_card)
        self.more_analytics_btn.clicked.connect(
            lambda: self.state.navigate_requested.emit("analytics")
        )
        tl_header.addWidget(self.more_analytics_btn)
        tl_layout.addLayout(tl_header)

        self.timeline_widget = FiveStarTimelineWidget(timeline_card)
        tl_layout.addWidget(self.timeline_widget)
        root.addWidget(timeline_card)
        root.addStretch(1)

        self._updating_combo = False
        self.state.accounts_changed.connect(self._refresh_accounts)
        self.state.data_changed.connect(self.refresh)
        self.state.theme_changed.connect(self._on_theme_changed)
        self._refresh_accounts()
        self.refresh()

    def _on_theme_changed(self, _mode: str) -> None:
        self.hero_banner.update()
        self.hero_crest.update()
        self.pity_trekker_160.progress.update()
        self.pity_trekker_120.progress.update()
        self.pity_disc_120.progress.update()

    def _refresh_accounts(self) -> None:
        self._updating_combo = True
        try:
            self.account_combo.clear()
            accounts = self.state.list_accounts()
            current_id = self.state.current_account.id
            active_idx = 0
            for idx, acc in enumerate(accounts):
                label = f"{acc.nickname} ({acc.uid} · {REGION_TEXT[acc.region]})"
                self.account_combo.addItem(label, userData=acc.id)
                if acc.id == current_id:
                    active_idx = idx
            if accounts:
                self.account_combo.setCurrentIndex(active_idx)
        finally:
            self._updating_combo = False

    def _on_account_selected(self, index: int) -> None:
        if self._updating_combo or index < 0:
            return
        account_id = self.account_combo.itemData(index)
        if isinstance(account_id, int):
            self.state.switch_account(account_id)

    def _on_import_sample(self) -> None:
        try:
            res = self.state.import_sample_data()
            InfoBar.success(
                title="示例档案导入成功",
                content=html_escape(
                    f"账号 {res.account.nickname} 新增 {res.inserted} 条"
                    f"（去重跳过 {res.skipped_duplicates} 条）"
                ),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="导入示例档案失败",
                content=html_escape(str(exc)),
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_preview_share_card(self) -> None:
        acc = self.state.current_account
        hide_uid = self.state.get_hide_uid()
        dlg = ShareCardPreviewDialog(
            self.state.current_report,
            acc,
            self.window(),
            hide_uid=hide_uid,
        )
        if dlg.exec():
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_uid = sanitize_filename_token(acc.uid)
            default_file = self.state.paths.exports_dir / f"stella_luck_{safe_uid}_{stamp}.png"
            out_path, _ = QFileDialog.getSaveFileName(
                self, "导出高清 PNG 战报长图", str(default_file), "PNG 图片 (*.png)"
            )
            if out_path:
                try:
                    saved = ShareCardRenderer.save_image(dlg.rendered_image, out_path)
                    privacy_hint = "（已隐藏 UID）" if hide_uid else "（含 UID）"
                    InfoBar.success(
                        title="战报长图已保存",
                        content=html_escape(f"已导出：{saved.name}{privacy_hint}"),
                        isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=3500,
                        parent=self.window(),
                    )
                except Exception as exc:
                    InfoBar.error(
                        title="战报长图保存失败",
                        content=html_escape(str(exc)),
                        isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=4500,
                        parent=self.window(),
                    )

    def refresh(self) -> None:
        report = self.state.current_report
        stats = report.stats
        acc = self.state.current_account

        # Hero 横幅更新
        self.hero_banner.set_grade_accent(report.grade)
        self.hero_crest.set_grade(report.grade)
        self.hero_title.setText(f"{report.title}  ·  {report.composite_score:.1f} 分")
        self.beat_pill.setText(f"超越全服 {report.beat_percent:.1f}% 理论玩家")

        span_txt = (
            f"{acc.nickname} · {stats.first_pull_at[:10]} ~ {stats.last_pull_at[:10]}"
            if stats.first_pull_at and stats.last_pull_at
            else f"{acc.nickname} · 点击右侧“示例数据”或“采集同步”即可开始分析"
        )
        self.sub_caption.setText(span_txt)
        self.hero_quote.setText(report.summary_comment)

        # KPI 刷新
        self.kpi_total.set_metric(
            f"{stats.total_pulls:,} 抽",
            f"估算消耗 {stats.estimated_currency:,} {stats.currency_name}",
        )
        self.kpi_gold.set_metric(
            f"{stats.total_5star} 个",
            f"综合五星出率 {stats.overall_5star_rate * 100:.2f}% · 4★ {stats.total_4star} 个",
            value_color="#F59E0B",
        )
        avg_val = (
            f"{stats.overall_avg_pulls_per_5star:.1f} 抽"
            if stats.overall_avg_pulls_per_5star is not None
            else "--"
        )
        self.kpi_avg.set_metric(
            avg_val,
            (
                f"理论期望 {report.expected_5star_pulls:.1f} 抽 · "
                f"多金 {stats.total_multi_gold_batches} 次"
            ),
            value_color="#38BDF8",
        )
        win_val = (
            f"{stats.limited_win_rate * 100:.1f}%"
            if stats.limited_win_rate is not None
            else "--"
        )
        self.kpi_win.set_metric(
            win_val,
            f"限定 UP {stats.limited_rate_up_5star} · 歪池 {stats.limited_off_banner_5star}",
            value_color="#10B981",
        )

        # 双轨保底卡片刷新
        trekker = stats.pools[PoolType.LIMITED_TREKKER]
        self.pity_trekker_160.set_progress(
            trekker.current_hard_pity,
            trekker.hard_pity_limit,
            (
                f"累计 {trekker.total_pulls} 抽 · "
                f"距 160 保底还差 {trekker.remaining_to_hard_pity} 抽（歪池不清零）"
            ),
        )
        spark = trekker.active_spark
        if spark is not None:
            spark_detail = (
                f"{spark.banner_name} · 已达 120 井可直领！"
                if spark.spark_reached
                else f"{spark.banner_name} · 距 120 井还差 {spark.remaining_to_spark} 抽"
            )
            self.pity_trekker_120.set_progress(
                spark.pulls_in_banner, spark.spark_threshold, spark_detail
            )
        elif trekker.unmapped_banner_pulls > 0:
            self.pity_trekker_120.set_progress(
                0,
                120,
                f"有 {trekker.unmapped_banner_pulls} 抽未归属已知期数，请更新 banners.json",
            )
        else:
            self.pity_trekker_120.set_progress(0, 120, "尚无活跃的旅人限时卡池记录")

        disc = stats.pools[PoolType.LIMITED_DISC]
        self.pity_disc_120.set_progress(
            disc.current_hard_pity,
            disc.hard_pity_limit,
            f"累计 {disc.total_pulls} 抽 · 距 120 秘纹保底还差 {disc.remaining_to_hard_pity} 抽",
        )

        # 最新五星轨迹
        all_five = [p for ps in stats.pools.values() for p in ps.five_star_history]
        limits = {pt: ps.hard_pity_limit for pt, ps in stats.pools.items()}
        self.timeline_widget.set_pulls(all_five, hard_pity_limits=limits, max_rows=8)
