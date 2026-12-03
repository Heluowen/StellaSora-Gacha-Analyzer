"""代码审计回归测试套件（A1–A13）：覆盖增量十连去重、保底防溢出、安全防线与 UI 并发分页。"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from stella_gacha.analytics.luck_engine import LuckEngine
from stella_gacha.analytics.share_card import ShareCardRenderer
from stella_gacha.analytics.stats import StatsEngine
from stella_gacha.app import prepare_stdio
from stella_gacha.collectors.base import ApiResponseError, CollectorError
from stella_gacha.collectors.cache_extractor import (
    CacheUrlExtractor,
    _secure_wipe_and_unlink,
    safe_read_locked_file,
)
from stella_gacha.collectors.dedup import prepare_and_dedup_records
from stella_gacha.collectors.file_io import export_csv, import_ssgf_json
from stella_gacha.collectors.http_collector import HttpGachaCollector
from stella_gacha.config_loader import ConfigBundle, ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    Account,
    AccountCreate,
    CacheDiscoveryConfig,
    GachaRecord,
    GachaRecordCreate,
    ItemType,
    PoolType,
    RecordFilter,
    RecordSource,
    Region,
    validate_safe_regex,
)
from stella_gacha.paths import get_app_paths
from stella_gacha.ui.main_window import MainWindow
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.starlight_art import ShareCardPreviewDialog
from stella_gacha.ui.workers import FileImportWorker


def test_a1_incremental_hash_fallback_ten_pull_same_and_cross_page(tmp_path: Path) -> None:
    """A1: 无 remote_id 场景下，同页与跨页拆分十连增量重同步绝不产生重复记录。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    ten_pull_api = [
        {
            "id": "",
            "uid": "10001",
            "name": f"物品{i}",
            "item_id": "",
            "item_type": "旅人",
            "rank_type": "3",
            "time": "2025-11-01 12:00:00",
            "gacha_type": "11",
        }
        for i in range(9, -1, -1)
    ]

    def same_page_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"retcode": 0, "data": {"list": ten_pull_api}})

    with httpx.Client(transport=httpx.MockTransport(same_page_handler)) as client:
        first = HttpGachaCollector(
            config=config,
            gacha_url="https://api.yostar.cn/gacha?authkey=SECRET_A1",
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    recs1, _ = prepare_and_dedup_records(
        items=first.items,
        account_id=1,
        config=config,
        source=RecordSource.HTTP_CACHE,
    )
    assert len(recs1) == 10
    existing_hashes = {PoolType.LIMITED_TREKKER: {r.record_hash for r in recs1 if r.record_hash}}

    # 同页重同步：全部 10 条命中早停，0 新增
    with httpx.Client(transport=httpx.MockTransport(same_page_handler)) as client:
        second = HttpGachaCollector(
            config=config,
            gacha_url="https://api.yostar.cn/gacha?authkey=SECRET_A1",
            pools=[PoolType.LIMITED_TREKKER],
            incremental=True,
            existing_hashes=existing_hashes,
            account_id_for_hash=1,
            expected_uid="10001",
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    assert second.items == []
    assert PoolType.LIMITED_TREKKER in second.early_stopped_pools

    # 跨页拆分：新十连前 6 条 + 旧十连前 4 条落在第 1 页（page_size=10），旧十连后 6 条在第 2 页
    page_cfg = config.api_profile.model_copy(deep=True)
    page_cfg.pagination.page_size = 10
    page_cfg.pagination.mode = page_cfg.pagination.mode.PAGE
    split_bundle = ConfigBundle(
        rules=config.rules,
        banners=config.banners,
        items=config.items,
        api_profile=page_cfg,
    )
    new_six = [
        {
            "id": "",
            "uid": "10001",
            "name": f"新物品{i}",
            "item_id": "",
            "item_type": "旅人",
            "rank_type": "3",
            "time": "2025-11-01 12:05:00",
            "gacha_type": "11",
        }
        for i in range(5, -1, -1)
    ]
    pages = {
        "1": new_six + ten_pull_api[:4],
        "2": ten_pull_api[4:],
    }

    def split_handler(req: httpx.Request) -> httpx.Response:
        page_num = req.url.params.get("page", "1")
        return httpx.Response(200, json={"retcode": 0, "data": {"list": pages.get(page_num, [])}})

    with httpx.Client(transport=httpx.MockTransport(split_handler)) as client:
        third = HttpGachaCollector(
            config=split_bundle,
            gacha_url="https://api.yostar.cn/gacha?authkey=SECRET_A1",
            pools=[PoolType.LIMITED_TREKKER],
            incremental=True,
            existing_hashes=existing_hashes,
            account_id_for_hash=1,
            expected_uid="10001",
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    recs3, skipped3 = prepare_and_dedup_records(
        items=third.items,
        account_id=1,
        config=split_bundle,
        source=RecordSource.HTTP_CACHE,
        existing_hashes=existing_hashes[PoolType.LIMITED_TREKKER],
    )
    assert len(recs3) == 6
    assert skipped3 == 0
    assert PoolType.LIMITED_TREKKER in third.early_stopped_pools


def test_a2_unmapped_future_banner_hard_pity_and_spark_safety(tmp_path: Path) -> None:
    """A2: 未收录新期限定卡池绝不导致 160 硬保底溢出，也不误合并不同期数进同一 120 井。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    records: list[GachaRecord] = []
    for i in range(1, 201):
        if i == 60:
            name, rarity = "赤霞", 5  # 词典已知常驻 5★ -> 应自动推断为歪池，不重置 160
        elif i == 140:
            name, rarity = "未知新限定角色", 5  # 未收录新 5★ -> 保守重置防溢出
        else:
            name, rarity = "星尘碎片", 3
        records.append(
            GachaRecord(
                id=i,
                account_id=1,
                pool_type=PoolType.LIMITED_TREKKER,
                item_name=name,
                item_type=ItemType.TREKKER,
                rarity=rarity,
                is_rate_up=None,
                pulled_at=f"2026-08-01 12:{i // 60:02d}:{i % 60:02d}",
                seq_in_batch=0,
                record_hash=f"future_{i}",
                source=RecordSource.HTTP_CACHE,
                created_at="2026-08-01 12:00:00",
            )
        )

    ps = StatsEngine(config).analyze_pool(PoolType.LIMITED_TREKKER, records)
    assert ps.off_banner_5star_count == 1
    assert ps.current_hard_pity == 60  # 第 140 抽重置后仅剩 60 抽，绝不溢出至 200/160
    assert ps.current_hard_pity <= ps.hard_pity_limit
    assert ps.unmapped_banner_pulls == 200
    assert ps.active_spark is None
    assert ps.banner_sparks == []


def test_a4_a6_unc_paths_redos_nested_and_transport_secret_scrub(tmp_path: Path) -> None:
    """A4 + A6: 拦截 UNC 路径、嵌套/分支 ReDoS、脱敏传输异常链并验证安全读/覆写删除。"""
    # A4: UNC 与设备路径拦截
    for bad_unc in (
        r"\\attacker.invalid\share\Player.log",
        "//attacker.invalid/share/data_2",
        "file://attacker.invalid/share/x",
    ):
        with pytest.raises(ValidationError, match="UNC"):
            CacheDiscoveryConfig(
                log_files=[bad_unc],
                game_path_regex=r"([A-Za-z]:\\.+)",
            )

    # A4: Win32 共享读取与覆写清零删除
    sample_cache = tmp_path / "data_2"
    sample_cache.write_bytes(b"https://api.yostar.cn/gacha?authkey=WIPE_TEST_9999")
    assert b"WIPE_TEST_9999" in safe_read_locked_file(sample_cache)
    _secure_wipe_and_unlink(sample_cache)
    assert not sample_cache.exists()

    # A4: CacheUrlExtractor 忽略自定义 UNC 路径不触发 SMB
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    extractor = CacheUrlExtractor(config.api_profile)
    assert extractor.discover_cache_files(custom_game_dir=Path(r"\\attacker.invalid\share")) == []

    # A6: 多层嵌套量词、重叠分支与反向引用 ReDoS 全部拦截
    for evil_re in ("((a+))+", "(a|aa)+$", r"([a-z]+)\1+", ".*.*.*.*.*x"):
        with pytest.raises(ValueError, match="ReDoS"):
            validate_safe_regex(evil_re, "url_pattern")

    # A6: httpx.TransportError 携带原始 URL 时脱敏且断开 __cause__ 异常链
    def fail_transport(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout hitting {req.url}", request=req)

    cfg = config.api_profile.model_copy(deep=True)
    cfg.pagination.max_retries = 0
    bundle = ConfigBundle(
        rules=config.rules, banners=config.banners, items=config.items, api_profile=cfg
    )
    with (
        httpx.Client(transport=httpx.MockTransport(fail_transport)) as client,
        pytest.raises(ApiResponseError) as exc_info,
    ):
        HttpGachaCollector(
            config=bundle,
            gacha_url="https://api.yostar.cn/gacha?authkey=SUPER_SECRET_7777",
            pools=[PoolType.LIMITED_TREKKER],
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    assert "SUPER_SECRET" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_a7_a8_csv_formula_injection_ssgf_error_and_luck_edge_cases(tmp_path: Path) -> None:
    """A7 + A8: CSV 公式中和、SSGF 非法名称转为 CollectorError、零概率/软保底欧非不崩溃。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    recs = [
        GachaRecord(
            id=1,
            account_id=1,
            remote_id="=cmd|'/C calc'!A0",
            pool_type=PoolType.LIMITED_TREKKER,
            banner_id="+HYPERLINK(\"http://evil\")",
            item_name="=1+1",
            item_type=ItemType.TREKKER,
            rarity=5,
            is_rate_up=True,
            pulled_at="2025-11-01 12:00:00",
            seq_in_batch=0,
            record_hash="csv_inj_1",
            source=RecordSource.IMPORT,
            created_at="2025-11-01 12:00:00",
        ),
        GachaRecord(
            id=2,
            account_id=1,
            remote_id="-cmd|x",
            pool_type=PoolType.LIMITED_TREKKER,
            item_name="@SUM(A1:A2)",
            item_type=ItemType.TREKKER,
            rarity=3,
            pulled_at="2025-11-01 12:00:01",
            seq_in_batch=0,
            record_hash="csv_inj_2",
            source=RecordSource.IMPORT,
            created_at="2025-11-01 12:00:01",
        ),
    ]
    out_csv = tmp_path / "safe.csv"
    export_csv(records=recs, config=config, output_path=out_csv)
    with out_csv.open("r", encoding="utf-8-sig", newline="") as fp:
        rows = list(csv.DictReader(fp))
    assert rows[0]["item_name"] == "'=1+1"
    assert rows[0]["remote_id"] == "'=cmd|'/C calc'!A0"
    assert rows[0]["banner_id"].startswith("'+HYPERLINK")
    assert rows[1]["item_name"] == "'@SUM(A1:A2)"
    assert rows[1]["remote_id"] == "'-cmd|x"

    # A8: SSGF 空白 item_name 必须抛出 CollectorError 而非裸 ValidationError
    bad_ssgf = tmp_path / "blank_name.json"
    bad_ssgf.write_text(
        json.dumps(
            {
                "info": {
                    "ssgf_version": "1.0",
                    "uid": "10001",
                    "exported_at": "2026-01-01 00:00:00",
                },
                "list": [
                    {
                        "pool_type": "limited_trekker",
                        "item_name": "   ",
                        "rarity": 3,
                        "pulled_at": "2026-01-01 00:00:00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CollectorError):
        import_ssgf_json(bad_ssgf)

    # A8: LuckEngine 在 rates[5]=0 / rate_up_share_5star=0 / 自定义软保底下稳定输出
    custom_rules = config.rules.model_copy(deep=True)
    custom_rules.pools[PoolType.STANDARD_TREKKER].rates = {5: 0.0, 4: 0.1, 3: 0.9}
    custom_rules.pools[PoolType.LIMITED_TREKKER].soft_pity_start = 100
    custom_rules.pools[PoolType.LIMITED_DISC].rate_up_share_5star = 0.0
    custom_bundle = ConfigBundle(
        rules=custom_rules,
        banners=config.banners,
        items=config.items,
        api_profile=config.api_profile,
    )
    mixed = [
        recs[0],
        recs[1].model_copy(
            update={"id": 3, "pool_type": PoolType.STANDARD_TREKKER, "record_hash": "std_3"}
        ),
        recs[1].model_copy(
            update={"id": 4, "pool_type": PoolType.LIMITED_DISC, "record_hash": "disc_4"}
        ),
    ]
    report = LuckEngine(custom_bundle, simulations=1_000).evaluate(mixed)
    assert 0.0 <= report.composite_score <= 100.0


def test_a9_a11_a12_multi_account_guard_db_edges_and_long_share_card(tmp_path: Path) -> None:
    """A9 + A11 + A12: 多账号早停保护、LIKE 转义/自覆盖备份拦截与超长账号战报渲染。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()

    # A9: expected_uid 与接口返回 uid 不一致时自动关闭增量早停，不误拦截
    def acct_b_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {
                    "list": [
                        {
                            "id": "1",
                            "uid": "20002",
                            "name": "希娅",
                            "item_type": "旅人",
                            "rank_type": "5",
                            "time": "2025-11-01 12:00:00",
                            "gacha_type": "11",
                        }
                    ]
                },
            },
        )

    with httpx.Client(transport=httpx.MockTransport(acct_b_handler)) as client:
        payload = HttpGachaCollector(
            config=config,
            gacha_url="https://api.yostar.cn/gacha?authkey=ACCT_B",
            pools=[PoolType.LIMITED_TREKKER],
            incremental=True,
            existing_remote_ids={PoolType.LIMITED_TREKKER: {"1"}},
            expected_uid="10001",
            client=client,
            sleep_fn=lambda _: None,
        ).collect()
    assert len(payload.items) == 1
    assert payload.early_stopped_pools == []

    # A12: DB LIKE 转义、自覆盖备份拦截、修改冲突转为 ValueError
    db_file = tmp_path / "edge.db"
    with Database(db_file) as db:
        acc = db.create_account(AccountCreate(uid="10001", nickname="测试"))
        db.insert_records(
            [
                GachaRecordCreate(
                    account_id=acc.id,
                    pool_type=PoolType.LIMITED_TREKKER,
                    item_name="100%_星辉",
                    rarity=5,
                    pulled_at="2025-11-01 12:00:00",
                    seq_in_batch=0,
                ),
                GachaRecordCreate(
                    account_id=acc.id,
                    pool_type=PoolType.LIMITED_TREKKER,
                    item_name="1000X星辉",
                    rarity=5,
                    pulled_at="2025-11-01 12:00:00",
                    seq_in_batch=1,
                ),
            ]
        )
        matched = db.list_records(RecordFilter(account_id=acc.id, keyword="100%_"))
        assert len(matched) == 1
        assert matched[0].item_name == "100%_星辉"
        assert db.count_records_filtered(RecordFilter(account_id=acc.id, keyword="100%_")) == 1

        with pytest.raises(ValueError, match="相同"):
            db.backup_to(db_file)

    # A11: 64 字符超长昵称与 UID 渲染战报长图不越界不报错
    long_acct = Account(
        id=1,
        uid="U" * 64,
        nickname="星" * 64,
        region=Region.CN,
        created_at="2025-11-01 12:00:00",
    )
    rep = LuckEngine(config, simulations=500).evaluate([])
    img = ShareCardRenderer().render(rep, account=long_acct, hide_uid=False)
    assert img.width == 1080


def test_a3_a5_a9_a11_a13_ui_pagination_privacy_theme_workers_and_paint(
    qtbot: Any,
    tmp_path: Path,
) -> None:
    """A3 + A5 + A9 + A11 + A13: UI 隐私同步、主题同步、历史分页、Worker 导入与自定义绘制覆盖。"""
    prepare_stdio()
    paths = get_app_paths(data_dir=tmp_path / "data")
    state = AppState(paths=paths, simulations=2_000)
    window = MainWindow(state)
    qtbot.addWidget(window)

    # A5: 隐藏 UID 全局持久化并同步至报告页与预览弹窗
    window.luck_report_page.hide_uid_switch.setChecked(True)
    assert state.get_hide_uid() is True
    preview = ShareCardPreviewDialog(
        state.current_report,
        state.current_account,
        window,
        hide_uid=state.get_hide_uid(),
    )
    assert preview.rendered_image.width == 1080
    saved_png = ShareCardRenderer.save_image(preview.rendered_image, tmp_path / "reused.png")
    assert saved_png.exists()

    # A11: 侧边栏快捷切换主题同步更新设置页下拉框
    window._on_quick_toggle_theme()
    expected_idx = {"dark": 0, "light": 1, "auto": 2}[state.get_theme_mode()]
    assert window.settings_page.theme_combo.currentIndex() == expected_idx

    # A12: 设置页保存规则覆盖时保留既有高级覆盖字段（如 soft_pity_start）
    state.config_loader.save_override(
        "rules", {"pools": {"limited_trekker": {"soft_pity_start": 100}}}
    )
    state.reload_config()
    window.settings_page._on_save_rules()
    assert state.config.rules.pools[PoolType.LIMITED_TREKKER].soft_pity_start == 100

    # A9: 写入 230 条记录验证历史页分页（200 + 30）及禁止对 3★ 切换 UP
    acc = state.create_account("acct_2", "多账号测试", Region.JP)
    state.rename_current_account("多账号改名")
    assert state.current_account.nickname == "多账号改名"
    bulk = [
        GachaRecordCreate(
            account_id=acc.id,
            pool_type=PoolType.LIMITED_TREKKER,
            item_name="星尘碎片",
            rarity=3,
            pulled_at=f"2025-11-01 12:{i // 60:02d}:{i % 60:02d}",
            seq_in_batch=0,
        )
        for i in range(230)
    ]
    state.db.insert_records(bulk)
    state.refresh_data()
    assert window.history_page.table.rowCount() == 200
    assert window.history_page.next_page_btn.isEnabled() is True
    window.history_page._on_next_page()
    assert window.history_page.table.rowCount() == 30
    assert window.history_page.prev_page_btn.isEnabled() is True

    # 3★ 记录禁止切换 UP
    window.history_page.table.selectRow(0)
    rec_before = window.history_page._selected_record()
    assert rec_before is not None
    window.history_page._on_toggle_selected_rate_up()
    rec_after = state.db.get_record(rec_before.id)
    assert rec_after is not None and rec_after.is_rate_up is None

    # A3: FileImportWorker 异步执行 + CollectorInterface 清空手输 URL + 关窗安全清理
    sample_path = state.paths.assets_dir / "sample_gacha_ssgf.json"
    worker = FileImportWorker(
        file_path=sample_path,
        file_format="ssgf",
        config=state.config,
    )
    captured: list[Any] = []
    worker.finished_signal.connect(lambda p, u, lbl: captured.append((p, u, lbl)))
    worker.start()
    assert worker.wait(5000) is True
    qtbot.wait(50)
    assert len(captured) == 1
    assert len(captured[0][0].items) == 40

    # A13: 触发自定义 QPainter 控件绘制路径与安全关闭
    window.dashboard_page.hero_crest.grab()
    window.dashboard_page.hero_banner.grab()
    window.dashboard_page.pity_trekker_160.progress.grab()

    # A3: 验证 CollectorInterface 启动同步时立即启用取消按钮、清空手输 URL、并能安全关闭线程
    window.collector_page.url_input.setText("https://evil.example/gacha?authkey=CLEAR_ME")
    window.collector_page._on_start_url_sync()
    assert window.collector_page.url_input.text() == ""
    assert window.collector_page.cancel_btn.isEnabled() is True
    assert window.collector_page.import_sample_btn.isEnabled() is False
    # 立即请求取消/关闭线程，验证不会触发 QThread 销毁异常或访问已关闭数据库
    window.collector_page.shutdown_workers()
    assert window.collector_page._worker is None

    # 验证删除账号与切换回默认账号无异常
    assert state.delete_account(acc.id) is True

    # Windows 下确保目录已按用户收紧（不抛异常）
    if os.name == "nt":
        assert state.paths.data_dir.exists()

    window.close()
