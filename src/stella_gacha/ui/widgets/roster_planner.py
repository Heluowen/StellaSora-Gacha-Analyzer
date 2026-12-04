"""卡池分析专属可视化组件：五星持有汇总墙（头像 + 抽取次数）与离线抽数/保底规划器。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    PushButton,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
)

from stella_gacha.analytics.stats import FiveStarPull, PoolStats
from stella_gacha.models.schema import ItemType, PityResetMode, PoolRule
from stella_gacha.ui.widgets.item_avatar import get_item_avatar_pixmap
from stella_gacha.ui.widgets.kpi_card import BadgeLabel


@dataclass(frozen=True)
class RosterEntry:
    """单个五星旅人/秘纹在当前卡池的汇总统计。"""

    item_name: str
    item_type: ItemType
    count: int
    pulls_list: tuple[int, ...]
    avg_pulls: float
    any_rate_up: bool | None
    latest_pulled_at: str


def aggregate_five_star_roster(pulls: Sequence[FiveStarPull]) -> list[RosterEntry]:
    """将五星出货序列按名称归并，按持有次数降序、最近出货时间降序排列。"""
    grouped: dict[str, list[FiveStarPull]] = {}
    for p in pulls:
        grouped.setdefault(p.item_name, []).append(p)

    entries: list[RosterEntry] = []
    for name, items in grouped.items():
        ordered = sorted(items, key=lambda x: (x.pulled_at, x.pull_index), reverse=True)
        intervals = tuple(x.pulls_since_last_5star for x in ordered)
        avg = sum(intervals) / float(len(intervals))
        rate_flags = {x.is_rate_up for x in ordered if x.is_rate_up is not None}
        if True in rate_flags:
            up_flag: bool | None = True
        elif False in rate_flags:
            up_flag = False
        else:
            up_flag = None
        entries.append(
            RosterEntry(
                item_name=name,
                item_type=ordered[0].item_type,
                count=len(ordered),
                pulls_list=intervals,
                avg_pulls=avg,
                any_rate_up=up_flag,
                latest_pulled_at=ordered[0].pulled_at,
            )
        )

    entries.sort(key=lambda e: (-e.count, e.latest_pulled_at), reverse=False)
    # 同次数内按最新时间降序
    entries.sort(key=lambda e: (e.count, e.latest_pulled_at), reverse=True)
    return entries


class FiveStarRosterWallWidget(QWidget):
    """五星持有汇总墙：以高清圆形头像 + 持有次数角标 + 均抽展示当前卡池全部五星。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0
        self._last_pulls: list[FiveStarPull] = []
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(10)

    def apply_scale(self, ratio: float) -> None:
        if abs(self._scale - ratio) < 0.005:
            return
        self._scale = ratio
        self.set_pulls(self._last_pulls)

    def _clear(self) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def set_pulls(self, pulls: Sequence[FiveStarPull]) -> None:
        self._last_pulls = list(pulls)
        self._clear()
        r = self._scale

        entries = aggregate_five_star_roster(pulls)
        if not entries:
            empty = CaptionLabel("当前卡池暂无五星记录", self)
            empty.setContentsMargins(4, round(6 * r), 4, round(6 * r))
            self._grid.addWidget(empty, 0, 0)
            return

        cols = 4 if r <= 1.25 else 3
        avatar_sz = max(30, round(40 * r))
        name_px = max(10, round(13 * r))
        cap_px = max(9, round(11 * r))

        for idx, entry in enumerate(entries):
            tile = QWidget(self)
            tile.setObjectName("rosterTile")
            tile.setStyleSheet(
                f"""
                QWidget#rosterTile {{
                    background-color: rgba(139, 92, 246, 16);
                    border: 1px solid rgba(139, 92, 246, 52);
                    border-radius: {max(8, round(12 * r))}px;
                }}
                QWidget#rosterTile:hover {{
                    background-color: rgba(139, 92, 246, 30);
                    border-color: rgba(167, 139, 250, 120);
                }}
                """
            )
            pulls_detail = " / ".join(f"{n}抽" for n in entry.pulls_list[:10])
            if len(entry.pulls_list) > 10:
                pulls_detail += " …"
            tile.setToolTip(
                f"{entry.item_name} · 共 {entry.count} 次 · 均 {entry.avg_pulls:.1f} 抽\n"
                f"出金记录：{pulls_detail}"
            )

            hl = QHBoxLayout(tile)
            hl.setContentsMargins(round(10 * r), round(8 * r), round(10 * r), round(8 * r))
            hl.setSpacing(round(9 * r))

            avatar_lbl = QLabel(tile)
            avatar_lbl.setProperty("_stella_skip_auto_scale", True)
            avatar_lbl.setFixedSize(avatar_sz, avatar_sz)
            avatar_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            avatar_lbl.setPixmap(
                get_item_avatar_pixmap(
                    entry.item_name,
                    size=avatar_sz,
                    item_type=entry.item_type,
                    rarity=5,
                    is_rate_up=entry.any_rate_up,
                )
            )
            hl.addWidget(avatar_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

            info_col = QVBoxLayout()
            info_col.setContentsMargins(0, 0, 0, 0)
            info_col.setSpacing(2)

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(6)
            name_lbl = StrongBodyLabel(entry.item_name, tile)
            name_lbl.setTextFormat(Qt.TextFormat.PlainText)
            nf = name_lbl.font()
            nf.setPixelSize(name_px)
            name_lbl.setFont(nf)
            top_row.addWidget(name_lbl, stretch=1)

            if entry.any_rate_up is True:
                c_bg, c_fg, c_bd = (
                    "rgba(246,200,95,42)",
                    "#F59E0B",
                    "rgba(246,200,95,150)",
                )
            elif entry.any_rate_up is False:
                c_bg, c_fg, c_bd = (
                    "rgba(248,113,113,38)",
                    "#F87171",
                    "rgba(248,113,113,135)",
                )
            else:
                c_bg, c_fg, c_bd = (
                    "rgba(96,165,250,38)",
                    "#60A5FA",
                    "rgba(96,165,250,130)",
                )
            cnt_badge = BadgeLabel(
                f"×{entry.count}",
                bg_rgba=c_bg,
                fg_hex=c_fg,
                border_rgba=c_bd,
                parent=tile,
            )
            cnt_badge.apply_scale(r * 0.92)
            top_row.addWidget(cnt_badge, 0, Qt.AlignmentFlag.AlignVCenter)
            info_col.addLayout(top_row)

            sub_lbl = CaptionLabel(f"均 {entry.avg_pulls:.1f} 抽", tile)
            sf = sub_lbl.font()
            sf.setPixelSize(cap_px)
            sub_lbl.setFont(sf)
            info_col.addWidget(sub_lbl)

            hl.addLayout(info_col, stretch=1)
            self._grid.addWidget(tile, idx // cols, idx % cols)

        for c in range(cols):
            self._grid.setColumnStretch(c, 1)


@dataclass(frozen=True)
class PullPlanSummary:
    """离线抽数与保底/井规划测算结果。"""

    available_pulls: int
    remainder_stones: int
    needed_hard_pity: int
    gap_hard_pity: int
    stones_for_hard_pity: int
    needed_spark: int | None
    gap_spark: int | None
    stones_for_spark: int | None
    target_label: str
    target_hit_probability: float


def _prob_any_5star_rate_up_markov(
    *,
    available_pulls: int,
    start_pity: int,
    hard_pity: int,
    p5: float,
    up_share: float,
) -> float:
    """当硬保底按 ANY_5STAR 重置时，用精确 1D 马尔可夫链计算 N 抽内至少出 1 个 UP 的概率。"""
    if available_pulls <= 0:
        return 0.0
    n = min(available_pulls, 500)
    p5 = max(0.0, min(1.0, p5))
    up_share = max(0.0, min(1.0, up_share))
    p_off = p5 * (1.0 - up_share)
    p_miss = max(0.0, 1.0 - p5)

    limit = max(1, hard_pity)
    init_pity = max(0, min(limit - 1, start_pity))
    dp = [0.0] * limit
    dp[init_pity] = 1.0

    for _ in range(n):
        nxt = [0.0] * limit
        for k, prob in enumerate(dp):
            if prob <= 1e-15:
                continue
            if k + 1 >= limit:
                # 触发硬保底：必出 5★，其中 (1 - up_share) 歪且保底清零
                nxt[0] += prob * (1.0 - up_share)
            else:
                nxt[k + 1] += prob * p_miss
                nxt[0] += prob * p_off
        dp = nxt
    miss_prob = max(0.0, min(1.0, sum(dp)))
    return max(0.0, min(1.0, 1.0 - miss_prob))


def compute_pull_plan(
    *,
    stones: int,
    tickets: int,
    per_pull: int,
    pool_stats: PoolStats,
    rule: PoolRule,
) -> PullPlanSummary:
    """结合当前账号真实已垫抽数与预算，纯离线精确测算保底/井缺口与出目标五星概率。"""
    unit = max(1, per_pull)
    safe_stones = max(0, stones)
    safe_tickets = max(0, tickets)
    stone_pulls = safe_stones // unit
    rem_stones = safe_stones % unit
    available = safe_tickets + stone_pulls

    need_pity = max(0, pool_stats.remaining_to_hard_pity)
    gap_pity = max(0, need_pity - available)
    stones_pity = max(0, gap_pity * unit - rem_stones) if gap_pity > 0 else 0

    need_spark: int | None = None
    gap_spark: int | None = None
    stones_spark: int | None = None
    if rule.spark_threshold is not None:
        cur_spark = (
            pool_stats.active_spark.pulls_in_banner
            if pool_stats.active_spark is not None
            else 0
        )
        need_spark = max(0, rule.spark_threshold - cur_spark)
        gap_spark = max(0, need_spark - available)
        stones_spark = max(0, gap_spark * unit - rem_stones) if gap_spark > 0 else 0

    p5 = max(0.0, min(1.0, rule.rates.get(5, 0.0)))
    if rule.rate_up_share_5star is not None:
        target_label = "至少 1 个当期 UP 五星"
        up_share = max(0.0, min(1.0, rule.rate_up_share_5star))
        guarantee_candidates: list[int] = []
        if rule.hard_pity_resets_on == PityResetMode.RATE_UP_5STAR:
            guarantee_candidates.append(need_pity)
        if need_spark is not None:
            guarantee_candidates.append(need_spark)
        guarantee_at = min(guarantee_candidates) if guarantee_candidates else None

        if available <= 0:
            prob = 0.0
        elif guarantee_at is not None and available >= guarantee_at:
            prob = 1.0
        elif rule.hard_pity_resets_on == PityResetMode.RATE_UP_5STAR:
            p_up = p5 * up_share
            prob = 1.0 - (1.0 - p_up) ** available
        else:
            prob = _prob_any_5star_rate_up_markov(
                available_pulls=available,
                start_pity=pool_stats.current_hard_pity,
                hard_pity=pool_stats.hard_pity_limit,
                p5=p5,
                up_share=up_share,
            )
    else:
        target_label = "至少 1 个五星"
        if available <= 0:
            prob = 0.0
        elif available >= need_pity:
            prob = 1.0
        else:
            prob = 1.0 - (1.0 - p5) ** available

    return PullPlanSummary(
        available_pulls=available,
        remainder_stones=rem_stones,
        needed_hard_pity=need_pity,
        gap_hard_pity=gap_pity,
        stones_for_hard_pity=stones_pity,
        needed_spark=need_spark,
        gap_spark=gap_spark,
        stones_for_spark=stones_spark,
        target_label=target_label,
        target_hit_probability=max(0.0, min(1.0, prob)),
    )


class PullPlannerCard(CardWidget):
    """可折叠离线抽数 / 保底规划卡片（输入青辉石与招募券即时测算）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pool_stats: PoolStats | None = None
        self._rule: PoolRule | None = None
        self._per_pull = 150
        self._currency_name = "青辉石"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(SubtitleLabel("抽数规划", self))
        self.head_badge = BadgeLabel(
            "结合当前真实已垫抽数测算",
            bg_rgba="rgba(56,189,248,34)",
            fg_hex="#38BDF8",
            border_rgba="rgba(56,189,248,115)",
            parent=self,
        )
        head.addWidget(self.head_badge)
        head.addStretch(1)
        self.toggle_btn = PushButton(FluentIcon.UP, "收起规划", self)
        self.toggle_btn.clicked.connect(self._on_toggle)
        head.addWidget(self.toggle_btn)
        outer.addLayout(head)

        self.body = QWidget(self)
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 2, 0, 2)
        bl.setSpacing(10)

        inp_row = QHBoxLayout()
        inp_row.setSpacing(12)
        self.stones_lbl = BodyLabel("现有青辉石", self.body)
        inp_row.addWidget(self.stones_lbl)
        self.stones_spin = SpinBox(self.body)
        self.stones_spin.setRange(0, 999_999)
        self.stones_spin.setSingleStep(150)
        self.stones_spin.setValue(4500)
        self.stones_spin.setMinimumWidth(140)
        self.stones_spin.valueChanged.connect(self._recalculate)
        inp_row.addWidget(self.stones_spin)

        inp_row.addWidget(BodyLabel("招募券 / 抽数", self.body))
        self.tickets_spin = SpinBox(self.body)
        self.tickets_spin.setRange(0, 5000)
        self.tickets_spin.setSingleStep(10)
        self.tickets_spin.setValue(10)
        self.tickets_spin.setMinimumWidth(120)
        self.tickets_spin.valueChanged.connect(self._recalculate)
        inp_row.addWidget(self.tickets_spin)

        self.available_badge = BadgeLabel(
            "可用 40 抽",
            bg_rgba="rgba(139,92,246,42)",
            fg_hex="#A78BFA",
            border_rgba="rgba(139,92,246,135)",
            parent=self.body,
        )
        inp_row.addWidget(self.available_badge)
        inp_row.addStretch(1)
        bl.addLayout(inp_row)

        res_row = QHBoxLayout()
        res_row.setSpacing(12)

        self.pity_res_lbl = BodyLabel("", self.body)
        self.pity_res_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.pity_res_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.spark_res_lbl = BodyLabel("", self.body)
        self.spark_res_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.spark_res_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.prob_res_lbl = StrongBodyLabel("", self.body)
        self.prob_res_lbl.setTextFormat(Qt.TextFormat.PlainText)

        res_row.addWidget(self.pity_res_lbl, stretch=1)
        res_row.addWidget(self.spark_res_lbl, stretch=1)
        res_row.addWidget(self.prob_res_lbl)
        bl.addLayout(res_row)

        outer.addWidget(self.body)

    def _on_toggle(self) -> None:
        expanded = self.body.isHidden()
        self.body.setVisible(expanded)
        self.toggle_btn.setIcon(FluentIcon.UP if expanded else FluentIcon.DOWN)
        self.toggle_btn.setText("收起规划" if expanded else "展开规划")

    def set_context(
        self,
        *,
        pool_stats: PoolStats,
        rule: PoolRule,
        per_pull: int,
        currency_name: str,
    ) -> None:
        self._pool_stats = pool_stats
        self._rule = rule
        self._per_pull = max(1, per_pull)
        self._currency_name = currency_name
        self.stones_lbl.setText(f"现有{currency_name}")
        self.stones_spin.setSingleStep(self._per_pull)
        self._recalculate()

    def current_plan(self) -> PullPlanSummary | None:
        if self._pool_stats is None or self._rule is None:
            return None
        return compute_pull_plan(
            stones=int(self.stones_spin.value()),
            tickets=int(self.tickets_spin.value()),
            per_pull=self._per_pull,
            pool_stats=self._pool_stats,
            rule=self._rule,
        )

    def _recalculate(self) -> None:
        plan = self.current_plan()
        if plan is None:
            return
        cur = self._currency_name
        rem_txt = f" · 余 {plan.remainder_stones} {cur}" if plan.remainder_stones > 0 else ""
        self.available_badge.setText(f"可用 {plan.available_pulls} 抽{rem_txt}")

        if plan.gap_hard_pity == 0:
            self.pity_res_lbl.setText(f"✓ 满保底：已足够（还需 {plan.needed_hard_pity} 抽）")
        else:
            self.pity_res_lbl.setText(
                f"距满保底：差 {plan.gap_hard_pity} 抽（约 {plan.stones_for_hard_pity:,} {cur}）"
            )

        if plan.needed_spark is None or plan.gap_spark is None or plan.stones_for_spark is None:
            self.spark_res_lbl.setVisible(False)
        else:
            self.spark_res_lbl.setVisible(True)
            if plan.gap_spark == 0:
                self.spark_res_lbl.setText(f"✓ 直领井：已足够（还需 {plan.needed_spark} 抽）")
            else:
                self.spark_res_lbl.setText(
                    f"距直领井：差 {plan.gap_spark} 抽（约 {plan.stones_for_spark:,} {cur}）"
                )

        pct = plan.target_hit_probability * 100.0
        self.prob_res_lbl.setText(f"{plan.target_label}：{pct:.1f}%")
        if pct >= 85.0:
            self.prob_res_lbl.setStyleSheet("color: #34D399; font-weight: 700;")
        elif pct >= 50.0:
            self.prob_res_lbl.setStyleSheet("color: #F59E0B; font-weight: 700;")
        else:
            self.prob_res_lbl.setStyleSheet("color: #F87171; font-weight: 700;")
