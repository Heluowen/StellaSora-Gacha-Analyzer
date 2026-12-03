"""《星塔旅人》星辉视觉组件库：自定义 QPainter 艺术徽章、极光横幅、发光保底条与战报预览弹窗。"""

from __future__ import annotations

import math
from pathlib import Path

from PIL.ImageQt import ImageQt
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    MessageBoxBase,
    StrongBodyLabel,
    SubtitleLabel,
    isDarkTheme,
)

from stella_gacha.analytics.luck_engine import LuckReport
from stella_gacha.analytics.share_card import ShareCardRenderer
from stella_gacha.models.schema import Account

GRADE_PALETTES: dict[str, tuple[str, str]] = {
    "EX": ("#FFD166", "#F472B6"),
    "S": ("#F6C85F", "#F59E0B"),
    "A": ("#38BDF8", "#818CF8"),
    "B": ("#A78BFA", "#6366F1"),
    "C": ("#FB923C", "#F59E0B"),
    "D": ("#F87171", "#EF4444"),
    "-": ("#94A3B8", "#64748B"),
}


def _four_point_star_polygon(
    cx: float, cy: float, outer: float, inner_ratio: float = 0.26
) -> QPolygonF:
    inner = outer * inner_ratio
    pts = [
        QPointF(cx, cy - outer),
        QPointF(cx + inner, cy - inner),
        QPointF(cx + outer, cy),
        QPointF(cx + inner, cy + inner),
        QPointF(cx, cy + outer),
        QPointF(cx - inner, cy + inner),
        QPointF(cx - outer, cy),
        QPointF(cx - inner, cy - inner),
    ]
    return QPolygonF(pts)


