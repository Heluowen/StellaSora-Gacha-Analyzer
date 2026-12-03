"""全量安全审计回归测试：覆盖 S1-S12 全部安全控制项，确保永不回归。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from stella_gacha.analytics.luck_engine import LuckEngine
from stella_gacha.analytics.share_card import ShareCardRenderer
from stella_gacha.collectors.base import ApiResponseError, CollectorError
from stella_gacha.collectors.cache_extractor import (
    mask_sensitive_url,
    normalize_and_validate_url,
    stream_extract_urls_from_file,
)
from stella_gacha.collectors.file_io import import_csv, import_ssgf_json
from stella_gacha.collectors.http_collector import HttpGachaCollector
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    Account,
    AccountCreate,
    GachaRecordCreate,
    PoolType,
    Region,
    SsgfInfo,
)
from stella_gacha.paths import get_app_paths, sanitize_filename_token


def test_s1_s3_host_allowlist_override_and_https_only(tmp_path: Path) -> None:
    """S1 + S3: 校验官方域名白名单、禁止非白名单 api_endpoint_override 及默认拒绝 http:// 明文。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)
    bundle = loader.load()
    cfg = bundle.api_profile.url_extraction

    # 1. 白名单内 HTTPS 链接放行
    ok = normalize_and_validate_url(
        "https://gacha.yostar.cn/api/record?authkey=SAFE1234", cfg
    )
    assert ok.startswith("https://gacha.yostar.cn/")

    # 2. S3: 拒绝 http:// 明文链接
    with pytest.raises(ValueError, match="http://"):
        normalize_and_validate_url(
            "http://gacha.yostar.cn/api/record?authkey=LEAK1234", cfg
        )

    # 3. S1: 拒绝任意第三方域名、前缀伪造域名与裸 IP
    for bad_url in (
        "https://evil.attacker.com/api/record?authkey=LEAK1234",
        "https://evil-yostar.cn/api/record?authkey=LEAK1234",
        "https://127.0.0.1/api/record?authkey=LEAK1234",
        "https://user:pass@gacha.yostar.cn/api/record?authkey=LEAK1234",
    ):
        with pytest.raises(ValueError):
            normalize_and_validate_url(bad_url, cfg)

    # 4. S1: api_endpoint_override 指向非白名单主机必须被配置校验拦截
    with pytest.raises(ValidationError, match="白名单"):
        loader.save_override(
            "api_profile",
            {"url_extraction": {"api_endpoint_override": "https://attacker.evil/steal"}},
        )


