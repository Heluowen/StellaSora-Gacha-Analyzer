"""Phase 2 测试套件：双轨保底统计引擎与 NumPy 蒙特卡洛欧非智能评估引擎。"""

from __future__ import annotations

import time
from pathlib import Path

from stella_gacha.analytics.luck_engine import (
    LuckEngine,
    effective_4star_rate,
    expected_pulls_per_5star,
)
from stella_gacha.analytics.stats import StatsEngine
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.schema import (
    GachaRecord,
    ItemType,
    PoolType,
    RecordSource,
    compute_record_hash,
)
from stella_gacha.paths import get_app_paths


def _make_record(
    *,
    rec_id: int,
    pool_type: PoolType,
    item_name: str,
    rarity: int,
    pulled_at: str,
    seq_in_batch: int = 0,
    item_type: ItemType = ItemType.DISC,
    banner_id: str | None = None,
    is_rate_up: bool | None = None,
) -> GachaRecord:
    return GachaRecord(
        id=rec_id,
        account_id=1,
        remote_id=str(rec_id),
        pool_type=pool_type,
        banner_id=banner_id,
        item_name=item_name,
        item_type=item_type,
        rarity=rarity,
        is_rate_up=is_rate_up,
        pulled_at=pulled_at,
        seq_in_batch=seq_in_batch,
        record_hash=compute_record_hash(
            account_id=1,
            pool_type=pool_type,
            pulled_at=pulled_at,
            seq_in_batch=seq_in_batch,
            item_name=item_name,
            rarity=rarity,
        ),
        source=RecordSource.HTTP_CACHE,
        created_at=pulled_at,
    )


