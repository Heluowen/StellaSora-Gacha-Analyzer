"""Phase 3 核心测试：模拟 Chromium data_2 缓存明文提取 + httpx.MockTransport 全链路分页采集。"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from stella_gacha.collectors.base import (
    AuthExpiredError,
    CacheNotFoundError,
    RateLimitError,
    SyncCancelledError,
    SyncProgress,
)
from stella_gacha.collectors.cache_extractor import (
    CacheUrlExtractor,
    mask_sensitive_url,
)
from stella_gacha.collectors.dedup import persist_collected_payload
from stella_gacha.collectors.http_collector import HttpGachaCollector
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import PoolType, RecordFilter
from stella_gacha.paths import get_app_paths


def _write_fake_chromium_data2(cache_file: Path, urls: list[str]) -> None:
    """构造逼真的 Chromium/WebView2 data_2 二进制缓存块（含杂音字节、1/0/ 与 NUL 分隔）。"""
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    parts: list[bytes] = [b"\x00\x01\xffSTELLA_CACHE_HEADER\x00\x00"]
    for url in urls:
        parts.append(b"1/0/" + url.encode("utf-8") + b"\x00\x00\xab\xcd")
    parts.append(b"1/0/https://cdn.example.com/static/banner.png\x00")
    cache_file.write_bytes(b"".join(parts))


def test_cache_extractor_reads_latest_url_and_masks_secret(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)
    game_dir = tmp_path / "StellaSoraGame"
    log_file = tmp_path / "Player.log"
    log_file.write_text(
        f"Mono path[0] = '{game_dir}/StellaSora_Data/Managed'\n",
        encoding="utf-8",
    )
    loader.save_override(
        "api_profile",
        {
            "cache_discovery": {
                "log_files": [str(log_file)],
                "fallback_cache_globs": [],
            },
            "url_extraction": {
                "allowed_hosts": ["api.stellasora.example"],
            },
        },
    )
    config = loader.load()

    old_url = "https://api.stellasora.example/api/gacha/record?gacha_type=11&authkey=OLD_SECRET_1111"
    new_url = "https://api.stellasora.example/api/gacha/record?gacha_type=11&authkey=LIVE_SECRET_A9F2&lang=zh-cn"
    cache_file = game_dir / "webCaches" / "2.28.0.0" / "Cache" / "Cache_Data" / "data_2"
    _write_fake_chromium_data2(cache_file, [old_url, new_url])

    extractor = CacheUrlExtractor(config.api_profile)
    extracted = extractor.extract_latest_url()
    assert extracted.url == new_url
    assert extracted.matched_count == 2
    assert extracted.source_file == cache_file.resolve()
    # 严禁暴露明文 authkey
    assert "LIVE_SECRET" not in extracted.masked_url
    assert "****A9F2" in extracted.masked_url

    # 独立脱敏函数校验多参数脱敏
    masked_multi = mask_sensitive_url(
        "https://x.test/gacha?token=MY_TOKEN_9876&sign=ab&page=1",
        ["token", "sign"],
    )
    assert "MY_TOKEN" not in masked_multi
    assert "****9876" in masked_multi
    assert "sign=****" in masked_multi
    assert "page=1" in masked_multi


def test_cache_extractor_raises_friendly_error_when_missing(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)
    loader.save_override(
        "api_profile",
        {"cache_discovery": {"log_files": [], "fallback_cache_globs": []}},
    )
    extractor = CacheUrlExtractor(loader.load().api_profile)
    with pytest.raises(CacheNotFoundError, match="招募记录"):
        extractor.extract_latest_url()


def test_http_collector_end_to_end_pagination_and_incremental_early_stop(tmp_path: Path) -> None:
    """全链路验证：data_2 缓存提取 -> end_id 多页拉取 -> 入库 -> 增量同步命中锚点提前早停。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)
    # 设定每页 2 条以触发多页分页，便于验证游标推进与早停
    loader.save_override(
        "api_profile",
        {
            "url_extraction": {
                "allowed_hosts": ["api.stellasora.example"],
            },
            "pagination": {
                "page_size": 2,
                "request_interval_sec": 0.25,
                "max_retries": 2,
            },
        },
    )
    config = loader.load()

    secret_token = "TOP_SECRET_AUTH_KEY_7788"
    cache_file = tmp_path / "fake_game" / "Cache" / "Cache_Data" / "data_2"
    _write_fake_chromium_data2(
        cache_file,
        [f"https://api.stellasora.example/gacha/log?authkey={secret_token}&region=cn"],
    )

    # 服务端全量 5 条旅人池记录（按新 -> 旧倒序）+ 1 条秘纹池记录
    trekker_server_rows: list[dict[str, Any]] = [
        {
            "id": "2005",
            "uid": "1000888",
            "name": "希娅",
            "item_type": "旅人",
            "rank_type": "5",
            "time": "2025-10-29 21:05:00",
            "gacha_type": "11",
        },
        {
            "id": "2004",
            "uid": "1000888",
            "name": "杏子",
            "item_type": "旅人",
            "rank_type": "4",
            "time": "2025-10-29 21:05:00",
            "gacha_type": "11",
        },
        {
            "id": "2003",
            "uid": "1000888",
            "name": "星尘碎片",
            "item_type": "秘纹",
            "rank_type": "3",
            "time": "2025-10-29 21:05:00",
            "gacha_type": "11",
        },
        {
            "id": "2002",
            "uid": "1000888",
            "name": "千都世",
            "item_type": "旅人",
            "rank_type": "5",
            "time": "2025-10-21 19:30:00",
            "gacha_type": "11",
        },
        {
            "id": "2001",
            "uid": "1000888",
            "name": "旅人徽章",
            "item_type": "秘纹",
            "rank_type": "3",
            "time": "2025-10-21 19:30:00",
            "gacha_type": "11",
        },
    ]
    disc_server_rows: list[dict[str, Any]] = [
        {
            "id": "3001",
            "uid": "1000888",
            "name": "波光漫游",
            "item_type": "秘纹",
            "rank_type": "5",
            "time": "2025-10-29 21:10:00",
            "gacha_type": "12",
        }
    ]

    requested_calls: list[tuple[str, str]] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        qs = parse_qs(urlsplit(str(request.url)).query)
        gtype = qs["gacha_type"][0]
        end_id = qs.get("end_id", ["0"])[0]
        size = int(qs["size"][0])
        requested_calls.append((gtype, end_id))

        source_rows = trekker_server_rows if gtype == "11" else disc_server_rows
        if end_id == "0":
            slice_rows = source_rows[:size]
        else:
            start_idx = next(
                (i + 1 for i, r in enumerate(source_rows) if r["id"] == end_id),
                len(source_rows),
            )
            slice_rows = source_rows[start_idx : start_idx + size]
        return httpx.Response(
            200, json={"retcode": 0, "message": "OK", "data": {"list": slice_rows}}
        )

    sleeps: list[float] = []
    progress_events: list[SyncProgress] = []

    with (
        httpx.Client(transport=httpx.MockTransport(mock_handler)) as mock_client,
        Database(tmp_path / "sync.db") as db,
    ):
        # 1) 首次全量同步（从缓存提取链接并拉取旅人+秘纹双池）
        collector1 = HttpGachaCollector.from_local_cache(
            config=config,
            custom_cache_file=cache_file,
            pools=[PoolType.LIMITED_TREKKER, PoolType.LIMITED_DISC],
            client=mock_client,
            sleep_fn=sleeps.append,
        )
        payload1 = collector1.collect(on_progress=progress_events.append)
        assert payload1.uid == "1000888"
        assert len(payload1.items) == 6
        assert requested_calls == [("11", "0"), ("11", "2004"), ("11", "2002"), ("12", "0")]
        assert len(sleeps) == 3  # 4 次请求之间共触发 3 次限流间隔

        # 安全检查：明文 authkey 绝不能泄漏到脱敏提示、进度消息或 raw_payload 中
        assert secret_token not in payload1.masked_source_hint
        assert all(secret_token not in ev.message for ev in progress_events)
        assert all(secret_token not in (it.raw_payload or "") for it in payload1.items)

        persisted1 = persist_collected_payload(db=db, config=config, payload=payload1)
        assert persisted1.inserted == 6
        assert persisted1.skipped_duplicates == 0

        # 2) 服务端新增 2 条最新旅人抽卡记录（2007, 2006），再次执行增量同步
        trekker_server_rows.insert(
            0,
            {
                "id": "2006",
                "uid": "1000888",
                "name": "旧日风铃",
                "item_type": "秘纹",
                "rank_type": "3",
                "time": "2025-10-30 10:00:00",
                "gacha_type": "11",
            },
        )
        trekker_server_rows.insert(
            0,
            {
                "id": "2007",
                "uid": "1000888",
                "name": "希娅",
                "item_type": "旅人",
                "rank_type": "5",
                "time": "2025-10-30 10:00:00",
                "gacha_type": "11",
            },
        )
        requested_calls.clear()

        existing_map = {
            pt: db.get_existing_remote_ids(persisted1.account.id, pool_type=pt)
            for pt in (PoolType.LIMITED_TREKKER, PoolType.LIMITED_DISC)
        }
        collector2 = HttpGachaCollector.from_local_cache(
            config=config,
            custom_cache_file=cache_file,
            pools=[PoolType.LIMITED_TREKKER, PoolType.LIMITED_DISC],
            incremental=True,
            existing_remote_ids=existing_map,
            client=mock_client,
            sleep_fn=sleeps.append,
        )
        payload2 = collector2.collect()

        # 旅人池第 1 页拿 2007/2006，第 2 页遇到已入库的 2005 立即早停（不再请求第 3/4 页！）
        assert requested_calls == [("11", "0"), ("11", "2006"), ("12", "0")]
        assert PoolType.LIMITED_TREKKER in payload2.early_stopped_pools
        assert PoolType.LIMITED_DISC in payload2.early_stopped_pools
        assert [it.remote_id for it in payload2.items] == ["2006", "2007"]

        persisted2 = persist_collected_payload(
            db=db, config=config, payload=payload2, target_account=persisted1.account
        )
        assert persisted2.inserted == 2
        assert persisted2.skipped_duplicates == 0
        assert len(db.list_records(RecordFilter(account_id=persisted1.account.id))) == 8


