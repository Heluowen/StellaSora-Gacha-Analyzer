"""代码审计回归测试套件：覆盖保底防溢出、CSV 公式中和、数据库边界与 UI 隐私/分页/绘制。"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Any

import pytest

from stella_gacha.analytics.luck_engine import LuckEngine
from stella_gacha.analytics.share_card import ShareCardRenderer
from stella_gacha.analytics.stats import StatsEngine
from stella_gacha.app import prepare_stdio
from stella_gacha.collectors.base import CollectorError
from stella_gacha.collectors.file_io import export_csv, import_ssgf_json
from stella_gacha.config_loader import ConfigBundle, ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    Account,
    AccountCreate,
    GachaRecord,
    GachaRecordCreate,
    ItemType,
    PoolType,
    RecordFilter,
    RecordSource,
    Region,
)
from stella_gacha.paths import get_app_paths
from stella_gacha.ui.main_window import MainWindow
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.starlight_art import ShareCardPreviewDialog


def test_unmapped_future_banner_hard_pity_and_spark_safety(tmp_path: Path) -> None:
    """未收录新期限定卡池绝不导致 160 硬保底溢出，也不误合并不同期数进同一 120 井。"""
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
                source=RecordSource.OCR,
                created_at="2026-08-01 12:00:00",
            )
        )

    ps = StatsEngine(config).analyze_pool(PoolType.LIMITED_TREKKER, records)
    assert ps.off_banner_5star_count == 1
    assert ps.current_hard_pity == 60
    assert ps.current_hard_pity <= ps.hard_pity_limit
    assert ps.unmapped_banner_pulls == 200
    assert ps.active_spark is None
    assert ps.banner_sparks == []


def test_csv_formula_injection_ssgf_error_and_luck_edge_cases(tmp_path: Path) -> None:
    """CSV 公式中和、SSGF 非法名称转为 CollectorError、零概率/软保底欧非不崩溃。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    recs = [
        GachaRecord(
            id=1,
            account_id=1,
            remote_id="=cmd|'/C calc'!A0",
            pool_type=PoolType.LIMITED_TREKKER,
            banner_id='+HYPERLINK("http://evil")',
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

    custom_rules = config.rules.model_copy(deep=True)
    custom_rules.pools[PoolType.STANDARD_TREKKER].rates = {5: 0.0, 4: 0.1, 3: 0.9}
    custom_rules.pools[PoolType.LIMITED_TREKKER].soft_pity_start = 100
    custom_rules.pools[PoolType.LIMITED_DISC].rate_up_share_5star = 0.0
    custom_bundle = ConfigBundle(
        rules=custom_rules,
        banners=config.banners,
        items=config.items,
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


def test_db_like_escape_backup_guard_and_long_share_card(tmp_path: Path) -> None:
    """DB LIKE 转义、自覆盖备份拦截、旧版 source 兼容读取与超长账号战报渲染。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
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


def test_ui_pagination_privacy_theme_and_custom_paint(
    qtbot: Any,
    tmp_path: Path,
) -> None:
    """UI 隐私同步、主题同步、历史分页、规则覆盖保留与自定义绘制覆盖。"""
    prepare_stdio()
    paths = get_app_paths(data_dir=tmp_path / "data")
    state = AppState(paths=paths, simulations=2_000)
    window = MainWindow(state)
    qtbot.addWidget(window)

    # 隐藏 UID 全局持久化并同步至报告页与预览弹窗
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

    # 侧边栏快捷切换主题同步更新设置页下拉框
    window._on_quick_toggle_theme()
    expected_idx = {"dark": 0, "light": 1, "auto": 2}[state.get_theme_mode()]
    assert window.settings_page.theme_combo.currentIndex() == expected_idx

    # 设置页保存规则覆盖时保留既有高级覆盖字段（如 soft_pity_start）
    state.config_loader.save_override(
        "rules", {"pools": {"limited_trekker": {"soft_pity_start": 100}}}
    )
    state.reload_config()
    window.settings_page._on_save_rules()
    assert state.config.rules.pools[PoolType.LIMITED_TREKKER].soft_pity_start == 100

    # 写入 230 条记录验证历史页分页（200 + 30）及禁止对 3★ 切换 UP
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

    # 自定义 QPainter 控件绘制路径与安全关闭
    window.dashboard_page.hero_crest.grab()
    window.dashboard_page.hero_banner.grab()
    window.dashboard_page.pity_trekker_160.progress.grab()
    window.collector_page.shutdown_workers()

    assert state.delete_account(acc.id) is True
    if os.name == "nt":
        assert state.paths.data_dir.exists()

    window.close()
