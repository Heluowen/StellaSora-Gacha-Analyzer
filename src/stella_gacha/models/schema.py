"""核心数据模型、配置 Schema 与去重指纹算法。"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def validate_safe_uid(uid: str) -> str:
    """清洗并校验 UID，禁止路径穿越符与控制字符。"""
    cleaned = uid.strip()
    if not cleaned:
        raise ValueError("UID 不能为空白字符")
    if any(ch in cleaned for ch in ("/", "\\", "\x00", "\r", "\n")) or ".." in cleaned:
        raise ValueError(f"UID 包含非法路径字符: {uid!r}")
    return cleaned


def validate_timestamp_str(value: str) -> str:
    """校验并规范化时间字符串为 YYYY-MM-DD HH:MM:SS。"""
    cleaned = value.strip().replace("T", " ").replace("/", "-")
    try:
        parsed = datetime.strptime(cleaned, TIMESTAMP_FORMAT)
    except ValueError as exc:
        raise ValueError(
            f"时间格式无效: {value!r}，期望格式为 {TIMESTAMP_FORMAT}"
        ) from exc
    return parsed.strftime(TIMESTAMP_FORMAT)


def compute_record_hash(
    *,
    account_id: int,
    pool_type: PoolType | str,
    pulled_at: str,
    seq_in_batch: int,
    item_name: str,
    rarity: int,
) -> str:
    """生成确定性 SHA256 记录指纹，用于无 remote_id 场景下的幂等去重。"""
    raw = (
        f"{account_id}|{PoolType(pool_type).value}|{pulled_at}|"
        f"{seq_in_batch}|{item_name.strip()}|{rarity}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# =============================================================================
# 枚举定义
# =============================================================================


class Region(StrEnum):
    """游戏服务器区服。"""

    CN = "cn"
    GLOBAL = "global"
    JP = "jp"


class PoolType(StrEnum):
    """《星塔旅人》卡池大类。"""

    LIMITED_TREKKER = "limited_trekker"
    LIMITED_DISC = "limited_disc"
    STANDARD_TREKKER = "standard_trekker"
    STANDARD_DISC = "standard_disc"
    BEGINNER = "beginner"


class ItemType(StrEnum):
    """招募产出物类别。"""

    TREKKER = "trekker"
    DISC = "disc"
    UNKNOWN = "unknown"


class RecordSource(StrEnum):
    """抽卡记录来源渠道。"""

    OCR = "ocr"
    IMPORT = "import"
    MANUAL = "manual"


class PityResetMode(StrEnum):
    """硬保底重置触发条件。"""

    RATE_UP_5STAR = "rate_up_5star"
    ANY_5STAR = "any_5star"


# =============================================================================
# 配置文件模型（rules / banners / items）
# =============================================================================


class PullCostConfig(BaseModel):
    """单抽货币消耗配置。"""

    model_config = ConfigDict(extra="forbid")

    currency_name: str = Field(min_length=1)
    per_pull: int = Field(gt=0)


class PoolRule(BaseModel):
    """单个卡池类型的概率与保底/井规则。"""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1)
    item_category: ItemType
    rates: dict[int, float]
    rate_up_share_5star: float | None = Field(default=None, ge=0.0, le=1.0)
    hard_pity: int = Field(gt=0)
    max_pulls: int | None = Field(default=None, gt=0)
    hard_pity_carries_over: bool = True
    hard_pity_resets_on: PityResetMode = PityResetMode.ANY_5STAR
    spark_threshold: int | None = Field(default=None, gt=0)
    spark_carries_over: bool = False
    spark_resets_hard_pity: bool = False
    soft_pity_start: int | None = Field(default=None, gt=0)
    four_star_guarantee: int | None = Field(default=10, gt=0)

    @field_validator("rates")
    @classmethod
    def _validate_rates(cls, rates: dict[int, float]) -> dict[int, float]:
        expected_keys = {3, 4, 5}
        if set(rates.keys()) != expected_keys:
            raise ValueError(
                f"rates 必须精确包含星级键 {expected_keys}，当前为 {set(rates.keys())}"
            )
        for star, prob in rates.items():
            if not (0.0 <= prob <= 1.0):
                raise ValueError(f"{star}★ 概率必须在 [0, 1] 区间内，当前为 {prob}")
        total = sum(rates.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"各星级基础概率之和必须为 1.0，当前为 {total:.6f}")
        return rates

    @model_validator(mode="after")
    def _validate_pity_bounds(self) -> PoolRule:
        if self.soft_pity_start is not None and self.soft_pity_start >= self.hard_pity:
            raise ValueError("soft_pity_start 必须小于 hard_pity")
        return self


class RulesConfig(BaseModel):
    """configs/rules.json 根模型。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(min_length=1)
    game_version_note: str = ""
    pull_cost: PullCostConfig
    pools: dict[PoolType, PoolRule]

    @field_validator("pools")
    @classmethod
    def _validate_all_pools_present(
        cls, pools: dict[PoolType, PoolRule]
    ) -> dict[PoolType, PoolRule]:
        missing = [pt.value for pt in PoolType if pt not in pools]
        if missing:
            raise ValueError(f"rules.json 缺少以下卡池规则定义: {missing}")
        return pools


