"""欧非鉴定报告页面：血统 Hero 卡、四维雷达与细项条、历史走势与战报导出。"""

from __future__ import annotations

from datetime import datetime
from html import escape as html_escape
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
)

from stella_gacha.analytics.share_card import ShareCardRenderer
from stella_gacha.paths import sanitize_filename_token
from stella_gacha.ui.pages.dashboard import GRADE_COLORS
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.charts import FluentChartCanvas
from stella_gacha.ui.widgets.kpi_card import BadgeLabel
from stella_gacha.ui.widgets.starlight_art import (
    DimensionScoreRow,
    ShareCardPreviewDialog,
    StarlightCrestWidget,
    StarlightHeroBanner,
    copy_pil_image_to_clipboard,
)


class LuckReportInterface(ScrollArea):
    """账号欧非鉴定与战报预览/导出页。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._scale = 1.0
        self._last_exported_png: Path | None = None
        self.setObjectName("luck_report_interface")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(28, 20, 28, 24)
        root.setSpacing(16)

        head = QHBoxLayout()
        head.addWidget(TitleLabel("欧非报告", container))
        head.addStretch(1)

        head.addWidget(CaptionLabel("隐藏 UID", container))
        self.hide_uid_switch = SwitchButton(container)
        self.hide_uid_switch.setChecked(self.state.get_hide_uid())
        self.hide_uid_switch.checkedChanged.connect(self.state.set_hide_uid)
        head.addWidget(self.hide_uid_switch)

        self.open_dir_btn = PushButton(FluentIcon.FOLDER, "目录", container)
        self.open_dir_btn.clicked.connect(self._on_open_exports_dir)
        head.addWidget(self.open_dir_btn)

        self.preview_png_btn = PushButton(FluentIcon.VIEW, "预览", container)
        self.preview_png_btn.clicked.connect(self._on_preview_png)
        head.addWidget(self.preview_png_btn)

        self.copy_png_btn = PushButton(FluentIcon.COPY, "复制战报", container)
        self.copy_png_btn.setToolTip("直接将高清战报图复制到剪贴板，Ctrl+V 即可发送")
        self.copy_png_btn.clicked.connect(self._on_copy_png)
        head.addWidget(self.copy_png_btn)

        self.export_png_btn = PrimaryPushButton(FluentIcon.PHOTO, "导出战报", container)
        self.export_png_btn.clicked.connect(self._on_export_png)
        head.addWidget(self.export_png_btn)
        root.addLayout(head)

        # Hero 卡片
        self.hero_banner = StarlightHeroBanner(container)
        h_outer = QVBoxLayout(self.hero_banner)
        h_outer.setContentsMargins(22, 18, 22, 18)
        h_outer.setSpacing(12)

        hero_top = QHBoxLayout()
        hero_top.setSpacing(18)

        self.grade_crest = StarlightCrestWidget(size=108, parent=self.hero_banner)
        hero_top.addWidget(self.grade_crest)

        title_col = QVBoxLayout()
        title_col.setSpacing(8)
        title_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.title_lbl = TitleLabel("尚未启程", self.hero_banner)
        title_col.addWidget(self.title_lbl)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        self.beat_badge = BadgeLabel(
            "超越 50.0%",
            bg_rgba="rgba(139,92,246,42)",
            fg_hex="#A78BFA",
            border_rgba="rgba(139,92,246,140)",
            parent=self.hero_banner,
        )
        self.conf_badge = BadgeLabel(
            "无样本",
            bg_rgba="rgba(148,163,184,36)",
            fg_hex="#94A3B8",
            border_rgba="rgba(148,163,184,100)",
            parent=self.hero_banner,
        )
        badge_row.addWidget(self.beat_badge)
        badge_row.addWidget(self.conf_badge)
        badge_row.addStretch(1)
        title_col.addLayout(badge_row)
        hero_top.addLayout(title_col, stretch=1)

        score_col = QVBoxLayout()
        score_col.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.score_lbl = QLabel("50.0 / 100", self.hero_banner)
        self.score_lbl.setProperty("_stella_skip_auto_scale", True)
        self.score_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.score_sub_lbl = CaptionLabel("", self.hero_banner)
        self.score_sub_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        score_col.addWidget(self.score_lbl)
        score_col.addWidget(self.score_sub_lbl)
        hero_top.addLayout(score_col)
        h_outer.addLayout(hero_top)

        self.summary_lbl = BodyLabel("", self.hero_banner)
        self.summary_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.summary_lbl.setWordWrap(True)
        h_outer.addWidget(self.summary_lbl)
        root.addWidget(self.hero_banner)

        # 中部：左雷达 + 右细项
        mid_row = QHBoxLayout()
        mid_row.setSpacing(14)

        radar_card = CardWidget(container)
        rl = QVBoxLayout(radar_card)
        rl.setContentsMargins(16, 14, 16, 14)
        rl.addWidget(SubtitleLabel("四维雷达", radar_card))
        self.radar_chart = FluentChartCanvas(min_height=280, parent=radar_card)
        rl.addWidget(self.radar_chart)
        mid_row.addWidget(radar_card, stretch=5)

        dims_card = CardWidget(container)
        dl = QVBoxLayout(dims_card)
        dl.setContentsMargins(18, 16, 18, 16)
        dl.setSpacing(12)
        dl.addWidget(SubtitleLabel("维度评分", dims_card))
        self.dim_gold = DimensionScoreRow("出金频率", "45%", "#8B5CF6", "#F6C85F", dims_card)
        self.dim_up = DimensionScoreRow("定向不歪", "30%", "#10B981", "#34D399", dims_card)
        self.dim_pity = DimensionScoreRow("避保底力", "15%", "#0EA5E9", "#38BDF8", dims_card)
        self.dim_four = DimensionScoreRow("四星手气", "10%", "#A855F7", "#F472B6", dims_card)
        for row in (self.dim_gold, self.dim_up, self.dim_pity, self.dim_four):
            dl.addWidget(row)
        dl.addStretch(1)
        mid_row.addWidget(dims_card, stretch=5)
        root.addLayout(mid_row)

        # 走势
        trend_card = CardWidget(container)
        tl = QVBoxLayout(trend_card)
        tl.setContentsMargins(16, 14, 16, 12)
        tl.addWidget(SubtitleLabel("历史走势", trend_card))
        self.trend_chart = FluentChartCanvas(min_height=230, parent=trend_card)
        tl.addWidget(self.trend_chart)
        root.addWidget(trend_card)

        # 底部：高光 + 建议
        diag_row = QHBoxLayout()
        diag_row.setSpacing(14)

        hl_card = CardWidget(container)
        self._hl_card = hl_card
        hl_layout = QVBoxLayout(hl_card)
        hl_layout.setContentsMargins(18, 16, 18, 16)
        hl_layout.setSpacing(8)
        hl_title = SubtitleLabel("高光时刻", hl_card)
        hl_title.setStyleSheet("color: #F59E0B;")
        hl_layout.addWidget(hl_title)
        self.highlights_box = QVBoxLayout()
        self.highlights_box.setSpacing(6)
        hl_layout.addLayout(self.highlights_box)
        hl_layout.addStretch(1)
        diag_row.addWidget(hl_card, stretch=1)

        adv_card = CardWidget(container)
        self._adv_card = adv_card
        adv_layout = QVBoxLayout(adv_card)
        adv_layout.setContentsMargins(18, 16, 18, 16)
        adv_layout.setSpacing(8)
        adv_title = SubtitleLabel("保底建议", adv_card)
        adv_title.setStyleSheet("color: #38BDF8;")
        adv_layout.addWidget(adv_title)
        self.advice_box = QVBoxLayout()
        self.advice_box.setSpacing(6)
        adv_layout.addLayout(self.advice_box)
        adv_layout.addStretch(1)
        diag_row.addWidget(adv_card, stretch=1)

        root.addLayout(diag_row)
        root.addStretch(1)

        self.state.data_changed.connect(self.refresh)
        self.state.theme_changed.connect(lambda _mode: self.refresh())
        self.state.hide_uid_changed.connect(self._sync_hide_uid_switch)
        self.refresh()

    def apply_scale(self, ratio: float) -> None:
        self._scale = ratio

    def _sync_hide_uid_switch(self, hide: bool) -> None:
        if self.hide_uid_switch.isChecked() != hide:
            self.hide_uid_switch.setChecked(hide)

    @staticmethod
    def _clear_vbox(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def refresh(self) -> None:
        report = self.state.current_report
        accent = GRADE_COLORS.get(report.grade, "#8B5CF6")
        r = self._scale

        self.hero_banner.set_grade_accent(report.grade)
        self.grade_crest.set_grade(report.grade)
        self.title_lbl.setText(report.title)
        self.beat_badge.setText(f"超越 {report.beat_percent:.1f}%")
        self.conf_badge.setText(report.confidence_level)

        score_px = max(22, round(34 * r))
        self.score_lbl.setText(f"{report.composite_score:.1f} / 100")
        self.score_lbl.setStyleSheet(
            f"font-size: {score_px}px; font-weight: 800; color: {accent};"
        )
        self.score_sub_lbl.setText(f"原始 {report.raw_score:.1f} · {report.simulations:,} 次模拟")
        self.summary_lbl.setText(report.summary_comment)

        dims = report.dimensions
        self.radar_chart.draw_luck_radar(dims, accent_hex=accent)
        self.dim_gold.set_score(dims.gold_frequency)
        self.dim_up.set_score(dims.rate_up_accuracy)
        self.dim_pity.set_score(dims.pity_avoidance)
        self.dim_four.set_score(dims.four_star_luck)
        self.trend_chart.draw_luck_trend(self.state.list_snapshots())

        body_px = max(10, round(14 * r))
        self._clear_vbox(self.highlights_box)
        for text in report.highlights:
            lbl = BodyLabel(f"· {text}", self._hl_card)
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setWordWrap(True)
            f = lbl.font()
            f.setPixelSize(body_px)
            lbl.setFont(f)
            self.highlights_box.addWidget(lbl)

        self._clear_vbox(self.advice_box)
        for text in report.pity_advice:
            lbl = BodyLabel(f"· {text}", self._adv_card)
            lbl.setTextFormat(Qt.TextFormat.PlainText)
            lbl.setWordWrap(True)
            f = lbl.font()
            f.setPixelSize(body_px)
            lbl.setFont(f)
            self.advice_box.addWidget(lbl)

    def _on_preview_png(self) -> None:
        dlg = ShareCardPreviewDialog(
            self.state.current_report,
            self.state.current_account,
            self.window(),
            hide_uid=self.state.get_hide_uid(),
        )
        if dlg.exec():
            self._on_export_png(pre_rendered=dlg.rendered_image)

    def _on_copy_png(self) -> None:
        try:
            img = ShareCardRenderer().render(
                self.state.current_report,
                account=self.state.current_account,
                hide_uid=self.state.get_hide_uid(),
            )
            if copy_pil_image_to_clipboard(img):
                InfoBar.success(
                    title="战报已复制",
                    content="可直接 Ctrl+V 粘贴到聊天窗口",
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=2800,
                    parent=self.window(),
                )
        except Exception as exc:
            InfoBar.error(
                title="复制失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _on_export_png(
        self, _checked: bool = False, *, pre_rendered: Image.Image | None = None
    ) -> None:
        acc = self.state.current_account
        hide_uid = self.state.get_hide_uid()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_uid = sanitize_filename_token(acc.uid)
        default_file = self.state.paths.exports_dir / f"stella_luck_{safe_uid}_{stamp}.png"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "导出战报 PNG", str(default_file), "PNG 图片 (*.png)"
        )
        if not out_path:
            return
        try:
            if pre_rendered is not None:
                saved = ShareCardRenderer.save_image(pre_rendered, out_path)
            else:
                saved = ShareCardRenderer().render_to_file(
                    self.state.current_report,
                    out_path,
                    account=acc,
                    hide_uid=hide_uid,
                )
            self._last_exported_png = saved
            InfoBar.success(
                title="战报已导出",
                content=html_escape(saved.name),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="导出失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_open_exports_dir(self) -> None:
        target = (
            self._last_exported_png.parent
            if self._last_exported_png is not None and self._last_exported_png.exists()
            else self.state.paths.exports_dir
        )
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
