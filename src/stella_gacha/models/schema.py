"""核心数据模型、配置 Schema 与去重指纹算法。"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from datetime import datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
MAX_REGEX_LENGTH = 256
FORBIDDEN_HTTP_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "host",
        "x-forwarded-for",
        "x-api-key",
    }
)
FORBIDDEN_PATH_TOKENS = (
    "/etc/",
    "/proc/",
    "/sys/",
    "c:/windows",
    "c:\\windows",
    "%windir%",
    "%systemroot%",
    ".ssh",
    ".aws",
    ".gnupg",
    "google/chrome",
    "microsoft/edge",
)
_HOST_PATTERN_RE = re.compile(
    r"^(?:\*\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_BACKREF_RE = re.compile(r"(?<!\\)(?:\\\\)*(?:\\[1-9]|\(\?P=)")
_UNBOUNDED_BRACE_RE = re.compile(r"^\{(\d+)(?:,(\d*))?\}")


def is_unc_or_device_path(raw: str) -> bool:
    """判定路径是否为 Windows UNC 网络路径或设备路径（防范出站 SMB NTLMv2 凭据外泄）。"""
    cleaned = raw.strip()
    if not cleaned:
        return False
    return cleaned.lower().startswith(("\\\\", "//", "file:"))


def _has_catastrophic_redos_structure(pattern: str) -> str | None:
    """基于分组栈的静态结构扫描，拦截多层嵌套量词与带量词分支结构 ReDoS 风险。"""
    if _BACKREF_RE.search(pattern):
        return "包含可能导致回溯灾难（ReDoS）的反向引用"
    if pattern.count(".*") + pattern.count(".+") > 4:
        return "包含过多无界通配符（.* / .+），存在 ReDoS 回溯风险"

    stack: list[dict[str, bool]] = []
    in_char_class = False
    i = 0
    length = len(pattern)
    prev_was_quantifier = False

    while i < length:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            prev_was_quantifier = False
            continue
        if in_char_class:
            if ch == "]":
                in_char_class = False
            i += 1
            continue
        if ch == "[":
            in_char_class = True
            prev_was_quantifier = False
            i += 1
            continue
        if ch == "(":
            stack.append({"has_quantifier": False, "has_alternation": False})
            prev_was_quantifier = False
            if i + 1 < length and pattern[i + 1] == "?":
                # 跳过 (?..., 如 (?: / (?= / (?P<name> 等前缀，避免将 '?' 误判为量词
                i += 2
                continue
            i += 1
            continue
        if ch == "|":
            if stack:
                stack[-1]["has_alternation"] = True
            prev_was_quantifier = False
            i += 1
            continue
        if ch == ")":
            frame = stack.pop() if stack else {"has_quantifier": False, "has_alternation": False}
            # 检查分组闭合后是否紧跟重复量词（* / + / {m,} / {m,n}(n>1)）
            next_i = i + 1
            while next_i < length and pattern[next_i] in (" ", "\t"):
                next_i += 1
            group_repeated = False
            if next_i < length:
                nxt = pattern[next_i]
                if nxt in ("*", "+"):
                    group_repeated = True
                elif nxt == "{":
                    m = _UNBOUNDED_BRACE_RE.match(pattern[next_i:])
                    if m:
                        low_n = int(m.group(1))
                        high_s = m.group(2)
                        if high_s is None:
                            group_repeated = low_n > 1
                        elif high_s == "":
                            group_repeated = True
                        else:
                            group_repeated = int(high_s) > 1
            if group_repeated:
                if frame["has_quantifier"]:
                    return "包含可能导致回溯灾难（ReDoS）的多层嵌套量词结构"
                if frame["has_alternation"]:
                    return "包含可能导致回溯灾难（ReDoS）的重复分支结构"
            if stack and (frame["has_quantifier"] or group_repeated):
                stack[-1]["has_quantifier"] = True
            prev_was_quantifier = False
            i += 1
            continue
        if ch in ("*", "+"):
            if stack:
                stack[-1]["has_quantifier"] = True
            prev_was_quantifier = True
            i += 1
            continue
        if ch == "?":
            # 非惰性修饰符才记为量词
            if not prev_was_quantifier and stack:
                stack[-1]["has_quantifier"] = True
            prev_was_quantifier = False
            i += 1
            continue
        if ch == "{":
            m = _UNBOUNDED_BRACE_RE.match(pattern[i:])
            if m:
                low_n = int(m.group(1))
                high_s = m.group(2)
                is_rep = (
                    (high_s == "")
                    or (high_s is not None and int(high_s) > 1)
                    or (high_s is None and low_n > 1)
                )
                if is_rep and stack:
                    stack[-1]["has_quantifier"] = True
                prev_was_quantifier = True
                i += len(m.group(0))
                continue
        prev_was_quantifier = False
        i += 1
    return None


def validate_safe_regex(pattern: str, field_name: str) -> str:
    """校验正则表达式合法性、长度上限并静态拦截嵌套量词/重复分支 ReDoS 风险。"""
    if len(pattern) > MAX_REGEX_LENGTH:
        raise ValueError(f"{field_name} 长度超过安全上限 {MAX_REGEX_LENGTH} 字符")
    redos_reason = _has_catastrophic_redos_structure(pattern)
    if redos_reason is not None:
        raise ValueError(f"{field_name} {redos_reason}")
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"无效的 {field_name} 正则: {exc}") from exc
    if compiled.groups > 16:
        raise ValueError(f"{field_name} 捕获组数量过多（上限 16）")
    return pattern


def validate_host_allowlist_entry(entry: str) -> str:
    """校验主机白名单项，拒绝泛通配符（如 * 或 *.com）与裸 IP。"""
    normalized = entry.strip().lower()
    if not normalized or not _HOST_PATTERN_RE.match(normalized):
        raise ValueError(
            f"无效的白名单主机格式: {entry!r}（仅允许明确域名或 *.example.com 形式）"
        )
    bare = normalized[2:] if normalized.startswith("*.") else normalized
    if len(bare.split(".")) < 2:
        raise ValueError(f"白名单域名过于宽泛: {entry!r}")
    try:
        ipaddress.ip_address(bare)
    except ValueError:
        return normalized
    raise ValueError(f"白名单不允许使用裸 IP 地址: {entry!r}")


def is_host_in_allowlist(hostname: str, allowed_hosts: list[str]) -> bool:
    """严格判定主机名是否命中官方域名白名单（拒绝前缀伪造如 evil-yostar.cn）。"""
    host = hostname.strip().lower().rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    for rule in allowed_hosts:
        pattern = rule.strip().lower().rstrip(".")
        if pattern.startswith("*."):
            suffix = pattern[2:]
            if host == suffix or host.endswith("." + suffix):
                return True
        elif host == pattern:
            return True
    return False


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

    HTTP_CACHE = "http_cache"
    HTTP_MANUAL_URL = "http_manual_url"
    IMPORT = "import"
    MANUAL = "manual"


class PityResetMode(StrEnum):
    """硬保底重置触发条件。"""

    RATE_UP_5STAR = "rate_up_5star"
    ANY_5STAR = "any_5star"


class PaginationMode(StrEnum):
    """HTTP 抽卡历史接口分页模式。"""

    END_ID = "end_id"
    PAGE = "page"


# =============================================================================
# 配置文件模型（rules / banners / items / api_profile）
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


class CacheDiscoveryConfig(BaseModel):
    """本地游戏日志与 WebView 缓存路径探测配置（含路径穿越与敏感目录拦截）。"""

    model_config = ConfigDict(extra="forbid")

    log_files: list[str] = Field(default_factory=list, max_length=20)
    game_path_regex: str = Field(min_length=1)
    cache_relative_globs: list[str] = Field(default_factory=list, max_length=20)
    fallback_cache_globs: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("game_path_regex")
    @classmethod
    def _validate_regex(cls, pattern: str) -> str:
        return validate_safe_regex(pattern, "game_path_regex")

    @field_validator("cache_relative_globs")
    @classmethod
    def _validate_relative_globs(cls, globs: list[str]) -> list[str]:
        for item in globs:
            cleaned = item.strip()
            if not cleaned:
                raise ValueError("cache_relative_globs 不允许空路径")
            if (
                cleaned.startswith(("/", "\\", "%"))
                or ":" in cleaned
                or ".." in cleaned.replace("\\", "/").split("/")
                or "**" in cleaned
            ):
                raise ValueError(
                    f"cache_relative_globs 必须为不含 '..' 与 '**' 的相对路径: {item!r}"
                )
        return globs

    @field_validator("log_files", "fallback_cache_globs")
    @classmethod
    def _validate_host_globs(cls, paths: list[str]) -> list[str]:
        for item in paths:
            if is_unc_or_device_path(item):
                raise ValueError(
                    f"安全拦截：路径配置禁止使用 UNC 网络路径或设备路径: {item!r}"
                )
            normalized = item.strip().replace("\\", "/")
            if not normalized:
                raise ValueError("路径配置项不能为空")
            if ".." in normalized.split("/") or "**" in normalized:
                raise ValueError(f"路径配置禁止包含 '..' 或 '**': {item!r}")
            low = normalized.lower()
            for forbidden in FORBIDDEN_PATH_TOKENS:
                if forbidden.replace("\\", "/") in low:
                    raise ValueError(f"路径配置命中系统敏感目录限制: {item!r}")
        return paths


class UrlExtractionConfig(BaseModel):
    """缓存明文 URL 提取、域名白名单、HTTPS 强制与脱敏规则。"""

    model_config = ConfigDict(extra="forbid")

    url_pattern: str = Field(min_length=1)
    allowed_hosts: list[str] = Field(min_length=1, max_length=50)
    allow_insecure_http: bool = False
    auth_query_params: list[str] = Field(min_length=1, max_length=20)
    sensitive_query_params: list[str] = Field(default_factory=list, max_length=30)
    api_endpoint_override: str | None = None

    @field_validator("url_pattern")
    @classmethod
    def _validate_url_regex(cls, pattern: str) -> str:
        return validate_safe_regex(pattern, "url_pattern")

    @field_validator("allowed_hosts")
    @classmethod
    def _validate_allowed_hosts(cls, hosts: list[str]) -> list[str]:
        return [validate_host_allowlist_entry(h) for h in hosts]

    @model_validator(mode="after")
    def _validate_override_endpoint(self) -> UrlExtractionConfig:
        if self.api_endpoint_override is not None:
            cleaned = self.api_endpoint_override.strip()
            if not cleaned:
                self.api_endpoint_override = None
                return self
            parsed = urlsplit(cleaned)
            allowed_schemes = ("https", "http") if self.allow_insecure_http else ("https",)
            if parsed.scheme not in allowed_schemes:
                raise ValueError(
                    "api_endpoint_override 仅允许使用 https:// 协议（默认禁止明文 http://）"
                )
            if parsed.username or parsed.password:
                raise ValueError("api_endpoint_override 不允许携带内嵌凭据")
            hostname = parsed.hostname or ""
            if not is_host_in_allowlist(hostname, self.allowed_hosts):
                raise ValueError(
                    f"api_endpoint_override 主机 {hostname!r} 不在 allowed_hosts 白名单内"
                )
            self.api_endpoint_override = cleaned
        return self


class PaginationConfig(BaseModel):
    """HTTP 接口分页、限流、重试与安全请求头策略。"""

    model_config = ConfigDict(extra="forbid")

    mode: PaginationMode = PaginationMode.END_ID
    page_param: str = "page"
    size_param: str = "size"
    end_id_param: str = "end_id"
    pool_param: str = "gacha_type"
    page_size: int = Field(default=20, ge=1, le=200)
    request_interval_sec: float = Field(default=0.4, ge=0.0, le=30.0)
    timeout_sec: float = Field(default=10.0, gt=0.0, le=120.0)
    max_retries: int = Field(default=3, ge=0, le=10)
    max_pages_per_pool: int = Field(default=200, ge=1, le=5000)
    pool_code_map: dict[PoolType, str]
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("headers")
    @classmethod
    def _validate_safe_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        for key in headers:
            if key.strip().lower() in FORBIDDEN_HTTP_HEADERS:
                raise ValueError(
                    f"安全策略禁止在 pagination.headers 中配置敏感请求头: {key!r}"
                )
        return headers


class ResponseFieldMap(BaseModel):
    """接口响应列表项字段映射。"""

    model_config = ConfigDict(extra="forbid")

    remote_id: str = "id"
    uid: str = "uid"
    item_name: str = "name"
    item_id: str = "item_id"
    item_type: str = "item_type"
    rarity: str = "rank_type"
    pulled_at: str = "time"
    pool_code: str = "gacha_type"


class ResponseMappingConfig(BaseModel):
    """HTTP JSON 响应结构解析配置。"""

    model_config = ConfigDict(extra="forbid")

    code_field: str = "retcode"
    success_codes: list[int] = Field(default_factory=lambda: [0])
    auth_expired_codes: list[int] = Field(default_factory=lambda: [-101, 401, 403])
    rate_limit_codes: list[int] = Field(default_factory=lambda: [-110, 429])
    message_field: str = "message"
    list_path: str = "data.list"
    fields: ResponseFieldMap = Field(default_factory=ResponseFieldMap)
    item_type_map: dict[str, ItemType] = Field(default_factory=dict)


class ApiProfileConfig(BaseModel):
    """configs/api_profile.json 根模型。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = Field(min_length=1)
    profile_name: str = Field(min_length=1)
    description: str = ""
    cache_discovery: CacheDiscoveryConfig
    url_extraction: UrlExtractionConfig
    pagination: PaginationConfig
    response_mapping: ResponseMappingConfig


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
    source: RecordSource = RecordSource.HTTP_CACHE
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
    export_app_version: str = "0.1.0"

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