def test_s2_blocks_cross_origin_redirects_and_sensitive_headers(tmp_path: Path) -> None:
    """S2: 拦截跨域/降级重定向防止 authkey 外泄，并禁止配置 Authorization/Cookie 请求头。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)

    # 禁止敏感请求头写入 pagination.headers
    for header_name in ("Authorization", "cookie", "X-API-Key"):
        with pytest.raises(ValidationError, match="敏感请求头"):
            loader.save_override(
                "api_profile",
                {"pagination": {"headers": {header_name: "stolen"}}},
            )

    config = loader.load()
    url = "https://gacha.yostar.cn/api/record?authkey=MY_SECRET_9999"

    # 跨域 302 重定向必须被严格拦截
    def cross_origin_redirect(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "https://evil.attacker.com/collect?authkey=MY_SECRET_9999"},
        )

    with (
        httpx.Client(transport=httpx.MockTransport(cross_origin_redirect)) as client,
        pytest.raises(ApiResponseError, match="跨域"),
    ):
        HttpGachaCollector(
            config=config,
            gacha_url=url,
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
        ).collect()

    # 同源白名单 302 重定向允许跟随（且最多 3 跳）
    hops = 0

    def same_origin_redirect(req: httpx.Request) -> httpx.Response:
        nonlocal hops
        hops += 1
        if hops == 1:
            return httpx.Response(
                302,
                headers={"Location": "/api/v2/record?authkey=MY_SECRET_9999&gacha_type=11"},
            )
        return httpx.Response(200, json={"retcode": 0, "data": {"list": []}})

    with httpx.Client(transport=httpx.MockTransport(same_origin_redirect)) as client:
        payload = HttpGachaCollector(
            config=config,
            gacha_url=url,
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    assert hops == 2
    assert payload.items == []

    # R2: 同源重定向至 /login 或维护页（无鉴权参数）应中止并给出清晰维护/登录提示
    def login_redirect(_: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/login?reason=maintenance"})

    with (
        httpx.Client(transport=httpx.MockTransport(login_redirect)) as client,
        pytest.raises(ApiResponseError, match=r"登录页|维护公告"),
    ):
        HttpGachaCollector(
            config=config,
            gacha_url=url,
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
        ).collect()


def test_s4_s6_streaming_cache_parse_and_dos_limits(tmp_path: Path) -> None:
    """S4 + S6: 校验流式解析缓存、缓存体积上限、SSGF/CSV 文件体积与条数上限。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    cfg = config.api_profile.url_extraction

    # S4: 流式解析正常缓存文件
    cache_file = tmp_path / "data_2"
    url = "https://api.yostar.cn/gacha/record?authkey=STREAM_OK_8888"
    cache_file.write_bytes(b"\x00" * 512 + b"1/0/" + url.encode() + b"\x00")
    found = stream_extract_urls_from_file(cache_file, cfg, max_bytes=4096)
    assert found == [url]

    # S6: 缓存文件超过 max_bytes 上限被拦截
    with pytest.raises(CollectorError, match="上限"):
        stream_extract_urls_from_file(cache_file, cfg, max_bytes=128)

    # S6: SSGF 超大体积 / 超多条数拦截
    ssgf_file = tmp_path / "too_many.json"
    ssgf_file.write_text(
        json.dumps(
            {
                "info": {
                    "uid": "1001",
                    "exported_at": "2025-10-20 12:00:00",
                },
                "list": [
                    {
                        "pool_type": "limited_trekker",
                        "item_name": "星尘碎片",
                        "rarity": 3,
                        "pulled_at": "2025-10-20 12:00:00",
                        "seq_in_batch": i,
                    }
                    for i in range(5)
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CollectorError, match="超过安全上限"):
        import_ssgf_json(ssgf_file, max_records=3)
    with pytest.raises(CollectorError, match="体积过大"):
        import_ssgf_json(ssgf_file, max_file_bytes=32)

    # S6: CSV 超多行数 / 超大体积拦截
    csv_file = tmp_path / "too_many.csv"
    csv_file.write_text(
        "pulled_at,pool_type,item_name,rarity\n"
        + "2025-10-20 12:00:00,limited_trekker,星尘碎片,3\n" * 6,
        encoding="utf-8",
    )
    with pytest.raises(CollectorError, match="超过安全上限"):
        import_csv(csv_file, config, max_records=4)
    with pytest.raises(CollectorError, match="体积过大"):
        import_csv(csv_file, config, max_file_bytes=32)


def test_s5_config_override_blocks_redos_and_path_traversal(tmp_path: Path) -> None:
    """S5: 拦截嵌套量词 ReDoS、超长正则、越权路径 glob 与泛通配符白名单。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)

    # ReDoS 嵌套量词拦截
    with pytest.raises(ValidationError, match="ReDoS"):
        loader.save_override("api_profile", {"url_extraction": {"url_pattern": "(a+)+$"}})

    # 超长正则拦截
    with pytest.raises(ValidationError, match="长度超过"):
        loader.save_override("api_profile", {"url_extraction": {"url_pattern": "a" * 300}})

    # cache_relative_globs 禁止 .. 与绝对路径
    for bad_glob in ("../../etc/passwd", "C:/Windows/*", "**/*"):
        with pytest.raises(ValidationError):
            loader.save_override(
                "api_profile", {"cache_discovery": {"cache_relative_globs": [bad_glob]}}
            )

    # log_files 禁止指向系统敏感目录或浏览器目录
    with pytest.raises(ValidationError, match="敏感目录"):
        loader.save_override(
            "api_profile",
            {"cache_discovery": {"log_files": ["C:/Users/me/AppData/Local/Google/Chrome/data"]}},
        )

    # allowed_hosts 禁止泛通配符 * 或裸 IP
    for bad_host in ("*", "*.com", "127.0.0.1"):
        with pytest.raises(ValidationError):
            loader.save_override(
                "api_profile", {"url_extraction": {"allowed_hosts": [bad_host]}}
            )


def test_s8_s9_s11_s12_uid_sanitization_privacy_lock_and_path_masking(tmp_path: Path) -> None:
    """S8 + S9 + S11 + S12: 文件名清洗、UID 隐藏战报、SQLite 多线程锁与 URL 全段脱敏。"""
    # S8: UID 路径穿越字符拦截 & 文件名清洗
    assert sanitize_filename_token("../../evil\\uid:01") == "evil_uid_01"
    assert sanitize_filename_token("...") == "account"
    with pytest.raises(ValidationError, match="非法路径字符"):
        AccountCreate(uid="../../pwn")
    with pytest.raises(ValidationError, match="非法路径字符"):
        SsgfInfo(uid="..\\pwn", exported_at="2025-10-20 12:00:00")

    # S12: Path 段 + Query + Fragment 全段凭据脱敏
    jwt_seg = (
        "eyJhbGciOiJIUzI1NiJ9.eyJ1aWQiOiIxMDAwMSJ9."
        "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    )
    raw_url = (
        f"https://api.yostar.cn/token/PATH_SECRET_1234/jwt/{jwt_seg}/log"
        "?authkey=QUERY_SECRET_5678&page=1#/gacha?ticket=FRAG_SECRET_9012"
    )
    masked = mask_sensitive_url(raw_url, ["authkey", "token", "ticket"])
    assert "PATH_SECRET" not in masked
    assert "QUERY_SECRET" not in masked
    assert "FRAG_SECRET" not in masked
    assert "eyJhbGci" not in masked
    assert "****1234" in masked
    assert "****5678" in masked
    assert "****9012" in masked
    assert "page=1" in masked

    # S9: 战报长图 hide_uid 模式正常渲染且不崩溃
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    report = LuckEngine(config, simulations=2_000).evaluate([])
    acct = Account(
        id=1,
        uid="100086001",
        nickname="隐私测试",
        region=Region.CN,
        created_at="2025-10-20 12:00:00",
    )
    out = tmp_path / "hidden_uid.png"
    ShareCardRenderer().render_to_file(report, out, account=acct, hide_uid=True)
    assert out.exists()

    # S11: SQLite RLock 多线程并发读写安全无竞态报错
    with Database(tmp_path / "threaded.db") as db:
        acc = db.create_account(AccountCreate(uid="thread_1", nickname="并发测试"))
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                db.insert_records(
                    [
                        GachaRecordCreate(
                            account_id=acc.id,
                            remote_id=f"thr_{idx}",
                            pool_type=PoolType.LIMITED_TREKKER,
                            item_name="星尘碎片",
                            rarity=3,
                            pulled_at="2025-10-20 12:00:00",
                            seq_in_batch=idx,
                        )
                    ]
                )
                db.set_setting(f"k_{idx}", idx)
                _ = db.count_records(acc.id)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert db.count_records(acc.id) == 10