def _generate_synthetic_pulls(
    *,
    total_pulls: int,
    five_star_positions: dict[int, tuple[str, bool]],
    pool_type: PoolType = PoolType.LIMITED_TREKKER,
    banner_id: str = "20251028_shia_trekker",
    base_date: str = "2025-10-29",
    four_star_every: int = 10,
) -> list[GachaRecord]:
    """按指定 1-based 出金位置批量构造测试抽卡记录。"""
    records: list[GachaRecord] = []
    for idx in range(1, total_pulls + 1):
        batch_no = (idx - 1) // 10
        seq = (idx - 1) % 10
        minute = batch_no % 60
        hour = 10 + (batch_no // 60) % 12
        ts = f"{base_date} {hour:02d}:{minute:02d}:00"
        if idx in five_star_positions:
            name, is_up = five_star_positions[idx]
            records.append(
                _make_record(
                    rec_id=idx,
                    pool_type=pool_type,
                    item_name=name,
                    rarity=5,
                    pulled_at=ts,
                    seq_in_batch=seq,
                    item_type=ItemType.TREKKER,
                    banner_id=banner_id,
                    is_rate_up=is_up,
                )
            )
        elif four_star_every > 0 and idx % four_star_every == 0:
            records.append(
                _make_record(
                    rec_id=idx,
                    pool_type=pool_type,
                    item_name="杏子",
                    rarity=4,
                    pulled_at=ts,
                    seq_in_batch=seq,
                    item_type=ItemType.TREKKER,
                    banner_id=banner_id,
                )
            )
        else:
            records.append(
                _make_record(
                    rec_id=idx,
                    pool_type=pool_type,
                    item_name="星尘碎片",
                    rarity=3,
                    pulled_at=ts,
                    seq_in_batch=seq,
                    item_type=ItemType.DISC,
                    banner_id=banner_id,
                )
            )
    return records


def test_dual_track_pity_and_single_banner_spark(tmp_path: Path) -> None:
    """精确校验 160 跨池共享硬保底（歪池不清零）与 120 单池独立井双轨机制。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    stats_engine = StatsEngine(config)

    # 卡池 1（千都世）：125 抽，第 50 抽歪常驻「赤霞」（未出当期 UP）
    banner1_records = _generate_synthetic_pulls(
        total_pulls=125,
        five_star_positions={50: ("赤霞", False)},
        banner_id="20251020_chitose_trekker",
        base_date="2025-10-21",
    )
    mid_stats = stats_engine.analyze_pool(PoolType.LIMITED_TREKKER, banner1_records)
    assert mid_stats.total_pulls == 125
    assert mid_stats.five_star_count == 1
    assert mid_stats.off_banner_5star_count == 1
    assert mid_stats.rate_up_5star_count == 0
    # 关键：歪常驻重置任意 5★ 间隔（125 - 50 = 75），但绝不重置 160 共享硬保底！
    assert mid_stats.current_pity_any_5star == 75
    assert mid_stats.current_hard_pity == 125
    assert mid_stats.remaining_to_hard_pity == 35
    # 卡池 1 已达 120 井（125/120）且不影响 160 硬保底
    assert mid_stats.active_spark is not None
    assert mid_stats.active_spark.banner_id == "20251020_chitose_trekker"
    assert mid_stats.active_spark.spark_reached is True
    assert mid_stats.active_spark.remaining_to_spark == 0

    # 切到卡池 2（希娅）：继续抽 35 抽，第 35 抽（总第 160 抽）触底硬保底出当期 UP「希娅」
    banner2_records = _generate_synthetic_pulls(
        total_pulls=35,
        five_star_positions={35: ("希娅", True)},
        banner_id="20251028_shia_trekker",
        base_date="2025-10-29",
    )
    # 避免 rec_id 冲突
    banner2_records = [r.model_copy(update={"id": r.id + 1000}) for r in banner2_records]

    combined = stats_engine.analyze_pool(
        PoolType.LIMITED_TREKKER, banner1_records + banner2_records
    )
    assert combined.total_pulls == 160
    assert combined.five_star_count == 2
    assert combined.hard_pity_hit_count == 1
    # 命中当期 UP 后硬保底归零
    assert combined.current_hard_pity == 0
    assert combined.current_pity_any_5star == 0
    second_gold = combined.five_star_history[1]
    assert second_gold.item_name == "希娅"
    assert second_gold.pulls_since_last_5star == 110  # 75 + 35
    assert second_gold.pulls_towards_hard_pity == 160
    assert second_gold.triggered_hard_pity is True
    # 120 单池井不跨池继承：卡池 2 独立计为 35/120
    assert len(combined.banner_sparks) == 2
    assert combined.active_spark is not None
    assert combined.active_spark.banner_id == "20251028_shia_trekker"
    assert combined.active_spark.pulls_in_banner == 35
    assert combined.active_spark.spark_reached is False
    assert combined.active_spark.remaining_to_spark == 85


def test_multi_gold_batch_and_off_banner_streak(tmp_path: Path) -> None:
    """校验十连双黄计数与最大连续歪池次数统计。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    # 第 2、5 抽落在同一十连（同一时间戳），且连续 3 个歪常驻后才出 UP
    records = _generate_synthetic_pulls(
        total_pulls=50,
        five_star_positions={
            2: ("赤霞", False),
            5: ("菜叶", False),
            22: ("密涅瓦", False),
            41: ("希娅", True),
        },
    )
    pool_stat = StatsEngine(config).analyze_pool(PoolType.LIMITED_TREKKER, records)
    assert pool_stat.multi_gold_batch_count == 1
    assert pool_stat.max_off_banner_streak == 3
    assert pool_stat.rate_up_win_rate == 0.25


def test_theoretical_rates_sanity(tmp_path: Path) -> None:
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    exp_trekker = expected_pulls_per_5star(config.rules.pools[PoolType.LIMITED_TREKKER])
    exp_beginner = expected_pulls_per_5star(config.rules.pools[PoolType.BEGINNER])
    p4_eff = effective_4star_rate(config.rules.pools[PoolType.LIMITED_TREKKER])

    # 2% 基础概率 + 160 硬保底的综合出金期望约 44~47 抽；新手 30 抽保底约 22~24 抽
    assert 42.0 <= exp_trekker <= 48.0
    assert 20.0 <= exp_beginner <= 26.0
    assert 0.10 <= p4_eff <= 0.16


def test_luck_engine_empty_small_sample_extremes_and_monotonicity(tmp_path: Path) -> None:
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    engine = LuckEngine(config, simulations=50_000, seed=20261202)

    # 1. 空样本安全返回
    empty_report = engine.evaluate([])
    assert empty_report.total_pulls == 0
    assert empty_report.grade == "-"
    assert empty_report.composite_score == 50.0

    # 2. 小样本贝叶斯平滑：10 抽单 UP 金不应直接误判 EX，且置信度标注“样本偏少”
    small_records = _generate_synthetic_pulls(
        total_pulls=10,
        five_star_positions={4: ("希娅", True)},
    )
    small_report = engine.evaluate(small_records)
    assert small_report.confidence_level == "样本偏少（仅供参考）"
    assert small_report.raw_score > small_report.composite_score
    assert small_report.grade != "EX"

    # 3. 极端欧皇（240 抽出 12 金、10 个 UP、含双黄）
    lucky_positions = {
        3: ("希娅", True),
        8: ("希娅", True),
        24: ("希娅", True),
        45: ("赤霞", False),
        62: ("希娅", True),
        81: ("希娅", True),
        102: ("希娅", True),
        128: ("希娅", True),
        151: ("菜叶", False),
        175: ("希娅", True),
        201: ("希娅", True),
        228: ("希娅", True),
    }
    lucky_records = _generate_synthetic_pulls(
        total_pulls=240,
        five_star_positions=lucky_positions,
        four_star_every=7,
    )

    # 4. 祥和亚洲人（240 抽出 5 金、3 UP 2 歪，贴近理论期望）
    average_records = _generate_synthetic_pulls(
        total_pulls=240,
        five_star_positions={
            44: ("希娅", True),
            92: ("赤霞", False),
            141: ("希娅", True),
            188: ("菜叶", False),
            234: ("希娅", True),
        },
        four_star_every=9,
    )

    # 5. 极品非酋（320 抽连吃两次 160 硬保底，仅 2 金且无额外早出）
    unlucky_records = _generate_synthetic_pulls(
        total_pulls=320,
        five_star_positions={
            160: ("希娅", True),
            320: ("希娅", True),
        },
        four_star_every=10,
    )

    t0 = time.perf_counter()
    lucky_report = engine.evaluate(lucky_records)
    elapsed = time.perf_counter() - t0
    avg_report = engine.evaluate(average_records)
    unlucky_report = engine.evaluate(unlucky_records)

    # 性能验收：50,000 次蒙特卡洛模拟应控制在 0.2s 附近（CI 宽松上限 0.5s）
    assert elapsed < 0.5, f"50,000 次模拟耗时过长: {elapsed:.3f}s"

    # 单调性与血统区间验证
    assert (
        lucky_report.composite_score
        > avg_report.composite_score
        > unlucky_report.composite_score
    )
    assert lucky_report.grade in ("EX", "S")
    assert lucky_report.composite_score >= 85.0
    assert lucky_report.confidence_level == "高置信度（血统认证）"
    assert 35.0 <= avg_report.composite_score <= 70.0
    assert unlucky_report.grade in ("C", "D")
    assert unlucky_report.composite_score <= 22.0
    assert unlucky_report.highlights
    assert unlucky_report.pity_advice