class BannerConfig(BaseModel):
    """单期限定卡池时间表配置。"""

    model_config = ConfigDict(extra="forbid")

    banner_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    pool_type: PoolType
    start_at: str
    end_at: str
    rate_up_5star: list[str] = Field(default_factory=list)
    rate_up_4star: list[str] = Field(default_factory=list)

    @field_validator("start_at", "end_at")
    @classmethod
    def _validate_dates(cls, value: str) -> str:
        return validate_timestamp_str(value)

    @model_validator(mode="after")
    def _validate_range(self) -> BannerConfig:
        if self.start_at > self.end_at:
            raise ValueError(f"卡池 {self.banner_id} 的 start_at 晚于 end_at")
        return self


class BannersConfig(BaseModel):
    """configs/banners.json 根模型。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(min_length=1)
    banners: list[BannerConfig]

    @field_validator("banners")
    @classmethod
    def _validate_unique_ids(cls, banners: list[BannerConfig]) -> list[BannerConfig]:
        seen: set[str] = set()
        for banner in banners:
            if banner.banner_id in seen:
                raise ValueError(f"发现重复的 banner_id: {banner.banner_id}")
            seen.add(banner.banner_id)
        return banners


class ItemConfig(BaseModel):
    """单个旅人/秘纹词典项。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    item_type: ItemType
    rarity: int = Field(ge=3, le=5)
    is_limited: bool = False


