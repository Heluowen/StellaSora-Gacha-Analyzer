"""采集层抽象基类、标准中间数据结构、进度回调与业务异常定义。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

from pydantic import BaseModel, Field, field_validator

from stella_gacha.models.schema import (
    Account,
    ItemType,
    PoolType,
    RecordSource,
    Region,
    validate_timestamp_str,
)


class CollectorError(Exception):
    """采集与导入模块通用异常基类。"""


class CacheNotFoundError(CollectorError):
    """未在本地缓存或日志中找到有效的招募记录链接。"""


class AuthExpiredError(CollectorError):
    """抽卡链接中的授权凭据已过期或无效。"""


class RateLimitError(CollectorError):
    """请求触发服务端频率限制且重试次数已耗尽。"""


class ApiResponseError(CollectorError):
    """HTTP 接口返回非预期状态码或数据结构无法解析。"""


class SyncCancelledError(CollectorError):
    """同步任务被用户主动取消。"""


class SyncProgress(BaseModel):
    """实时采集进度事件（供 CLI 日志或 Qt QThread 信号转发）。"""

    stage: str
    pool_type: PoolType | None = None
    page: int = Field(default=0, ge=0)
    fetched_in_pool: int = Field(default=0, ge=0)
    message: str


ProgressCallback = Callable[[SyncProgress], None]


class RawPullRecord(BaseModel):
    """尚未绑定 account_id 的标准化原始单抽记录。"""

    remote_id: str | None = None
    pool_type: PoolType
    banner_id: str | None = None
    item_name: str = Field(min_length=1, max_length=128)
    item_id: str | None = None
    item_type: ItemType = ItemType.UNKNOWN
    rarity: int = Field(ge=3, le=5)
    is_rate_up: bool | None = None
    pulled_at: str
    seq_in_batch: int | None = Field(default=None, ge=0)
    raw_payload: str | None = None

    @field_validator("item_name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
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
    def _validate_time(cls, value: str) -> str:
        return validate_timestamp_str(value)


class CollectedPayload(BaseModel):
    """任意采集器或文件导入器产出的统一待入库载荷。"""

    uid: str | None = None
    nickname: str | None = None
    region: Region | None = None
    source: RecordSource
    masked_source_hint: str = ""
    items: list[RawPullRecord] = Field(default_factory=list)
    early_stopped_pools: list[PoolType] = Field(default_factory=list)


class SyncPersistResult(BaseModel):
    """采集载荷经词典补全、去重并写入本地 SQLite 后的汇总结果。"""

    account: Account
    total_fetched: int = Field(ge=0)
    inserted: int = Field(ge=0)
    skipped_duplicates: int = Field(ge=0)
    early_stopped_pools: list[PoolType] = Field(default_factory=list)
    masked_source_hint: str = ""


class BaseCollector(ABC):
    """所有抽卡数据采集器的抽象基类。"""

    @abstractmethod
    def collect(
        self,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> CollectedPayload:
        """执行数据采集并返回标准 CollectedPayload。"""
