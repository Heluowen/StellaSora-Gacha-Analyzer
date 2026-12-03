"""《星塔旅人》多卡池统计与双轨保底（160 共享硬保底 + 120 单池井）计算引擎。"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, Field

from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.schema import (
    GachaRecord,
    ItemType,
    PityResetMode,
    PoolRule,
    PoolType,
)


class FiveStarPull(BaseModel):
    """单次五星出货明细与间隔统计。"""

    record_id: int
    item_name: str
    item_type: ItemType
    pool_type: PoolType
    banner_id: str | None = None
    banner_name: str | None = None
    pulled_at: str
    pull_index: int = Field(ge=1)
    pulls_since_last_5star: int = Field(ge=1)
    pulls_towards_hard_pity: int = Field(ge=1)
    is_rate_up: bool | None = None
    triggered_hard_pity: bool = False


class BannerSparkStatus(BaseModel):
    """单期限定卡池的 120 抽直领井（Spark）进度状态。"""

    banner_id: str
    banner_name: str
    pulls_in_banner: int = Field(ge=0)
    spark_threshold: int = Field(gt=0)
    spark_reached: bool
    remaining_to_spark: int = Field(ge=0)


class PoolStats(BaseModel):
    """单个卡池大类的完整统计结果。"""

    pool_type: PoolType
    display_name: str
    total_pulls: int = Field(ge=0)
    estimated_currency: int = Field(ge=0)
    five_star_count: int = Field(ge=0)
    four_star_count: int = Field(ge=0)
    three_star_count: int = Field(ge=0)
    five_star_rate: float = Field(ge=0.0, le=1.0)
    four_star_rate: float = Field(ge=0.0, le=1.0)
    three_star_rate: float = Field(ge=0.0, le=1.0)
    rate_up_5star_count: int = Field(ge=0)
    off_banner_5star_count: int = Field(ge=0)
    rate_up_win_rate: float | None = None
    average_pulls_per_5star: float | None = None
    average_pulls_per_rate_up_5star: float | None = None
    current_pity_any_5star: int = Field(ge=0)
    current_hard_pity: int = Field(ge=0)
    hard_pity_limit: int = Field(gt=0)
    remaining_to_hard_pity: int = Field(ge=0)
    hard_pity_hit_count: int = Field(ge=0)
    active_spark: BannerSparkStatus | None = None
    banner_sparks: list[BannerSparkStatus] = Field(default_factory=list)
    unmapped_banner_pulls: int = Field(default=0, ge=0)
    multi_gold_batch_count: int = Field(ge=0)
    max_off_banner_streak: int = Field(ge=0)
    luckiest_5star: FiveStarPull | None = None
    unluckiest_5star: FiveStarPull | None = None
    five_star_history: list[FiveStarPull] = Field(default_factory=list)


class AccountStats(BaseModel):
    """账号全卡池聚合统计报告。"""

    total_pulls: int = Field(ge=0)
    estimated_currency: int = Field(ge=0)
    currency_name: str
    total_5star: int = Field(ge=0)
    total_4star: int = Field(ge=0)
    total_3star: int = Field(ge=0)
    overall_5star_rate: float = Field(ge=0.0, le=1.0)
    overall_4star_rate: float = Field(ge=0.0, le=1.0)
    overall_avg_pulls_per_5star: float | None = None
    limited_rate_up_5star: int = Field(ge=0)
    limited_off_banner_5star: int = Field(ge=0)
    limited_win_rate: float | None = None
    total_multi_gold_batches: int = Field(ge=0)
    max_off_banner_streak: int = Field(ge=0)
    luckiest_5star: FiveStarPull | None = None
    unluckiest_5star: FiveStarPull | None = None
    first_pull_at: str | None = None
    last_pull_at: str | None = None
    pools: dict[PoolType, PoolStats]


def _resolve_record_banner_and_rate_up(
    record: GachaRecord,
    config: ConfigBundle,
) -> tuple[str | None, str | None, bool | None]:
    """补全单条记录的卡池期数 ID、卡池名称及是否当期 UP（含未收录新卡池词典回退）。"""
    banner_id = record.banner_id
    banner = config.get_banner(banner_id) if banner_id else None
    if banner is None:
        banner = config.match_banner(
            record.pool_type, record.pulled_at, item_name=record.item_name
        )
        if banner is not None:
            banner_id = banner.banner_id

    banner_name = banner.name if banner is not None else None
    is_rate_up = record.is_rate_up
    if is_rate_up is None:
        is_rate_up = config.resolve_is_rate_up(
            pool_type=record.pool_type,
            banner_id=banner_id,
            item_name=record.item_name,
            rarity=record.rarity,
        )
    # 若新版本卡池尚未收录于 banners.json，可利用 items.json 的 is_limited 属性回退推断 5★ UP/歪
    if (
        is_rate_up is None
        and record.rarity == 5
        and config.rules.pools[record.pool_type].rate_up_share_5star is not None
    ):
        limited_flag = config.is_limited_item(record.item_name)
        if limited_flag is not None:
            is_rate_up = limited_flag
    return banner_id, banner_name, is_rate_up


class StatsEngine:
    """多卡池统计与双轨保底引擎。"""

    def __init__(self, config: ConfigBundle) -> None:
        self.config = config

    def analyze_pool(
        self,
        pool_type: PoolType,
        records: Sequence[GachaRecord],
    ) -> PoolStats:
        """统计单个卡池大类的出金间隔、160/120 双轨保底与单池井状态。"""
        rule: PoolRule = self.config.rules.pools[pool_type]
        ordered = sorted(
            (r for r in records if r.pool_type == pool_type),
            key=lambda r: (r.pulled_at, r.seq_in_batch, r.id),
        )
        total = len(ordered)
        currency = total * self.config.rules.pull_cost.per_pull

        five_count = 0
        four_count = 0
        three_count = 0
        rate_up_5star = 0
        off_banner_5star = 0

        pity_any_5star = 0
        hard_pity_counter = 0
        hard_pity_hits = 0

        current_off_streak = 0
        max_off_streak = 0

        five_star_history: list[FiveStarPull] = []
        batch_5star_counts: dict[str, int] = {}

        # 按出现顺序追踪每个已归属期数卡池的 120 井计数（单池独立，不合并未知期数）
        banner_order: list[str] = []
        banner_pull_counts: dict[str, int] = {}
        banner_names: dict[str, str] = {}
        unmapped_banner_pulls = 0
        latest_banner_id: str | None = None

        last_rate_up_pull_index = 0

        for idx, rec in enumerate(ordered, start=1):
            pity_any_5star += 1
            hard_pity_counter += 1

            banner_id, banner_name, is_rate_up = _resolve_record_banner_and_rate_up(
                rec, self.config
            )

            if rule.spark_threshold is not None:
                if banner_id is not None:
                    if banner_id not in banner_pull_counts:
                        banner_order.append(banner_id)
                        banner_pull_counts[banner_id] = 0
                        banner_names[banner_id] = banner_name or banner_id
                    banner_pull_counts[banner_id] += 1
                    latest_banner_id = banner_id
                else:
                    unmapped_banner_pulls += 1
                    latest_banner_id = None

            if rec.rarity == 5:
                five_count += 1
                batch_5star_counts[rec.pulled_at] = batch_5star_counts.get(rec.pulled_at, 0) + 1

                if is_rate_up is True:
                    rate_up_5star += 1
                    current_off_streak = 0
                    last_rate_up_pull_index = idx
                elif is_rate_up is False:
                    off_banner_5star += 1
                    current_off_streak += 1
                    max_off_streak = max(max_off_streak, current_off_streak)

                # 新卡池与新角色均未收录（is_rate_up=None）时保守重置，防止计数器无限溢出
                resets_hard_pity = (
                    rule.hard_pity_resets_on == PityResetMode.ANY_5STAR
                    or is_rate_up is True
                    or is_rate_up is None
                )
                triggered_hard = resets_hard_pity and hard_pity_counter >= rule.hard_pity
                if triggered_hard:
                    hard_pity_hits += 1

                five_star_history.append(
                    FiveStarPull(
                        record_id=rec.id,
                        item_name=rec.item_name,
                        item_type=rec.item_type,
                        pool_type=pool_type,
                        banner_id=banner_id,
                        banner_name=banner_name,
                        pulled_at=rec.pulled_at,
                        pull_index=idx,
                        pulls_since_last_5star=pity_any_5star,
                        pulls_towards_hard_pity=hard_pity_counter,
                        is_rate_up=is_rate_up,
                        triggered_hard_pity=triggered_hard,
                    )
                )

                pity_any_5star = 0
                if resets_hard_pity:
                    hard_pity_counter = 0
            elif rec.rarity == 4:
                four_count += 1
            else:
                three_count += 1

        multi_gold_batches = sum(1 for c in batch_5star_counts.values() if c >= 2)

        avg_5star = (
            sum(p.pulls_since_last_5star for p in five_star_history) / five_count
            if five_count > 0
            else None
        )
        avg_rate_up = (
            last_rate_up_pull_index / rate_up_5star if rate_up_5star > 0 else None
        )
        known_limited = rate_up_5star + off_banner_5star
        win_rate = rate_up_5star / known_limited if known_limited > 0 else None

        luckiest = (
            min(five_star_history, key=lambda p: (p.pulls_since_last_5star, p.pull_index))
            if five_star_history
            else None
        )
        unluckiest = (
            max(five_star_history, key=lambda p: (p.pulls_since_last_5star, p.pull_index))
            if five_star_history
            else None
        )

        banner_sparks: list[BannerSparkStatus] = []
        spark_by_id: dict[str, BannerSparkStatus] = {}
        if rule.spark_threshold is not None:
            for bid in banner_order:
                pulls_in_b = banner_pull_counts[bid]
                status = BannerSparkStatus(
                    banner_id=bid,
                    banner_name=banner_names[bid],
                    pulls_in_banner=pulls_in_b,
                    spark_threshold=rule.spark_threshold,
                    spark_reached=pulls_in_b >= rule.spark_threshold,
                    remaining_to_spark=max(0, rule.spark_threshold - pulls_in_b),
                )
                banner_sparks.append(status)
                spark_by_id[bid] = status
        active_spark = spark_by_id.get(latest_banner_id) if latest_banner_id is not None else None

        return PoolStats(
            pool_type=pool_type,
            display_name=rule.display_name,
            total_pulls=total,
            estimated_currency=currency,
            five_star_count=five_count,
            four_star_count=four_count,
            three_star_count=three_count,
            five_star_rate=(five_count / total) if total > 0 else 0.0,
            four_star_rate=(four_count / total) if total > 0 else 0.0,
            three_star_rate=(three_count / total) if total > 0 else 0.0,
            rate_up_5star_count=rate_up_5star,
            off_banner_5star_count=off_banner_5star,
            rate_up_win_rate=win_rate,
            average_pulls_per_5star=avg_5star,
            average_pulls_per_rate_up_5star=avg_rate_up,
            current_pity_any_5star=pity_any_5star,
            current_hard_pity=hard_pity_counter,
            hard_pity_limit=rule.hard_pity,
            remaining_to_hard_pity=max(0, rule.hard_pity - hard_pity_counter),
            hard_pity_hit_count=hard_pity_hits,
            active_spark=active_spark,
            banner_sparks=banner_sparks,
            unmapped_banner_pulls=unmapped_banner_pulls,
            multi_gold_batch_count=multi_gold_batches,
            max_off_banner_streak=max_off_streak,
            luckiest_5star=luckiest,
            unluckiest_5star=unluckiest,
            five_star_history=five_star_history,
        )

    def analyze_account(self, records: Sequence[GachaRecord]) -> AccountStats:
        """汇总账号全卡池统计结果。"""
        pools: dict[PoolType, PoolStats] = {
            pt: self.analyze_pool(pt, records) for pt in PoolType
        }

        total_pulls = sum(p.total_pulls for p in pools.values())
        total_5 = sum(p.five_star_count for p in pools.values())
        total_4 = sum(p.four_star_count for p in pools.values())
        total_3 = sum(p.three_star_count for p in pools.values())

        all_five_stars: list[FiveStarPull] = []
        for p in pools.values():
            all_five_stars.extend(p.five_star_history)

        overall_avg = (
            sum(item.pulls_since_last_5star for item in all_five_stars) / total_5
            if total_5 > 0
            else None
        )

        limited_up = sum(
            p.rate_up_5star_count
            for pt, p in pools.items()
            if self.config.rules.pools[pt].rate_up_share_5star is not None
        )
        limited_off = sum(
            p.off_banner_5star_count
            for pt, p in pools.items()
            if self.config.rules.pools[pt].rate_up_share_5star is not None
        )
        limited_total = limited_up + limited_off
        limited_win = (limited_up / limited_total) if limited_total > 0 else None

        luckiest = (
            min(all_five_stars, key=lambda x: (x.pulls_since_last_5star, x.pulled_at))
            if all_five_stars
            else None
        )
        unluckiest = (
            max(all_five_stars, key=lambda x: (x.pulls_since_last_5star, x.pulled_at))
            if all_five_stars
            else None
        )

        timestamps = [r.pulled_at for r in records]
        first_pull = min(timestamps) if timestamps else None
        last_pull = max(timestamps) if timestamps else None

        return AccountStats(
            total_pulls=total_pulls,
            estimated_currency=total_pulls * self.config.rules.pull_cost.per_pull,
            currency_name=self.config.rules.pull_cost.currency_name,
            total_5star=total_5,
            total_4star=total_4,
            total_3star=total_3,
            overall_5star_rate=(total_5 / total_pulls) if total_pulls > 0 else 0.0,
            overall_4star_rate=(total_4 / total_pulls) if total_pulls > 0 else 0.0,
            overall_avg_pulls_per_5star=overall_avg,
            limited_rate_up_5star=limited_up,
            limited_off_banner_5star=limited_off,
            limited_win_rate=limited_win,
            total_multi_gold_batches=sum(p.multi_gold_batch_count for p in pools.values()),
            max_off_banner_streak=max((p.max_off_banner_streak for p in pools.values()), default=0),
            luckiest_5star=luckiest,
            unluckiest_5star=unluckiest,
            first_pull_at=first_pull,
            last_pull_at=last_pull,
            pools=pools,
        )