class ItemsConfig(BaseModel):
    """configs/items.json 根模型。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(min_length=1)
    items: list[ItemConfig]

    @field_validator("items")
    @classmethod
    def _validate_unique_items(cls, items: list[ItemConfig]) -> list[ItemConfig]:
        seen: set[str] = set()
        for item in items:
            if item.id in seen:
                raise ValueError(f"发现重复的物品 ID: {item.id}")
            seen.add(item.id)
        return items


# =============================================================================
# 业务实体与持久化模型（accounts / gacha_records / luck_snapshots / SSGF）
# =============================================================================


class AccountCreate(BaseModel):
    """创建账号入参。"""

    uid: str = Field(min_length=1, max_length=64)
    nickname: str = Field(default="旅人账号", min_length=1, max_length=64)
    region: Region = Region.CN

    @field_validator("uid")
    @classmethod
    def _validate_uid(cls, value: str) -> str:
        return validate_safe_uid(value)

    @field_validator("nickname")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("字段不能为空白字符")
        return stripped


class Account(AccountCreate):
    """持久化账号实体。"""

    id: int
    created_at: str


class GachaRecordCreate(BaseModel):
    """写入单条抽卡记录的入参模型。"""

    account_id: int = Field(gt=0)
    remote_id: str | None = None
    pool_type: PoolType
    banner_id: str | None = None
    item_name: str = Field(min_length=1, max_length=128)
    item_type: ItemType = ItemType.UNKNOWN
    rarity: int = Field(ge=3, le=5)
    is_rate_up: bool | None = None
    pulled_at: str
    seq_in_batch: int = Field(default=0, ge=0)
    source: RecordSource = RecordSource.OCR
    raw_payload: str | None = None
    record_hash: str | None = None

    @field_validator("item_name")
    @classmethod
    def _clean_item_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("item_name 不能为空")
        return cleaned

    @field_validator("remote_id")
    @classmethod
    def _clean_remote_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("pulled_at")
    @classmethod
    def _validate_pulled_at(cls, value: str) -> str:
        return validate_timestamp_str(value)

    @model_validator(mode="after")
    def _populate_hash(self) -> GachaRecordCreate:
        if not self.record_hash:
            self.record_hash = compute_record_hash(
                account_id=self.account_id,
                pool_type=self.pool_type,
                pulled_at=self.pulled_at,
                seq_in_batch=self.seq_in_batch,
                item_name=self.item_name,
                rarity=self.rarity,
            )
        return self


class GachaRecord(GachaRecordCreate):
    """持久化抽卡记录实体。"""

    id: int
    record_hash: str
    created_at: str


class RecordFilter(BaseModel):
    """历史记录多条件查询参数。"""

    account_id: int = Field(gt=0)
    pool_type: PoolType | None = None
    rarity: int | None = Field(default=None, ge=3, le=5)
    item_type: ItemType | None = None
    source: RecordSource | None = None
    keyword: str | None = None
    limit: int | None = Field(default=None, gt=0)
    offset: int = Field(default=0, ge=0)


class InsertBatchResult(BaseModel):
    """批量写入抽卡记录的去重统计结果。"""

    total: int = Field(ge=0)
    inserted: int = Field(ge=0)
    skipped_duplicates: int = Field(ge=0)


class LuckSnapshotCreate(BaseModel):
    """写入欧非评估历史快照入参。"""

    account_id: int = Field(gt=0)
    total_pulls: int = Field(ge=0)
    composite_score: float = Field(ge=0.0, le=100.0)
    grade: str = Field(min_length=1, max_length=16)
    title: str = Field(min_length=1, max_length=64)
    snapshot_data: dict[str, Any] = Field(default_factory=dict)


class LuckSnapshot(LuckSnapshotCreate):
    """持久化欧非历史快照实体。"""

    id: int
    created_at: str


class SsgfInfo(BaseModel):
    """SSGF v1 交换文件头部元信息。"""

    ssgf_version: str = "1.0"
    uid: str = Field(min_length=1, max_length=64)
    nickname: str = Field(default="旅人账号", max_length=64)
    region: Region = Region.CN
    exported_at: str
    export_app: str = "StellaSora-Gacha-Analyzer"
    export_app_version: str = "1.0.0"

    @field_validator("uid")
    @classmethod
    def _validate_uid(cls, value: str) -> str:
        return validate_safe_uid(value)

    @field_validator("exported_at")
    @classmethod
    def _validate_exported_at(cls, value: str) -> str:
        return validate_timestamp_str(value)


class SsgfRecordItem(BaseModel):
    """SSGF v1 交换文件单条抽卡记录。"""

    remote_id: str | None = None
    pool_type: PoolType
    banner_id: str | None = None
    item_name: str = Field(min_length=1, max_length=128)
    item_type: ItemType = ItemType.UNKNOWN
    rarity: int = Field(ge=3, le=5)
    is_rate_up: bool | None = None
    pulled_at: str
    seq_in_batch: int = Field(default=0, ge=0)

    @field_validator("item_name")
    @classmethod
    def _clean_item_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("item_name 不能为空")
        return cleaned

    @field_validator("pulled_at")
    @classmethod
    def _validate_pulled_at(cls, value: str) -> str:
        return validate_timestamp_str(value)


class SsgfDocument(BaseModel):
    """SSGF v1 标准导出/导入文档模型。"""

    model_config = ConfigDict(populate_by_name=True)

    info: SsgfInfo
    records: list[SsgfRecordItem] = Field(
        default_factory=list,
        validation_alias="list",
        serialization_alias="list",
    )
