"""基于 httpx 的分页抽卡记录采集器：支持游标/页码双模式、限流退避、增量早停与配置化字段映射。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from stella_gacha.collectors.base import (
    ApiResponseError,
    AuthExpiredError,
    BaseCollector,
    CollectedPayload,
    ProgressCallback,
    RateLimitError,
    RawPullRecord,
    SyncCancelledError,
    SyncProgress,
)
from stella_gacha.collectors.cache_extractor import (
    CacheUrlExtractor,
    mask_sensitive_url,
    normalize_and_validate_url,
)
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.schema import (
    FORBIDDEN_HTTP_HEADERS,
    ItemType,
    PaginationConfig,
    PaginationMode,
    PoolType,
    RecordSource,
    compute_record_hash,
)

MAX_SAME_ORIGIN_REDIRECTS = 3
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f<>]+")


def _sanitize_remote_message(raw: Any, *, max_len: int = 160) -> str:
    """清理服务端返回错误消息中的控制字符与潜在 HTML 标记，防止展示层注入。"""
    text = _CONTROL_CHARS_RE.sub(" ", str(raw or "")).strip()
    return text[:max_len]


def resolve_json_path(data: Mapping[str, Any], dotted_path: str) -> Any:
    """按点分路径（如 data.list）安全提取嵌套 JSON 字段。"""
    current: Any = data
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def build_page_url(
    *,
    base_url: str,
    pagination: PaginationConfig,
    pool_code: str,
    page: int,
    end_id: str,
) -> str:
    """构造单页分页请求 URL（保留原始鉴权参数，覆盖分页与卡池查询键）。"""
    parsed = urlsplit(base_url)
    pairs = list(parse_qsl(parsed.query, keep_blank_values=True))

    override_keys_lower = {
        pagination.pool_param.lower(),
        pagination.size_param.lower(),
        pagination.page_param.lower(),
        pagination.end_id_param.lower(),
    }
    filtered = [(k, v) for k, v in pairs if k.lower() not in override_keys_lower]
    filtered.append((pagination.pool_param, pool_code))
    filtered.append((pagination.size_param, str(pagination.page_size)))
    filtered.append((pagination.page_param, str(page)))
    if pagination.mode == PaginationMode.END_ID:
        filtered.append((pagination.end_id_param, end_id))

    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(filtered), ""))


class ResponseMapper:
    """依据 configs/api_profile.json 将服务端 JSON 响应解析为标准 RawPullRecord。"""

    def __init__(self, config: ConfigBundle) -> None:
        self.config = config
        self.mapping = config.api_profile.response_mapping

    def parse_page(
        self,
        payload: dict[str, Any],
        *,
        pool_type: PoolType,
    ) -> tuple[list[RawPullRecord], str | None]:
        """校验业务返回码并解析当前页记录列表与 UID。"""
        raw_code = payload.get(self.mapping.code_field)
        if raw_code is not None:
            try:
                code = int(raw_code)
            except (TypeError, ValueError) as exc:
                raise ApiResponseError(f"接口返回无法解析的业务状态码: {raw_code!r}") from exc

            msg = _sanitize_remote_message(payload.get(self.mapping.message_field, ""))
            if code in self.mapping.auth_expired_codes:
                raise AuthExpiredError(
                    f"抽卡链接已过期或授权无效（code={code} {msg}），"
                    "请在游戏内重新打开「招募记录」刷新缓存。"
                )
            if code in self.mapping.rate_limit_codes:
                raise RateLimitError(f"接口触发频率限制（code={code} {msg}）")
            if code not in self.mapping.success_codes:
                raise ApiResponseError(f"接口返回异常状态（code={code}）：{msg or '未知错误'}")

        raw_list = resolve_json_path(payload, self.mapping.list_path)
        if raw_list is None:
            return [], None
        if not isinstance(raw_list, list):
            raise ApiResponseError(
                f"响应路径 {self.mapping.list_path!r} 不是列表类型: {type(raw_list).__name__}"
            )

        fields = self.mapping.fields
        parsed_items: list[RawPullRecord] = []
        detected_uid: str | None = None

        for entry in raw_list:
            if not isinstance(entry, Mapping):
                continue

            raw_uid = entry.get(fields.uid)
            if detected_uid is None and raw_uid is not None and str(raw_uid).strip():
                detected_uid = str(raw_uid).strip()

            raw_remote_id = entry.get(fields.remote_id)
            remote_id = (
                str(raw_remote_id).strip()
                if raw_remote_id is not None and str(raw_remote_id).strip()
                else None
            )

            raw_item_id = entry.get(fields.item_id)
            item_id = (
                str(raw_item_id).strip()
                if raw_item_id is not None and str(raw_item_id).strip()
                else None
            )

            raw_name = entry.get(fields.item_name)
            item_name = str(raw_name).strip() if raw_name is not None else ""
            if not item_name and item_id:
                matched = self.config.find_item(item_id)
                item_name = matched.name if matched is not None else item_id
            if not item_name:
                raise ApiResponseError(
                    f"单条抽卡记录缺少物品名称字段: {_sanitize_remote_message(dict(entry))}"
                )

            raw_rarity = entry.get(fields.rarity)
            try:
                rarity = int(str(raw_rarity).strip())
            except (TypeError, ValueError) as exc:
                raise ApiResponseError(f"记录 {item_name!r} 缺少有效星级: {raw_rarity!r}") from exc

            raw_time = entry.get(fields.pulled_at)
            if raw_time is None or not str(raw_time).strip():
                raise ApiResponseError(f"记录 {item_name!r} 缺少抽卡时间字段")
            pulled_at = str(raw_time).strip()

            raw_type = entry.get(fields.item_type)
            item_type = self._resolve_item_type(raw_type, item_name, item_id, pool_type)

            # 精简留存单条负载用于排错（确保不含任何 URL/Token）
            safe_payload = json.dumps(
                {
                    "id": remote_id,
                    "name": item_name,
                    "item_id": item_id,
                    "rank_type": rarity,
                    "time": pulled_at,
                },
                ensure_ascii=False,
            )

            parsed_items.append(
                RawPullRecord(
                    remote_id=remote_id,
                    pool_type=pool_type,
                    item_name=item_name,
                    item_id=item_id,
                    item_type=item_type,
                    rarity=rarity,
                    pulled_at=pulled_at,
                    raw_payload=safe_payload,
                )
            )

        return parsed_items, detected_uid

    def _resolve_item_type(
        self,
        raw_type: Any,
        item_name: str,
        item_id: str | None,
        pool_type: PoolType,
    ) -> ItemType:
        if raw_type is not None:
            key = str(raw_type).strip()
            mapped = self.mapping.item_type_map.get(key) or self.mapping.item_type_map.get(
                key.lower()
            )
            if mapped is not None:
                return mapped

        dict_item = self.config.find_item(item_name) or (
            self.config.find_item(item_id) if item_id else None
        )
        if dict_item is not None:
            return dict_item.item_type
        return self.config.rules.pools[pool_type].item_category


class HttpGachaCollector(BaseCollector):
    """基于本地缓存明文链接或手动粘贴链接的 HTTP 分页抽卡采集器。"""

    def __init__(
        self,
        *,
        config: ConfigBundle,
        gacha_url: str,
        source: RecordSource = RecordSource.HTTP_CACHE,
        pools: Sequence[PoolType] | None = None,
        incremental: bool = True,
        existing_remote_ids: Mapping[PoolType, set[str]] | None = None,
        existing_hashes: Mapping[PoolType, set[str]] | None = None,
        account_id_for_hash: int | None = None,
        expected_uid: str | None = None,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_check: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self.api_profile = config.api_profile
        self.gacha_url = normalize_and_validate_url(gacha_url, self.api_profile.url_extraction)
        self.masked_url = mask_sensitive_url(
            self.gacha_url, self.api_profile.url_extraction.sensitive_query_params
        )
        self.source = source
        self.pools = (
            list(pools)
            if pools is not None
            else list(self.api_profile.pagination.pool_code_map.keys())
        )
        self.incremental = incremental
        self.existing_remote_ids = existing_remote_ids or {}
        self.existing_hashes = existing_hashes or {}
        self.account_id_for_hash = account_id_for_hash
        self.expected_uid = expected_uid.strip() if expected_uid else None
        self._injected_client = client
        self._sleep = sleep_fn
        self._cancel_check = cancel_check
        self._mapper = ResponseMapper(config)

    @classmethod
    def from_local_cache(
        cls,
        *,
        config: ConfigBundle,
        custom_game_dir: Path | None = None,
        custom_cache_file: Path | None = None,
        pools: Sequence[PoolType] | None = None,
        incremental: bool = True,
        existing_remote_ids: Mapping[PoolType, set[str]] | None = None,
        existing_hashes: Mapping[PoolType, set[str]] | None = None,
        account_id_for_hash: int | None = None,
        expected_uid: str | None = None,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        cancel_check: Callable[[], bool] | None = None,
    ) -> HttpGachaCollector:
        """一键扫描本地游戏缓存提取明文链接并构造 HTTP 采集器。"""
        extractor = CacheUrlExtractor(config.api_profile)
        extracted = extractor.extract_latest_url(
            custom_game_dir=custom_game_dir,
            custom_cache_file=custom_cache_file,
        )
        return cls(
            config=config,
            gacha_url=extracted.url,
            source=RecordSource.HTTP_CACHE,
            pools=pools,
            incremental=incremental,
            existing_remote_ids=existing_remote_ids,
            existing_hashes=existing_hashes,
            account_id_for_hash=account_id_for_hash,
            expected_uid=expected_uid,
            client=client,
            sleep_fn=sleep_fn,
            cancel_check=cancel_check,
        )

    def _check_cancelled(self) -> None:
        if self._cancel_check is not None and self._cancel_check():
            raise SyncCancelledError("用户已取消本次抽卡记录同步。")

    def _emit(
        self,
        callback: ProgressCallback | None,
        *,
        stage: str,
        message: str,
        pool_type: PoolType | None = None,
        page: int = 0,
        fetched_in_pool: int = 0,
    ) -> None:
        if callback is not None:
            callback(
                SyncProgress(
                    stage=stage,
                    pool_type=pool_type,
                    page=page,
                    fetched_in_pool=fetched_in_pool,
                    message=message,
                )
            )

    def _safe_headers(self) -> dict[str, str]:
        """运行时二次过滤，确保永不附带 Authorization/Cookie 等敏感自定义请求头。"""
        return {
            k: v
            for k, v in self.api_profile.pagination.headers.items()
            if k.strip().lower() not in FORBIDDEN_HTTP_HEADERS
        }

    def _get_with_safe_redirects(
        self,
        client: httpx.Client,
        url: str,
    ) -> httpx.Response:
        """禁止跨源自动重定向：仅允许严格同源且命中白名单的 HTTPS 重定向（最多 3 跳）。"""
        pagination = self.api_profile.pagination
        safe_headers = self._safe_headers()
        current_url = url
        orig_parts = urlsplit(url)
        orig_origin = (orig_parts.scheme.lower(), orig_parts.netloc.lower())

        for _ in range(MAX_SAME_ORIGIN_REDIRECTS + 1):
            response = client.get(
                current_url,
                headers=safe_headers,
                timeout=pagination.timeout_sec,
                follow_redirects=False,
            )
            if response.status_code not in (301, 302, 303, 307, 308):
                return response

            location = response.headers.get("location", "").strip()
            if not location:
                raise ApiResponseError("服务端返回空重定向目标，已中止请求")

            next_url = urljoin(current_url, location)
            next_parts = urlsplit(next_url)
            next_origin = (next_parts.scheme.lower(), next_parts.netloc.lower())
            if next_origin != orig_origin:
                raise ApiResponseError(
                    "安全拦截：检测到跨域或协议降级重定向，已中止请求以防止鉴权凭据外泄"
                )
            # 重定向目标同样强制重跑 S1/S3 主机白名单与 HTTPS 校验
            try:
                normalize_and_validate_url(next_url, self.api_profile.url_extraction)
            except ValueError as exc:
                err_txt = str(exc)
                if "有效鉴权参数" in err_txt:
                    raise ApiResponseError(
                        "服务端将请求重定向至无鉴权参数页面（可能为登录页、维护公告或授权已失效），"
                        "出于安全策略已中止跟随；请确认游戏未维护并在游戏内重新打开「招募记录」刷新链接。"
                    ) from exc
                raise ApiResponseError(f"安全拦截：重定向目标未通过校验（{err_txt}）") from exc
            current_url = next_url

        raise ApiResponseError("服务端重定向次数超过安全上限，已中止请求")

    def _sleep_cancellable(self, seconds: float) -> None:
        """可被取消的退避休眠，避免大退避窗口阻塞用户取消操作。"""
        if seconds <= 0:
            return
        if self._sleep is not time.sleep or seconds <= 0.25:
            self._sleep(seconds)
            self._check_cancelled()
            return
        remaining = seconds
        while remaining > 0:
            self._check_cancelled()
            step = min(0.25, remaining)
            self._sleep(step)
            remaining -= step
        self._check_cancelled()

    def _sanitize_transport_error(self, exc: httpx.TransportError) -> str:
        """脱敏网络传输错误消息，防止异常文本或异常链泄露含 authkey 的原始 URL。"""
        raw = str(exc)
        sensitive = self.api_profile.url_extraction.sensitive_query_params
        scrubbed = re.sub(
            r"https?://[^\s'\"<>]+",
            lambda m: mask_sensitive_url(m.group(0), sensitive),
            raw,
        )
        summary = _sanitize_remote_message(scrubbed)
        return f"{type(exc).__name__}({summary})" if summary else type(exc).__name__

    def _request_page_with_retry(
        self,
        client: httpx.Client,
        url: str,
        *,
        pool_type: PoolType,
    ) -> tuple[list[RawPullRecord], str | None]:
        pagination = self.api_profile.pagination
        last_exc: Exception | None = None

        for attempt in range(pagination.max_retries + 1):
            self._check_cancelled()
            try:
                response = self._get_with_safe_redirects(client, url)
                if response.status_code in (401, 403):
                    raise AuthExpiredError(
                        f"HTTP {response.status_code} 鉴权失败，抽卡链接已过期，"
                        "请重新打开游戏招募记录页刷新。"
                    )
                if response.status_code == 429 or response.status_code >= 500:
                    raise RateLimitError(f"服务端返回 HTTP {response.status_code}，准备退避重试")
                if response.status_code >= 400:
                    raise ApiResponseError(f"接口请求失败：HTTP {response.status_code}")

                try:
                    data = response.json()
                except ValueError as exc:
                    raise ApiResponseError("接口返回内容不是合法 JSON 格式") from exc
                if not isinstance(data, dict):
                    raise ApiResponseError("接口响应根结构必须为 JSON 对象")

                return self._mapper.parse_page(data, pool_type=pool_type)

            except AuthExpiredError:
                raise
            except (RateLimitError, httpx.TransportError) as exc:
                last_exc = exc
                if attempt >= pagination.max_retries:
                    if isinstance(exc, RateLimitError):
                        raise
                    safe_detail = self._sanitize_transport_error(exc)
                    # 用 from None 断开异常链，防止 exc.request.url 中 authkey 进 traceback
                    raise ApiResponseError(
                        f"网络请求在重试 {pagination.max_retries} 次后仍然失败: {safe_detail}"
                    ) from None
                backoff = min(max(pagination.request_interval_sec, 0.25) * (2**attempt), 30.0)
                self._sleep_cancellable(backoff)

        assert last_exc is not None
        raise last_exc

    def _is_known_remote(self, pool_type: PoolType, item: RawPullRecord) -> bool:
        known_remote = self.existing_remote_ids.get(pool_type)
        return bool(known_remote and item.remote_id is not None and item.remote_id in known_remote)

    def _flush_hash_batch(
        self,
        pool_type: PoolType,
        batch_newest_first: list[RawPullRecord],
    ) -> tuple[list[RawPullRecord], bool, bool]:
        """无 remote_id 同秒批次按旧->新重排校哈希，返回 (保留列表, 命中早停, 全命中)。"""
        if not batch_newest_first:
            return [], False, False
        known_hashes = self.existing_hashes.get(pool_type)
        if not known_hashes or self.account_id_for_hash is None:
            return list(batch_newest_first), False, False

        ordered_oldest_first = list(reversed(batch_newest_first))
        unmatched_oldest_first: list[RawPullRecord] = []
        hit_any = False
        for seq, item in enumerate(ordered_oldest_first):
            matched_item = self.config.find_item(item.item_name)
            canonical_name = matched_item.name if matched_item is not None else item.item_name
            candidate_hash = compute_record_hash(
                account_id=self.account_id_for_hash,
                pool_type=pool_type,
                pulled_at=item.pulled_at,
                seq_in_batch=seq if item.seq_in_batch is None else item.seq_in_batch,
                item_name=canonical_name,
                rarity=item.rarity,
            )
            if candidate_hash in known_hashes:
                hit_any = True
            else:
                unmatched_oldest_first.append(item)

        all_hit = hit_any and not unmatched_oldest_first
        return list(reversed(unmatched_oldest_first)), hit_any, all_hit

    def collect(
        self,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> CollectedPayload:
        """按配置遍历目标卡池并分页拉取抽卡历史，支持限流、多账号防误停与完整批次增量早停。"""
        pagination = self.api_profile.pagination
        all_items: list[RawPullRecord] = []
        early_stopped: list[PoolType] = []
        detected_uid: str | None = None
        effective_incremental = self.incremental
        uid_mismatch_warned = False

        self._emit(
            on_progress,
            stage="discover",
            message=f"已锁定脱敏链接：{self.masked_url}",
        )

        owns_client = self._injected_client is None
        client = self._injected_client or httpx.Client(follow_redirects=False)
        request_count = 0

        try:
            for pool_type in self.pools:
                pool_code = pagination.pool_code_map.get(pool_type)
                if not pool_code:
                    continue
                pool_name = self.config.rules.pools[pool_type].display_name
                pool_collected: list[RawPullRecord] = []
                pending_hash_batch: list[RawPullRecord] = []
                end_id = "0"

                for page in range(1, pagination.max_pages_per_pool + 1):
                    self._check_cancelled()
                    if request_count > 0 and pagination.request_interval_sec > 0:
                        self._sleep_cancellable(pagination.request_interval_sec)

                    req_url = build_page_url(
                        base_url=self.gacha_url,
                        pagination=pagination,
                        pool_code=pool_code,
                        page=page,
                        end_id=end_id,
                    )
                    request_count += 1
                    page_items, page_uid = self._request_page_with_retry(
                        client, req_url, pool_type=pool_type
                    )
                    if detected_uid is None and page_uid is not None:
                        detected_uid = page_uid
                    if (
                        effective_incremental
                        and self.expected_uid is not None
                        and page_uid is not None
                        and page_uid != self.expected_uid
                    ):
                        effective_incremental = False
                        if not uid_mismatch_warned:
                            uid_mismatch_warned = True
                            self._emit(
                                on_progress,
                                stage="fetch",
                                pool_type=pool_type,
                                page=page,
                                fetched_in_pool=len(pool_collected),
                                message=(
                                    "检测到接口 UID 与当前本地选中账号不一致，"
                                    "已自动切换为全量拉取以防止多账号误早停。"
                                ),
                            )

                    if not page_items:
                        break

                    hit_existing = False
                    for item in page_items:
                        if not effective_incremental:
                            pool_collected.append(item)
                            continue

                        if item.remote_id is not None:
                            if pending_hash_batch:
                                kept, batch_hit, _ = self._flush_hash_batch(
                                    pool_type, pending_hash_batch
                                )
                                pool_collected.extend(kept)
                                pending_hash_batch = []
                                if batch_hit:
                                    hit_existing = True
                                    break
                            if self._is_known_remote(pool_type, item):
                                hit_existing = True
                                break
                            pool_collected.append(item)
                        else:
                            if (
                                pending_hash_batch
                                and pending_hash_batch[0].pulled_at != item.pulled_at
                            ):
                                kept, batch_hit, _ = self._flush_hash_batch(
                                    pool_type, pending_hash_batch
                                )
                                pool_collected.extend(kept)
                                pending_hash_batch = []
                                if batch_hit:
                                    hit_existing = True
                                    break
                            pending_hash_batch.append(item)

                    is_last_page = len(page_items) < pagination.page_size
                    if not hit_existing and pending_hash_batch:
                        kept, batch_hit, all_hit = self._flush_hash_batch(
                            pool_type, pending_hash_batch
                        )
                        if is_last_page or all_hit:
                            pool_collected.extend(kept)
                            pending_hash_batch = []
                            if batch_hit:
                                hit_existing = True

                    self._emit(
                        on_progress,
                        stage="fetch",
                        pool_type=pool_type,
                        page=page,
                        fetched_in_pool=len(pool_collected) + len(pending_hash_batch),
                        message=(
                            f"正在拉取「{pool_name}」第 {page} 页，"
                            f"累计获取 {len(pool_collected) + len(pending_hash_batch)} 条"
                        ),
                    )

                    if hit_existing:
                        early_stopped.append(pool_type)
                        self._emit(
                            on_progress,
                            stage="fetch",
                            pool_type=pool_type,
                            page=page,
                            fetched_in_pool=len(pool_collected),
                            message=f"「{pool_name}」命中本地历史锚点，已触发增量早停",
                        )
                        break

                    if is_last_page:
                        break

                    if pagination.mode == PaginationMode.END_ID:
                        last_id = page_items[-1].remote_id
                        if not last_id or last_id == end_id:
                            break
                        end_id = last_id

                if pending_hash_batch:
                    kept, batch_hit, _ = self._flush_hash_batch(pool_type, pending_hash_batch)
                    pool_collected.extend(kept)
                    if batch_hit and pool_type not in early_stopped:
                        early_stopped.append(pool_type)

                # 服务端通常按新->旧倒序分页返回，反转为旧->新便于无 remote_id 批次自然保序
                pool_collected.reverse()
                all_items.extend(pool_collected)
        finally:
            if owns_client:
                client.close()

        self._emit(
            on_progress,
            stage="done",
            message=f"HTTP 拉取完成，共获取 {len(all_items)} 条记录",
        )
        return CollectedPayload(
            uid=detected_uid,
            source=self.source,
            masked_source_hint=self.masked_url,
            items=all_items,
            early_stopped_pools=early_stopped,
        )