def test_http_collector_rate_limit_retry_auth_expired_and_cancel(tmp_path: Path) -> None:
    """校验限流指数退避重试、鉴权过期零重试立刻报错与用户取消同步。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)
    loader.save_override(
        "api_profile",
        {
            "url_extraction": {
                "allowed_hosts": ["api.stellasora.example"],
            },
            "pagination": {
                "mode": "page",
                "page_size": 2,
                "request_interval_sec": 0.1,
                "max_retries": 2,
            },
        },
    )
    config = loader.load()
    url = "https://api.stellasora.example/gacha/log?authkey=VALID_9999"

    # 1. 第 1 次 HTTP 429，第 2 次业务码 -110，第 3 次成功（PAGE 模式）
    attempts = 0
    backoff_sleeps: list[float] = []

    def flaky_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, text="Too Many Requests")
        if attempts == 2:
            return httpx.Response(200, json={"retcode": -110, "message": "visit too frequently"})
        return httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {
                    "list": [
                        {
                            "id": "9001",
                            "uid": "777",
                            "name": "千都世",
                            "item_type": "旅人",
                            "rank_type": 5,
                            "time": "2025-10-21 12:00:00",
                        }
                    ]
                },
            },
        )

    with httpx.Client(transport=httpx.MockTransport(flaky_handler)) as client:
        col = HttpGachaCollector(
            config=config,
            gacha_url=url,
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=backoff_sleeps.append,
        )
        payload = col.collect()
    assert attempts == 3
    assert len(backoff_sleeps) == 2
    assert backoff_sleeps[1] > backoff_sleeps[0]  # 指数退避递增
    assert len(payload.items) == 1

    # 2. 限流重试耗尽抛出 RateLimitError
    always_429_calls = 0

    def always_429(_: httpx.Request) -> httpx.Response:
        nonlocal always_429_calls
        always_429_calls += 1
        return httpx.Response(429)

    with (
        httpx.Client(transport=httpx.MockTransport(always_429)) as client,
        pytest.raises(RateLimitError),
    ):
        HttpGachaCollector(
            config=config,
            gacha_url=url,
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    assert always_429_calls == 3  # 首次 + 2 次重试

    # 3. 鉴权过期（retcode=-101）绝不浪费重试，立刻抛出 AuthExpiredError
    expired_calls = 0

    def expired_handler(_: httpx.Request) -> httpx.Response:
        nonlocal expired_calls
        expired_calls += 1
        return httpx.Response(200, json={"retcode": -101, "message": "authkey timeout"})

    with (
        httpx.Client(transport=httpx.MockTransport(expired_handler)) as client,
        pytest.raises(AuthExpiredError, match="已过期"),
    ):
        HttpGachaCollector(
            config=config,
            gacha_url=url,
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    assert expired_calls == 1

    # 4. 取消回调立即中断同步
    with (
        httpx.Client(transport=httpx.MockTransport(expired_handler)) as client,
        pytest.raises(SyncCancelledError),
    ):
        HttpGachaCollector(
            config=config,
            gacha_url=url,
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
            cancel_check=lambda: True,
        ).collect()