def build_starlight_app_icon(icon_path: Path | None = None) -> QIcon:
    """优先加载内置多分辨率星辉 .ico 图标，缺失时回退为 QPainter 矢量图标。"""
    if icon_path is not None and icon_path.exists():
        loaded = QIcon(str(icon_path))
        if not loaded.isNull():
            return loaded

    size = 64
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    bg_grad = QLinearGradient(0, 0, size, size)
    bg_grad.setColorAt(0.0, QColor("#1E1B4B"))
    bg_grad.setColorAt(0.55, QColor("#4C1D95"))
    bg_grad.setColorAt(1.0, QColor("#7C3AED"))

    path = QPainterPath()
    path.addRoundedRect(QRectF(2, 2, size - 4, size - 4), 16, 16)
    painter.fillPath(path, bg_grad)
    painter.setPen(QPen(QColor(246, 200, 95, 190), 2.0))
    painter.drawPath(path)

    # 中心柔光
    glow = QRadialGradient(32, 32, 24)
    glow.setColorAt(0.0, QColor(255, 215, 115, 160))
    glow.setColorAt(1.0, QColor(255, 215, 115, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.fillRect(QRectF(4, 4, 56, 56), glow)

    # 主四角星芒 + 伴星
    star_grad = QLinearGradient(16, 12, 48, 52)
    star_grad.setColorAt(0.0, QColor("#FFF7CC"))
    star_grad.setColorAt(0.5, QColor("#F6C85F"))
    star_grad.setColorAt(1.0, QColor("#F472B6"))
    painter.setBrush(QBrush(star_grad))
    painter.drawPolygon(_four_point_star_polygon(30, 34, 19, 0.28))

    painter.setBrush(QColor(255, 255, 255, 230))
    painter.drawPolygon(_four_point_star_polygon(46, 18, 7, 0.28))
    painter.end()
    return QIcon(pix)


class StarlightCrestWidget(QWidget):
    """自定义抗锯齿八边形星辉血统评级徽章。"""

    def __init__(self, *, size: int = 108, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._grade = "-"
        self.setFixedSize(size, size)

    def set_grade(self, grade: str) -> None:
        self._grade = grade
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h / 2.0
        primary_hex, secondary_hex = GRADE_PALETTES.get(self._grade, GRADE_PALETTES["-"])
        primary = QColor(primary_hex)
        secondary = QColor(secondary_hex)
        dark = isDarkTheme()

        # 外围星辉柔光
        glow = QRadialGradient(cx, cy, w * 0.50)
        glow_c = QColor(primary)
        glow_c.setAlpha(95 if dark else 68)
        glow.setColorAt(0.0, glow_c)
        glow.setColorAt(1.0, QColor(primary.red(), primary.green(), primary.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QRectF(0, 0, w, h))

        def octagon(radius: float) -> QPolygonF:
            pts = [
                QPointF(
                    cx + radius * math.cos(math.radians(22.5 + i * 45.0)),
                    cy + radius * math.sin(math.radians(22.5 + i * 45.0)),
                )
                for i in range(8)
            ]
            return QPolygonF(pts)

        # 外盾
        border_grad = QLinearGradient(0, 0, w, h)
        border_grad.setColorAt(0.0, primary)
        border_grad.setColorAt(1.0, secondary)

        outer_fill = QColor("#141936") if dark else QColor("#FFFFFF")
        p.setBrush(outer_fill)
        p.setPen(QPen(QBrush(border_grad), 2.6))
        p.drawPolygon(octagon(w * 0.41))

        # 内盾
        inner_fill = QColor("#1C234A") if dark else QColor("#F5F7FF")
        inner_border = QColor(secondary)
        inner_border.setAlpha(140)
        p.setBrush(inner_fill)
        p.setPen(QPen(inner_border, 1.4))
        p.drawPolygon(octagon(w * 0.345))

        # 上下微星点
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(primary)
        p.drawEllipse(QPointF(cx, cy - w * 0.27), 2.3, 2.3)
        p.drawEllipse(QPointF(cx, cy + w * 0.27), 2.3, 2.3)

        # 评级大字
        font_px = int(w * (0.31 if len(self._grade) <= 1 else 0.25))
        grade_font = QFont("Segoe UI", -1, QFont.Weight.Black)
        grade_font.setPixelSize(font_px)
        p.setFont(grade_font)
        p.setPen(primary)
        p.drawText(QRectF(0, h * 0.14, w, h * 0.56), Qt.AlignmentFlag.AlignCenter, self._grade)

        # 底部 RANK 铭文
        rank_font = QFont("Segoe UI", -1, QFont.Weight.DemiBold)
        rank_font.setPixelSize(max(9, int(w * 0.095)))
        rank_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.5)
        p.setFont(rank_font)
        p.setPen(QColor("#B8C5EE") if dark else QColor("#64748B"))
        p.drawText(QRectF(0, h * 0.62, w, h * 0.18), Qt.AlignmentFlag.AlignCenter, "RANK")


class StarlightHeroBanner(QWidget):
    """星辉极光渐变 Hero 艺术卡片容器（自适应深空星辉 / 晴空晨星双主题）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent_hex = "#8B5CF6"
        self._secondary_hex = "#F6C85F"
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def set_grade_accent(self, grade: str) -> None:
        primary, secondary = GRADE_PALETTES.get(grade, GRADE_PALETTES["B"])
        self._accent_hex = primary
        self._secondary_hex = secondary
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        radius = 18.0
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        p.save()
        p.setClipPath(clip)

        dark = isDarkTheme()
        accent = QColor(self._accent_hex)
        secondary = QColor(self._secondary_hex)

        # 底色渐变
        bg = QLinearGradient(0, 0, rect.width(), rect.height())
        if dark:
            bg.setColorAt(0.0, QColor("#151B3A"))
            bg.setColorAt(0.55, QColor("#1D1E48"))
            bg.setColorAt(1.0, QColor("#131833"))
        else:
            bg.setColorAt(0.0, QColor("#FFFFFF"))
            bg.setColorAt(0.55, QColor("#F3F1FF"))
            bg.setColorAt(1.0, QColor("#EDF5FF"))
        p.fillRect(rect, bg)

        # 左上主题柔光极光
        g1 = QRadialGradient(rect.width() * 0.14, rect.height() * 0.25, rect.width() * 0.42)
        c1 = QColor(accent)
        c1.setAlpha(62 if dark else 45)
        g1.setColorAt(0.0, c1)
        g1.setColorAt(1.0, QColor(c1.red(), c1.green(), c1.blue(), 0))
        p.fillRect(rect, g1)

        # 右下伴随极光
        g2 = QRadialGradient(rect.width() * 0.88, rect.height() * 0.82, rect.width() * 0.36)
        c2 = QColor(secondary)
        c2.setAlpha(46 if dark else 34)
        g2.setColorAt(0.0, c2)
        g2.setColorAt(1.0, QColor(c2.red(), c2.green(), c2.blue(), 0))
        p.fillRect(rect, g2)

        # 中右留白区细腻几何星轨与四角星芒点缀（避开右侧数值与控件）
        orbit_cx = rect.width() * 0.67
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 38 if dark else 46), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(orbit_cx, 18), 86, 86)
        p.drawEllipse(QPointF(orbit_cx, 18), 126, 126)

        p.setPen(Qt.PenStyle.NoPen)
        star_col = QColor(accent)
        star_col.setAlpha(145 if dark else 125)
        p.setBrush(star_col)
        p.drawPolygon(_four_point_star_polygon(orbit_cx + 18, 28, 9.0, 0.25))
        sub_star = (
            QColor(255, 255, 255, 110)
            if dark
            else QColor(secondary.red(), secondary.green(), secondary.blue(), 120)
        )
        p.setBrush(sub_star)
        p.drawPolygon(_four_point_star_polygon(orbit_cx - 18, 46, 5.0, 0.25))
        p.drawPolygon(_four_point_star_polygon(rect.width() * 0.52, 22, 4.5, 0.25))

        # 顶部高光细线
        p.setPen(QPen(QColor(255, 255, 255, 42 if dark else 180), 1.0))
        p.drawLine(QPointF(radius, 2.0), QPointF(rect.width() - radius, 2.0))
        p.restore()

        # 发光渐变描边
        border_grad = QLinearGradient(0, 0, rect.width(), rect.height())
        b1 = QColor(accent)
        b1.setAlpha(135 if dark else 125)
        b2 = QColor(secondary)
        b2.setAlpha(90 if dark else 95)
        border_grad.setColorAt(0.0, b1)
        border_grad.setColorAt(1.0, b2)
        p.setPen(QPen(QBrush(border_grad), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, radius, radius)


class GlowPityBar(QWidget):
    """自定义发光渐变保底进度条（支持关键刻度线与接近保底高亮）。"""

    def __init__(
        self,
        *,
        start_hex: str = "#8B5CF6",
        end_hex: str = "#F6C85F",
        ticks: tuple[int, ...] = (),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._start_hex = start_hex
        self._end_hex = end_hex
        self._ticks = ticks
        self._value = 0
        self._maximum = 160
        self.setFixedHeight(16)

    def set_range_and_value(self, value: int, maximum: int) -> None:
        self._maximum = max(1, maximum)
        self._value = max(0, min(value, self._maximum))
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = float(self.width()), float(self.height())
        track_h = 12.0
        y0 = (h - track_h) / 2.0
        r = track_h / 2.0
        dark = isDarkTheme()

        # 背景轨道
        track_rect = QRectF(0.0, y0, w, track_h)
        p.setPen(QPen(QColor(148, 163, 210, 62 if dark else 90), 1.0))
        p.setBrush(QColor(12, 16, 38, 185) if dark else QColor(226, 232, 240, 210))
        p.drawRoundedRect(track_rect, r, r)

        # 渐变填充
        ratio = self._value / float(self._maximum)
        if ratio > 0.0:
            fill_w = max(track_h, w * ratio)
            fill_rect = QRectF(0.0, y0, min(w, fill_w), track_h)
            grad = QLinearGradient(0, 0, fill_rect.width(), 0)
            grad.setColorAt(0.0, QColor(self._start_hex))
            grad.setColorAt(1.0, QColor(self._end_hex))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(grad))
            p.drawRoundedRect(fill_rect, r, r)

            # 末端微光高光点
            tip_x = min(w - r, fill_rect.right() - r)
            p.setBrush(QColor(255, 255, 255, 165))
            p.drawEllipse(QPointF(tip_x, y0 + r), 2.5, 2.5)

        # 关键刻度线（如 120 抽节点）
        if self._ticks:
            p.setPen(QPen(QColor(255, 255, 255, 105 if dark else 140), 1.2))
            for tick in self._ticks:
                if 0 < tick < self._maximum:
                    tx = w * (tick / float(self._maximum))
                    p.drawLine(QPointF(tx, y0 + 2.0), QPointF(tx, y0 + track_h - 2.0))


class DimensionScoreRow(QWidget):
    """四维欧气细项进度条行（维度名 + 评价徽标 + 发光进度条 + 分数）。"""

    def __init__(
        self,
        title: str,
        weight_hint: str,
        start_hex: str,
        end_hex: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.title_lbl = StrongBodyLabel(title, self)
        self.weight_lbl = CaptionLabel(weight_hint, self)
        self.tier_lbl = CaptionLabel("平稳", self)
        self.score_lbl = BodyLabel("50.0", self)
        self.score_lbl.setStyleSheet(f"font-weight: 700; color: {end_hex};")

        top.addWidget(self.title_lbl)
        top.addWidget(self.weight_lbl)
        top.addStretch(1)
        top.addWidget(self.tier_lbl)
        top.addWidget(self.score_lbl)
        layout.addLayout(top)

        self.bar = GlowPityBar(start_hex=start_hex, end_hex=end_hex, ticks=(50,), parent=self)
        layout.addWidget(self.bar)

    def set_score(self, score: float) -> None:
        self.bar.set_range_and_value(round(score), 100)
        self.score_lbl.setText(f"{score:.1f}")
        if score >= 80.0:
            tier, col = "极欧", "#34D399"
        elif score >= 60.0:
            tier, col = "顺手", "#38BDF8"
        elif score >= 40.0:
            tier, col = "平稳", "#A78BFA"
        else:
            tier, col = "偏非", "#F87171"
        self.tier_lbl.setText(f"· {tier}  ")
        self.tier_lbl.setStyleSheet(f"color: {col}; font-weight: 600;")


class StepGuideBanner(CardWidget):
    """采集中心顶部三步可视化流程指引条。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 14, 20, 14)
        row.setSpacing(14)

        steps = [
            ("01", "打开游戏招募记录", "在《星塔旅人》中打开一次招募历史页面以刷新缓存", "#8B5CF6"),
            ("02", "自动读取脱敏链接", "只读副本提取最新链接，authkey 全程仅存内存", "#38BDF8"),
            ("03", "增量去重入库分析", "命中历史锚点提前早停，实时生成欧非报告与战报", "#F59E0B"),
        ]
        for idx, (num, title, desc, color) in enumerate(steps):
            step_box = QHBoxLayout()
            step_box.setSpacing(10)

            num_lbl = QLabel(num, self)
            num_lbl.setFixedSize(34, 34)
            num_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            num_lbl.setStyleSheet(
                f"""
                QLabel {{
                    background-color: {color};
                    color: #FFFFFF;
                    border-radius: 17px;
                    font-weight: 800;
                    font-size: 13px;
                }}
                """
            )
            step_box.addWidget(num_lbl)

            text_col = QVBoxLayout()
            text_col.setSpacing(2)
            text_col.addWidget(StrongBodyLabel(title, self))
            desc_lbl = CaptionLabel(desc, self)
            desc_lbl.setWordWrap(True)
            text_col.addWidget(desc_lbl)
            step_box.addLayout(text_col, stretch=1)
            row.addLayout(step_box, stretch=1)

            if idx < len(steps) - 1:
                arrow = BodyLabel("›", self)
                arrow.setStyleSheet("font-size: 22px; color: #64748B; font-weight: 700;")
                row.addWidget(arrow)


class ShareCardPreviewDialog(MessageBoxBase):
    """内置高清 PNG 战报长图实时预览弹窗（满意可直接保存）。"""

    def __init__(
        self,
        report: LuckReport,
        account: Account,
        parent: QWidget | None = None,
        *,
        hide_uid: bool = False,
    ) -> None:
        super().__init__(parent)
        self.title_lbl = SubtitleLabel("星辉高清战报长图预览", self)
        self.viewLayout.addWidget(self.title_lbl)
        privacy_tip = CaptionLabel(
            "隐私提示：当前已隐藏 UID，可安心公开分享。"
            if hide_uid
            else (
                "隐私提示：战报右上角包含您的账号 UID 与昵称，"
                "公开分享前可在报告页开启「隐藏 UID」。"
            ),
            self,
        )
        self.viewLayout.addWidget(privacy_tip)

        pil_img = ShareCardRenderer().render(
            report, account=account, hide_uid=hide_uid
        ).convert("RGBA")
        # 持有渲染结果供“导出保存 PNG”直接复用，避免二次渲染并防止 Qt 底层缓冲回收
        self.rendered_image = pil_img
        self._qimage = ImageQt(pil_img)
        pixmap = QPixmap.fromImage(self._qimage)
        scaled = pixmap.scaledToWidth(560, Qt.TransformationMode.SmoothTransformation)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setMinimumSize(600, 520)
        scroll.setStyleSheet(
            "QScrollArea { border: 1px solid rgba(148,163,210,60); border-radius: 12px; }"
        )

        img_lbl = QLabel(scroll)
        img_lbl.setPixmap(scaled)
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(img_lbl)
        self.viewLayout.addWidget(scroll)

        self.yesButton.setText("导出保存 PNG")
        self.cancelButton.setText("关闭预览")
        self.widget.setMinimumWidth(640)
