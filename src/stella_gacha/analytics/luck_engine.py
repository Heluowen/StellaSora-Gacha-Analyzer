"""基于 NumPy 向量化蒙特卡洛模拟、精确二项/泊松二项分布与贝叶斯平滑的欧非智能评估引擎。"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, Field

from stella_gacha.analytics.stats import AccountStats, PoolStats, StatsEngine
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.schema import GachaRecord, PityResetMode, PoolRule, PoolType

DEFAULT_SIMULATIONS = 50_000
DEFAULT_SEED = 20261202
BAYESIAN_PRIOR_PULLS = 60.0

WEIGHT_GOLD = 0.45
WEIGHT_UP = 0.30
WEIGHT_PITY = 0.15
WEIGHT_FOUR_STAR = 0.10


class LuckDimensionScores(BaseModel):
    """四维欧气细分评分（0~100 分）。"""

    gold_frequency: float = Field(ge=0.0, le=100.0)
    rate_up_accuracy: float = Field(ge=0.0, le=100.0)
    pity_avoidance: float = Field(ge=0.0, le=100.0)
    four_star_luck: float = Field(ge=0.0, le=100.0)


class LuckReport(BaseModel):
    """完整欧非智能评估结果与诊断建议。"""

    total_pulls: int = Field(ge=0)
    raw_score: float = Field(ge=0.0, le=100.0)
    composite_score: float = Field(ge=0.0, le=100.0)
    beat_percent: float = Field(ge=0.0, le=100.0)
    grade: str
    title: str
    confidence_level: str
    dimensions: LuckDimensionScores
    expected_5star_pulls: float = Field(gt=0.0)
    summary_comment: str
    highlights: list[str] = Field(default_factory=list)
    pity_advice: list[str] = Field(default_factory=list)
    stats: AccountStats
    simulations: int = Field(ge=0)


def expected_pulls_per_5star(rule: PoolRule) -> float:
    """精确计算单卡池规则下的理论期望出金抽数 E[T]。"""
    hard_pity = rule.hard_pity

    if rule.hard_pity_resets_on == PityResetMode.ANY_5STAR or rule.rate_up_share_5star is None:
        # 任意 5★ 重置硬保底：直接求截断分布期望
        survival = 1.0
        expected_t = 0.0
        for step in range(1, hard_pity + 1):
            p_step = _step_5star_prob(rule, step)
            expected_t += step * survival * p_step
            survival *= 1.0 - p_step
        return max(expected_t, 1.0)

    # 仅当期 UP 5★ 重置硬保底（如星塔旅人限定旅人 160 / 限定秘纹 120）
    q = rule.rate_up_share_5star
    survival_up = 1.0
    expected_cycle = 0.0
    expected_off_in_cycle = 0.0

    for step in range(1, hard_pity + 1):
        if step == hard_pity:
            # 到达硬保底必出当期 UP
            expected_cycle += step * survival_up
            survival_up = 0.0
            break
        p5 = _step_5star_prob(rule, step)
        p_up = p5 * q
        p_off = p5 * (1.0 - q)
        expected_cycle += step * survival_up * p_up
        # 未中 UP 的前提下出现歪常驻 5★ 的期望贡献
        expected_off_in_cycle += survival_up * p_off
        survival_up *= 1.0 - p_up

    expected_5stars_per_cycle = 1.0 + expected_off_in_cycle
    return max(expected_cycle / expected_5stars_per_cycle, 1.0)


def _step_5star_prob(rule: PoolRule, step: int) -> float:
    """给定硬保底轨道当前步数 step (1..hard_pity)，返回单步 5★ 概率。"""
    base_p = rule.rates[5]
    if step >= rule.hard_pity:
        return 1.0
    if rule.soft_pity_start is None or step < rule.soft_pity_start:
        return base_p
    span = max(1, rule.hard_pity - rule.soft_pity_start)
    slope = (1.0 - base_p) / span
    return min(1.0, base_p + slope * (step - rule.soft_pity_start + 1))


def effective_4star_rate(rule: PoolRule) -> float:
    """估算含十连四星保底后的 4★ 理论综合出率。"""
    p5 = rule.rates[5]
    p4 = rule.rates[4]
    guarantee = rule.four_star_guarantee
    if guarantee is None or guarantee <= 1:
        return p4
    # 在无 4★/5★ 连续出现 guarantee-1 抽后，第 guarantee 抽必出 4★（或 5★）
    p_high = min(1.0, p4 + p5)
    survival = 1.0
    exp_len = 0.0
    exp_4 = 0.0
    for step in range(1, guarantee + 1):
        if step == guarantee:
            exp_len += step * survival
            exp_4 += survival * (1.0 - p5)
        else:
            exp_len += step * survival * p_high
            exp_4 += survival * p4
            survival *= 1.0 - p_high
    return exp_4 / exp_len if exp_len > 0 else p4


def _build_truncated_cdf(rule: PoolRule, *, target_prob_scale: float = 1.0) -> NDArray[np.float64]:
    """构造单轮触发重制事件的离散步数 CDF（长度 hard_pity）。"""
    m = rule.hard_pity
    pmf = np.zeros(m, dtype=np.float64)
    survival = 1.0
    for idx in range(m):
        step = idx + 1
        if step == m:
            pmf[idx] = survival
            survival = 0.0
        else:
            p = min(1.0, _step_5star_prob(rule, step) * target_prob_scale)
            pmf[idx] = survival * p
            survival *= 1.0 - p
    cdf = np.cumsum(pmf)
    cdf[-1] = 1.0
    return cdf


def simulate_pool_effective_gold(
    *,
    rule: PoolRule,
    n_pulls: int,
    simulations: int,
    rng: np.random.Generator,
) -> NDArray[np.float64]:
    """用更新过程（Renewal Process）向量化模拟 S 名同等抽数玩家的等效 5★ 产出。"""
    if n_pulls <= 0:
        return np.zeros(simulations, dtype=np.float64)

    hard_pity = rule.hard_pity
    rate_up_resets_only = (
        rule.hard_pity_resets_on == PityResetMode.RATE_UP_5STAR
        and rule.rate_up_share_5star is not None
    )

    if rate_up_resets_only:
        assert rule.rate_up_share_5star is not None
        q = rule.rate_up_share_5star
        base_p5 = rule.rates[5]
        p_up = base_p5 * q
        p_off_cond = float(np.clip((base_p5 * (1.0 - q)) / max(1e-9, 1.0 - p_up), 0.0, 1.0))
        cdf = _build_truncated_cdf(rule, target_prob_scale=q) if rule.soft_pity_start else None

        # 若启用了自定义软保底，预计算前 k 抽的累计条件歪金率均值，避免低估软保底区歪金产出
        mean_off_cond_by_k: NDArray[np.float64] | None = None
        if rule.soft_pity_start is not None:
            step_probs = np.zeros(hard_pity, dtype=np.float64)
            for s in range(1, hard_pity):
                sp5 = _step_5star_prob(rule, s)
                sp_up = sp5 * q
                step_probs[s] = min(1.0, (sp5 * (1.0 - q)) / max(1e-9, 1.0 - sp_up))
            cum = np.cumsum(step_probs)
            denom = np.maximum(np.arange(hard_pity, dtype=np.float64), 1.0)
            mean_off_cond_by_k = np.clip(cum / denom, 0.0, 1.0)

        remaining = np.full(simulations, n_pulls, dtype=np.int64)
        total_gold = np.zeros(simulations, dtype=np.int64)
        leftover_pity = np.zeros(simulations, dtype=np.int64)

        active = np.arange(simulations, dtype=np.int64)
        while active.size > 0:
            rem_a = remaining[active]
            if cdf is not None:
                cycle = (
                    np.searchsorted(cdf, rng.random(active.size), side="right") + 1
                ).astype(np.int64)
            elif p_up <= 0.0:
                cycle = np.full(active.size, hard_pity, dtype=np.int64)
            elif p_up >= 1.0:
                cycle = np.ones(active.size, dtype=np.int64)
            else:
                cycle = np.minimum(
                    rng.geometric(p_up, size=active.size).astype(np.int64),
                    hard_pity,
                )

            hit_mask = cycle <= rem_a
            if np.any(hit_mask):
                hit_idx = active[hit_mask]
                hit_cycles = cycle[hit_mask]
                pre_steps = np.maximum(hit_cycles - 1, 0)
                # 命中 1 个当期 UP 5★ + 周期前 (cycle - 1) 抽中条件独立的歪常驻 5★
                if mean_off_cond_by_k is not None:
                    p_vec = mean_off_cond_by_k[np.minimum(pre_steps, hard_pity - 1)]
                    off_hits = rng.binomial(pre_steps, p_vec).astype(np.int64)
                else:
                    off_hits = rng.binomial(pre_steps, p_off_cond).astype(np.int64)
                total_gold[hit_idx] += 1 + off_hits
                remaining[hit_idx] -= hit_cycles

            miss_mask = ~hit_mask
            if np.any(miss_mask):
                miss_idx = active[miss_mask]
                miss_rem = rem_a[miss_mask]
                # 未能触发 UP，但在剩余抽数中仍可能歪出常驻 5★
                if mean_off_cond_by_k is not None:
                    p_tail = mean_off_cond_by_k[np.minimum(miss_rem, hard_pity - 1)]
                    off_tail = rng.binomial(miss_rem, p_tail).astype(np.int64)
                else:
                    off_tail = rng.binomial(miss_rem, p_off_cond).astype(np.int64)
                total_gold[miss_idx] += off_tail
                leftover_pity[miss_idx] = miss_rem
                remaining[miss_idx] = 0

            active = active[hit_mask & (remaining[active] > 0)]

        progress = 0.5 * (leftover_pity.astype(np.float64) / float(hard_pity))
        return total_gold.astype(np.float64) + progress

    # 任意 5★ 均重置硬保底
    base_p5 = rule.rates[5]
    cdf = _build_truncated_cdf(rule) if rule.soft_pity_start else None

    remaining = np.full(simulations, n_pulls, dtype=np.int64)
    total_gold = np.zeros(simulations, dtype=np.int64)
    leftover_pity = np.zeros(simulations, dtype=np.int64)

    active = np.arange(simulations, dtype=np.int64)
    while active.size > 0:
        rem_a = remaining[active]
        if cdf is not None:
            cycle = (
                np.searchsorted(cdf, rng.random(active.size), side="right") + 1
            ).astype(np.int64)
        elif base_p5 <= 0.0:
            cycle = np.full(active.size, hard_pity, dtype=np.int64)
        elif base_p5 >= 1.0:
            cycle = np.ones(active.size, dtype=np.int64)
        else:
            cycle = np.minimum(
                rng.geometric(base_p5, size=active.size).astype(np.int64),
                hard_pity,
            )

        hit_mask = cycle <= rem_a
        if np.any(hit_mask):
            hit_idx = active[hit_mask]
            total_gold[hit_idx] += 1
            remaining[hit_idx] -= cycle[hit_mask]

        miss_mask = ~hit_mask
        if np.any(miss_mask):
            miss_idx = active[miss_mask]
            leftover_pity[miss_idx] = rem_a[miss_mask]
            remaining[miss_idx] = 0

        active = active[hit_mask & (remaining[active] > 0)]

    progress = 0.5 * (leftover_pity.astype(np.float64) / float(hard_pity))
    return total_gold.astype(np.float64) + progress


def _binomial_mid_percentile(n: int, k: int, p: float) -> float:
    """使用对数伽马精确计算二项分布中位分位数（0~100）。"""
    if n <= 0:
        return 50.0
    if p <= 0.0:
        return 100.0 if k > 0 else 50.0
    if p >= 1.0:
        return 0.0 if k < n else 50.0

    log_n_fact = math.lgamma(n + 1)
    log_p = math.log(p)
    log_1mp = math.log(1.0 - p)

    less_prob = 0.0
    equal_prob = 0.0
    for i in range(0, min(k, n) + 1):
        log_pmf = (
            log_n_fact
            - math.lgamma(i + 1)
            - math.lgamma(n - i + 1)
            + i * log_p
            + (n - i) * log_1mp
        )
        pmf = math.exp(log_pmf)
        if i < k:
            less_prob += pmf
        else:
            equal_prob = pmf

    return float(np.clip((less_prob + 0.5 * equal_prob) * 100.0, 0.0, 100.0))


def _poisson_binomial_mid_percentile(probs: Sequence[float], successes: int) -> float:
    """精确卷积计算泊松二项分布中位分位数（支持混算 50% 旅人池与 75% 秘纹池 UP 命中率）。"""
    if not probs:
        return 50.0
    pmf = np.array([1.0], dtype=np.float64)
    for prob in probs:
        clamped = float(np.clip(prob, 0.0, 1.0))
        pmf = np.convolve(pmf, np.array([1.0 - clamped, clamped], dtype=np.float64))

    clamped_k = max(0, min(successes, len(probs)))
    less_prob = float(pmf[:clamped_k].sum())
    equal_prob = float(pmf[clamped_k])
    return float(np.clip((less_prob + 0.5 * equal_prob) * 100.0, 0.0, 100.0))


def _grade_and_title(score: float, total_pulls: int) -> tuple[str, str]:
    if total_pulls <= 0:
        return "-", "尚未启程的旅人"
    if score >= 95.0:
        return "EX", "星辉天选·终极欧皇"
    if score >= 80.0:
        return "S", "闪耀欧洲贵族"
    if score >= 60.0:
        return "A", "小欧怡情旅人"
    if score >= 40.0:
        return "B", "祥和平稳亚洲人"
    if score >= 20.0:
        return "C", "非洲见习探险家"
    return "D", "160 保底战神"


def _confidence_label(total_pulls: int) -> str:
    if total_pulls <= 0:
        return "无抽卡样本"
    if total_pulls < 50:
        return "样本偏少（仅供参考）"
    if total_pulls < 200:
        return "中等样本（初步定性）"
    return "高置信度（血统认证）"


class LuckEngine:
    """《星塔旅人》智能欧非量化评估引擎。"""

    def __init__(
        self,
        config: ConfigBundle,
        *,
        simulations: int = DEFAULT_SIMULATIONS,
        seed: int = DEFAULT_SEED,
    ) -> None:
        self.config = config
        self.simulations = simulations
        self.seed = seed
        self.stats_engine = StatsEngine(config)

    def evaluate(
        self,
        records: Sequence[GachaRecord],
        *,
        precomputed_stats: AccountStats | None = None,
    ) -> LuckReport:
        """执行完整欧非评估并返回四维评分、血统称号与规划建议。"""
        stats = precomputed_stats or self.stats_engine.analyze_account(records)
        total_pulls = stats.total_pulls

        default_exp = expected_pulls_per_5star(
            self.config.rules.pools[PoolType.LIMITED_TREKKER]
        )

        if total_pulls == 0:
            return LuckReport(
                total_pulls=0,
                raw_score=50.0,
                composite_score=50.0,
                beat_percent=50.0,
                grade="-",
                title="尚未启程的旅人",
                confidence_level=_confidence_label(0),
                dimensions=LuckDimensionScores(
                    gold_frequency=50.0,
                    rate_up_accuracy=50.0,
                    pity_avoidance=50.0,
                    four_star_luck=50.0,
                ),
                expected_5star_pulls=round(default_exp, 2),
                summary_comment="还没有检测到招募记录，先导入存档或拉取抽卡历史再来鉴定星辉血统吧！",
                highlights=["暂无五星招募高光记录"],
                pity_advice=["建议先从采集中心拉取最新招募历史或导入 SSGF 示例档案。"],
                stats=stats,
                simulations=0,
            )

        # 1. 出金频率分位数 U_gold（多卡池联合向量化蒙特卡洛）
        rng = np.random.default_rng(self.seed)
        sim_total_eff = np.zeros(self.simulations, dtype=np.float64)
        user_total_eff = 0.0
        weighted_exp_sum = 0.0

        for pool_type, pool_stat in stats.pools.items():
            if pool_stat.total_pulls <= 0:
                continue
            rule = self.config.rules.pools[pool_type]
            sim_total_eff += simulate_pool_effective_gold(
                rule=rule,
                n_pulls=pool_stat.total_pulls,
                simulations=self.simulations,
                rng=rng,
            )
            pity_progress = 0.5 * (
                min(pool_stat.current_hard_pity, rule.hard_pity) / float(rule.hard_pity)
            )
            user_total_eff += float(pool_stat.five_star_count) + pity_progress
            weighted_exp_sum += expected_pulls_per_5star(rule) * pool_stat.total_pulls

        expected_5_pulls = weighted_exp_sum / total_pulls
        less_count = int(np.sum(sim_total_eff < user_total_eff - 1e-9))
        eq_count = int(np.sum(np.abs(sim_total_eff - user_total_eff) <= 1e-9))
        u_gold = float(
            np.clip(((less_count + 0.5 * eq_count) / self.simulations) * 100.0, 0.0, 100.0)
        )

        # 2. 定向不歪分位数 U_up（排除强触发的硬保底必得 UP，仅统计真实自然概率判定）
        up_probs: list[float] = []
        up_successes = 0
        limited_hard_pity_hits = 0
        for pool_type, pool_stat in stats.pools.items():
            rule = self.config.rules.pools[pool_type]
            if rule.rate_up_share_5star is None:
                continue
            limited_hard_pity_hits += pool_stat.hard_pity_hit_count
            for pull in pool_stat.five_star_history:
                if pull.is_rate_up is None or pull.triggered_hard_pity:
                    continue
                up_probs.append(rule.rate_up_share_5star)
                if pull.is_rate_up:
                    up_successes += 1

        if up_probs:
            u_up = _poisson_binomial_mid_percentile(up_probs, up_successes)
        elif limited_hard_pity_hits > 0:
            # 仅靠吃满硬保底才拿到 UP（零自然出金命中）
            u_up = max(5.0, 35.0 - limited_hard_pity_hits * 15.0)
        else:
            u_up = 50.0

        # 3. 避保底力分位数 U_pity
        u_pity = self._compute_pity_avoidance_score(stats)

        # 4. 紫光手气分位数 U_4star（含十连保底后的理论四星出率）
        weighted_p4 = (
            sum(
                effective_4star_rate(self.config.rules.pools[pt]) * ps.total_pulls
                for pt, ps in stats.pools.items()
                if ps.total_pulls > 0
            )
            / total_pulls
        )
        u_4star = _binomial_mid_percentile(total_pulls, stats.total_4star, weighted_p4)

        # 5. 四维加权与小样本贝叶斯置信平滑
        raw_score = (
            WEIGHT_GOLD * u_gold
            + WEIGHT_UP * u_up
            + WEIGHT_PITY * u_pity
            + WEIGHT_FOUR_STAR * u_4star
        )
        raw_score = float(np.clip(raw_score, 0.0, 100.0))
        composite_score = (
            (total_pulls / (total_pulls + BAYESIAN_PRIOR_PULLS)) * raw_score
            + (BAYESIAN_PRIOR_PULLS / (total_pulls + BAYESIAN_PRIOR_PULLS)) * 50.0
        )
        composite_score = float(np.clip(composite_score, 0.0, 100.0))

        grade, title = _grade_and_title(composite_score, total_pulls)
        confidence = _confidence_label(total_pulls)

        dimensions = LuckDimensionScores(
            gold_frequency=round(u_gold, 1),
            rate_up_accuracy=round(u_up, 1),
            pity_avoidance=round(u_pity, 1),
            four_star_luck=round(u_4star, 1),
        )

        highlights = self._build_highlights(stats)
        pity_advice = self._build_pity_advice(stats)
        summary_comment = self._build_summary_comment(
            grade=grade,
            score=composite_score,
            dimensions=dimensions,
            stats=stats,
        )

        return LuckReport(
            total_pulls=total_pulls,
            raw_score=round(raw_score, 1),
            composite_score=round(composite_score, 1),
            beat_percent=round(composite_score, 1),
            grade=grade,
            title=title,
            confidence_level=confidence,
            dimensions=dimensions,
            expected_5star_pulls=round(expected_5_pulls, 2),
            summary_comment=summary_comment,
            highlights=highlights,
            pity_advice=pity_advice,
            stats=stats,
            simulations=self.simulations,
        )

    def _compute_pity_avoidance_score(self, stats: AccountStats) -> float:
        """评估避保底能力：早出加分、十连多金加分、吃满硬保底扣分。"""
        ratios: list[float] = []
        hard_pity_hits = 0
        for pool_type, pool_stat in stats.pools.items():
            rule = self.config.rules.pools[pool_type]
            exp_t = expected_pulls_per_5star(rule)
            hard_pity_hits += pool_stat.hard_pity_hit_count
            for pull in pool_stat.five_star_history:
                ratios.append(pull.pulls_since_last_5star / exp_t)

        if not ratios:
            # 尚未出金：根据当前已垫抽数占硬保底的比例平滑下调
            worst_ratio = max(
                (
                    ps.current_hard_pity / float(ps.hard_pity_limit)
                    for ps in stats.pools.values()
                    if ps.total_pulls > 0
                ),
                default=0.0,
            )
            return float(np.clip(50.0 - 45.0 * worst_ratio, 5.0, 50.0))

        mean_ratio = sum(ratios) / len(ratios)
        # Logistic 映射（裁剪指数上下界防 OverflowError）：mean_ratio = 1.0 -> 50 分
        exponent = max(-50.0, min(50.0, 2.8 * (mean_ratio - 1.0)))
        base_score = 100.0 / (1.0 + math.exp(exponent))
        multi_gold_bonus = min(15.0, stats.total_multi_gold_batches * 6.0)
        hard_pity_penalty = min(25.0, hard_pity_hits * 8.0)
        return float(np.clip(base_score + multi_gold_bonus - hard_pity_penalty, 0.0, 100.0))

    def _build_highlights(self, stats: AccountStats) -> list[str]:
        items: list[str] = []
        if stats.luckiest_5star is not None:
            p = stats.luckiest_5star
            tag = (
                "当期UP"
                if p.is_rate_up is True
                else ("歪池" if p.is_rate_up is False else "常规")
            )
            items.append(
                f"最欧一金：{p.item_name}（仅 {p.pulls_since_last_5star} 抽出货 · {tag}）"
            )
        if stats.unluckiest_5star is not None and stats.total_5star >= 2:
            p = stats.unluckiest_5star
            pity_mark = " · 触发硬保底" if p.triggered_hard_pity else ""
            items.append(
                f"最痛一金：{p.item_name}（耗时 {p.pulls_since_last_5star} 抽{pity_mark}）"
            )
        if stats.total_multi_gold_batches > 0:
            items.append(f"十连爆发：累计达成 {stats.total_multi_gold_batches} 次同批多金奇迹")
        if stats.limited_win_rate is not None:
            items.append(
                f"限定不歪率：{stats.limited_win_rate * 100:.1f}%"
                f"（UP {stats.limited_rate_up_5star} / 歪池 {stats.limited_off_banner_5star}）"
            )
        if stats.max_off_banner_streak >= 2:
            items.append(f"连歪纪录：限定池最高连续歪了 {stats.max_off_banner_streak} 次")
        if not items:
            items.append("目前尚未解锁五星出货，蓄力攒运等待星辉降临！")
        return items

    def _build_pity_advice(self, stats: AccountStats) -> list[str]:
        advice: list[str] = []

        trekker: PoolStats = stats.pools[PoolType.LIMITED_TREKKER]
        if trekker.total_pulls > 0:
            msg = (
                f"旅人限时 160 共享保底已垫 "
                f"{trekker.current_hard_pity}/{trekker.hard_pity_limit} 抽，"
                f"距保底还差 {trekker.remaining_to_hard_pity} 抽"
            )
            if trekker.active_spark is not None:
                sp = trekker.active_spark
                if sp.spark_reached:
                    msg += (
                        f"；当期「{sp.banner_name}」已达 120 井（{sp.pulls_in_banner}/120），"
                        "记得领取直领 UP 且共享保底不受影响。"
                    )
                elif sp.remaining_to_spark <= 30:
                    msg += (
                        f"；当期 120 井仅差 {sp.remaining_to_spark} 抽"
                        f"（{sp.pulls_in_banner}/120），性价比极高！"
                    )
                else:
                    msg += f"；当期 120 井进度 {sp.pulls_in_banner}/{sp.spark_threshold}。"
            elif trekker.unmapped_banner_pulls > 0:
                msg += (
                    f"；另有 {trekker.unmapped_banner_pulls} 抽未归属已知期数，"
                    "更新 configs/banners.json 后可追踪当期 120 井。"
                )
            else:
                msg += "。"
            advice.append(msg)

        disc: PoolStats = stats.pools[PoolType.LIMITED_DISC]
        if disc.total_pulls > 0:
            advice.append(
                f"秘纹限时 120 保底已垫 {disc.current_hard_pity}/{disc.hard_pity_limit} 抽，"
                f"距保底还差 {disc.remaining_to_hard_pity} 抽。"
            )

        beginner: PoolStats = stats.pools[PoolType.BEGINNER]
        beginner_rule = self.config.rules.pools[PoolType.BEGINNER]
        if (
            beginner_rule.max_pulls is not None
            and 0 < beginner.total_pulls < beginner_rule.max_pulls
            and beginner.five_star_count == 0
        ):
            rem = beginner_rule.max_pulls - beginner.total_pulls
            advice.append(f"新手池还剩 {rem} 抽必出保底 5★，建议优先清完启程礼券。")

        if not advice:
            advice.append("当前各限定池尚未累计垫抽，建议囤满 120 井再下心仪卡池最稳妥。")
        return advice

    def _build_summary_comment(
        self,
        *,
        grade: str,
        score: float,
        dimensions: LuckDimensionScores,
        stats: AccountStats,
    ) -> str:
        if grade == "EX":
            return (
                f"星辉女神亲吻过的账号！综合手气超越全服 {score:.1f}% 理论玩家，"
                "出金如喝水，建议低调发群以免遭到朋友围攻。"
            )
        if grade == "S":
            return (
                f"熠熠生辉的欧洲血统（超越 {score:.1f}% 玩家），"
                "无论是出金速度还是定向祈愿都显著跑赢期望，继续保持这波好手气！"
            )
        if grade == "A":
            return (
                f"稳中有欧的幸运旅人（超越 {score:.1f}% 玩家），"
                "整体资源产出效率高于官方理论期望，日常下池体验相当舒适。"
            )
        if grade == "B":
            if dimensions.rate_up_accuracy < 35.0 and dimensions.gold_frequency >= 55.0:
                return (
                    f"综合表现稳健（超越 {score:.1f}% 玩家），出金不慢但有点爱歪，"
                    "属于典型的“金光不少、精准度随缘”型亚洲人。"
                )
            return (
                f"精准贴合官方数学期望的祥和亚洲人（超越 {score:.1f}% 玩家），"
                "不欧不非细水长流，做好 120 井规划即可轻松拿捏心仪旅人。"
            )
        if grade == "C":
            return (
                f"略带非洲气息的冒险之旅（超越 {score:.1f}% 玩家），"
                f"当前累计 {stats.total_pulls} 抽，切记“有井再下池”，把翻盘好运留给下一位本命！"
            )
        return (
            f"硬核保底机制深度体验官（超越 {score:.1f}% 玩家）……"
            "摸摸头，连非之后必有双黄反弹，下一次十连一定直接金光炸裂！"
        )
