"""UI 冒烟、全局等比例缩放与发布资源验证测试。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from stella_gacha.paths import get_app_paths
from stella_gacha.ui.main_window import MainWindow
from stella_gacha.ui.scaling import (
    UI_SCALE_PRESETS,
    configure_startup_qt_scale,
    read_persisted_ui_scale,
)
from stella_gacha.ui.state import AppState


def test_main_window_startup_navigation_and_sample_import(
    qtbot: Any,
    tmp_path: Path,
) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    state = AppState(paths=paths, simulations=5_000)
    window = MainWindow(state)
    qtbot.addWidget(window)

    # 1. 初始空态校验 & 左上角返回键已隐藏
    assert state.current_stats.total_pulls == 0
    assert window.dashboard_page.kpi_total.value_label.text() == "0 抽"
    assert window.navigationInterface.panel.returnButton.isVisible() is False

    # 2. 快速连续切换全部 6 大导航页无异常，且动画参数已优化为 14px 轻快微动效
    for ani_info in window.stackedWidget.view.aniInfos:
        assert ani_info.deltaY == 14
    for route in ("analytics", "collector", "luck_report", "history", "settings", "dashboard"):
        window.navigate_to(route)
    qtbot.waitUntil(lambda: window.dashboard_page.pos().y() == 0, timeout=1000)

    # 支持在设置页关闭/开启页面切换动画并持久化
    window.settings_page.page_ani_switch.setChecked(False)
    assert state.get_page_animation_enabled() is False
    assert window.stackedWidget.isAnimationEnabled() is False
    window.navigate_to("analytics")
    assert window.stackedWidget.currentWidget() is window.analytics_page
    window.settings_page.page_ani_switch.setChecked(True)
    assert state.get_page_animation_enabled() is True
    assert window.stackedWidget.isAnimationEnabled() is True
    window.navigate_to("dashboard")

    # 3. 导入内置示例档案 -> 全页面联动刷新（含角色/秘纹圆形头像）
    res = state.import_sample_data()
    assert res.inserted == 40
    assert window.dashboard_page.kpi_total.value_label.text() == "40 抽"
    assert window.history_page.table.rowCount() == 40
    first_name_item = window.history_page.table.item(0, 3)
    assert first_name_item is not None
    assert not first_name_item.icon().isNull()
    assert len(state.list_snapshots()) == 1
    assert window.luck_report_page.title_lbl.text() != "尚未启程"

    # 4. 筛选历史记录（仅 5★）
    window.history_page.rarity_filter.setCurrentIndex(1)
    assert window.history_page.table.rowCount() == 4

    # 5. 深浅色主题切换流畅无报错
    state.set_theme_mode("light")
    assert state.get_theme_mode() == "light"
    state.set_theme_mode("dark")
    assert state.get_theme_mode() == "dark"

    window.close()


def test_app_wide_ui_scaling_fonts_icons_persistence_and_startup_env(
    qtbot: Any,
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """验证全局等比例缩放：字体、按钮图标、KPI 图标、星辉徽章、设置微调与启动环境变量。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    state = AppState(paths=paths, simulations=2_000)
    window = MainWindow(state)
    qtbot.addWidget(window)

    base_title_px = window.dashboard_page.hero_title.font().pixelSize()
    base_btn_icon_w = window.dashboard_page.sync_btn.iconSize().width()
    base_kpi_icon_w = window.dashboard_page.kpi_total.icon_widget.width()
    base_crest_w = window.dashboard_page.hero_crest.width()
    base_table_icon_w = window.history_page.table.iconSize().width()

    # 1. 通过设置页下拉框放大至 150% -> 字体、按钮图标、KPI 图标、星辉徽章与表格头像等比例放大
    idx_150 = UI_SCALE_PRESETS.index(1.5)
    window.settings_page.scale_combo.setCurrentIndex(idx_150)
    assert state.get_ui_scale() == 1.5
    assert read_persisted_ui_scale(paths.db_path) == 1.5
    assert window.dashboard_page.hero_title.font().pixelSize() == round(base_title_px * 1.5)
    assert window.dashboard_page.sync_btn.iconSize().width() == round(base_btn_icon_w * 1.5)
    assert window.dashboard_page.kpi_total.icon_widget.width() == round(base_kpi_icon_w * 1.5)
    assert window.dashboard_page.hero_crest.width() == round(base_crest_w * 1.5)
    assert window.history_page.table.iconSize().width() == round(base_table_icon_w * 1.5)

    # 2. 切换主题后缩放倍率不丢失、不漂移
    state.set_theme_mode("light")
    assert window.dashboard_page.hero_title.font().pixelSize() == round(base_title_px * 1.5)
    assert window.dashboard_page.sync_btn.iconSize().width() == round(base_btn_icon_w * 1.5)

    # 3. 通过缩小按钮步进至 125%，再缩回 75% 与恢复 100% 均精准还原无漂移
    window.settings_page.scale_down_btn.click()
    assert state.get_ui_scale() == 1.25
    window.settings_page.scale_combo.setCurrentIndex(UI_SCALE_PRESETS.index(0.75))
    assert state.get_ui_scale() == 0.75
    assert window.dashboard_page.hero_crest.width() == round(base_crest_w * 0.75)

    window.settings_page.scale_combo.setCurrentIndex(UI_SCALE_PRESETS.index(1.0))
    assert state.get_ui_scale() == 1.0
    assert window.dashboard_page.hero_title.font().pixelSize() == base_title_px
    assert window.dashboard_page.sync_btn.iconSize().width() == base_btn_icon_w
    assert window.dashboard_page.kpi_total.icon_widget.width() == base_kpi_icon_w
    assert window.dashboard_page.hero_crest.width() == base_crest_w

    # 4. 验证启动前 configure_startup_qt_scale 正确写入与清除 QT_SCALE_FACTOR
    monkeypatch.delenv("QT_SCALE_FACTOR", raising=False)
    state.set_ui_scale(1.25)
    assert configure_startup_qt_scale(paths.db_path) == 1.25
    assert os.environ.get("QT_SCALE_FACTOR") == "1.25"

    state.set_ui_scale(1.0)
    assert configure_startup_qt_scale(paths.db_path) == 1.0
    assert "QT_SCALE_FACTOR" not in os.environ

    window.close()


def test_native_exe_launcher_and_installer_scripts() -> None:
    """校验原生 Windows 启动器 launch.exe、开源启动器源码与 Inno Setup 安装脚本完备安全。"""
    root = Path(__file__).resolve().parents[1]
    assert not (root / "launch.vbs").exists()

    launcher_cs = root / "scripts" / "launcher" / "Launcher.cs"
    assert launcher_cs.is_file()
    cs_text = launcher_cs.read_text(encoding="utf-8")
    assert "pythonw.exe" in cs_text
    assert "-P -s -m stella_gacha" in cs_text
    assert "cmd.exe" not in cs_text.lower()
    assert "powershell.exe" not in cs_text.lower()

    launcher_exe = root / "launch.exe"
    assert launcher_exe.is_file()
    assert launcher_exe.read_bytes()[:2] == b"MZ"

    iss_path = root / "scripts" / "installer.iss"
    assert iss_path.is_file()
    iss_raw = iss_path.read_bytes()
    assert iss_raw.startswith(b"\xef\xbb\xbf")
    iss_text = iss_raw.decode("utf-8-sig")
    assert "StellaSora-Gacha-Analyzer.exe" in iss_text
    assert "PrivilegesRequired=lowest" in iss_text


def test_app_ico_contains_standard_windows_resolutions() -> None:
    """校验内置星辉图标 assets/stella_gacha.ico 包含完整多分辨率图层。"""
    from PIL import Image

    ico_path = Path(__file__).resolve().parents[1] / "assets" / "stella_gacha.ico"
    assert ico_path.exists()
    with Image.open(ico_path) as img:
        sizes = img.info.get("sizes")
        assert sizes is not None
        for expected in ((256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)):
            assert expected in sizes


def test_collector_guide_and_history_multi_select_batch_ops(
    qtbot: Any,
    tmp_path: Path,
) -> None:
    """校验视觉采集页分步使用指导折叠，以及历史记录页多选勾选与批量修改/UP切换/删除。"""
    from stella_gacha.models.schema import PoolType

    paths = get_app_paths(data_dir=tmp_path / "data")
    state = AppState(paths=paths, simulations=2_000)
    window = MainWindow(state)
    qtbot.addWidget(window)

    # 1. 视觉采集页使用指导默认展开且可收起/重新展开
    collector = window.collector_page
    assert not collector.guide_body.isHidden()
    assert collector.guide_toggle_btn.text() == "收起指导"
    collector.guide_toggle_btn.click()
    assert collector.guide_body.isHidden()
    assert collector.guide_toggle_btn.text() == "展开指导"
    collector.guide_toggle_btn.click()
    assert not collector.guide_body.isHidden()
    assert collector.guide_toggle_btn.text() == "收起指导"

    # 2. 导入示例数据后测试历史页多选（全选、反选、取消勾选、单行勾选）
    res = state.import_sample_data()
    assert res.inserted == 40
    hist = window.history_page
    assert hist.table.columnCount() == 8
    assert hist.table.rowCount() == 40

    hist.select_all_btn.click()
    assert len(hist._checked_records()) == 40
    assert hist.selected_lbl.text() == "已勾选 40 条"
    assert hist.delete_btn.text() == "删除 (40)"
    assert hist.batch_edit_btn.text() == "批量修改 (40)"

    hist.clear_select_btn.click()
    assert len(hist._checked_records()) == 0
    assert hist.clear_select_btn.isEnabled() is False

    # 勾选前 3 行再反选 -> 应命中其余 37 行
    for r in range(3):
        hist.set_row_checked(r, True)
    assert len(hist._checked_records()) == 3
    hist.invert_select_btn.click()
    assert len(hist._checked_records()) == 37
    hist.clear_select_btn.click()

    # 3. 批量切换 UP：筛选 5★ 后全选切换，仅限定池 5★ 反转、常驻/新手池自动跳过
    hist.rarity_filter.setCurrentIndex(1)  # 仅 5★（4 条）
    assert hist.table.rowCount() == 4
    before_up = {rec.id: (rec.pool_type, rec.is_rate_up) for rec in hist._displayed}
    hist.select_all_btn.click()
    hist._on_toggle_selected_rate_up()
    for rid, (pt, old_up) in before_up.items():
        rec_now = state.db.get_record(rid)
        assert rec_now is not None
        if state.config.rules.pools[pt].rate_up_share_5star is not None:
            assert rec_now.is_rate_up is (old_up is not True)
        else:
            assert rec_now.is_rate_up == old_up

    # 4. 批量修改卡池 + 自动清空非限定池 UP 状态，以及批量原子删除
    hist.rarity_filter.setCurrentIndex(0)  # 全部 40 条
    target_ids = [rec.id for rec in hist._displayed[:5]]
    updated, skipped = state.db.batch_update_records(
        target_ids,
        pool_type=PoolType.STANDARD_TREKKER,
        rate_up_guard=hist._rate_up_allowed,
    )
    assert updated == 5 and skipped == 0
    for rid in target_ids:
        rec_now = state.db.get_record(rid)
        assert rec_now is not None
        assert rec_now.pool_type == PoolType.STANDARD_TREKKER
        assert rec_now.is_rate_up is None

    deleted = state.db.delete_records(target_ids)
    assert deleted == 5
    state.refresh_data()
    assert hist.table.rowCount() == 35

    window.close()


def test_six_practical_enhancements_end_to_end(
    qtbot: Any,
    tmp_path: Path,
) -> None:
    """端到端验收 6 项实用增强：复制战报、JSON 导入/DB 恢复、双击编辑/筛选/撤销、持有墙与规划器。"""
    import pytest
    from PySide6.QtWidgets import QApplication

    from stella_gacha.collectors.file_io import export_ssgf_json, import_ssgf_json
    from stella_gacha.models.schema import (
        GachaRecordCreate,
        ItemType,
        PoolType,
        RecordSource,
    )
    from stella_gacha.ui.pages.history import EditRecordDialog
    from stella_gacha.ui.widgets.roster_planner import (
        aggregate_five_star_roster,
        compute_pull_plan,
    )
    from stella_gacha.ui.widgets.starlight_art import copy_pil_image_to_clipboard

    paths = get_app_paths(data_dir=tmp_path / "data")
    state = AppState(paths=paths, simulations=2_000)
    window = MainWindow(state)
    qtbot.addWidget(window)
    state.import_sample_data()

    # 1. 战报一键复制到剪贴板
    window.luck_report_page._on_copy_png()
    cb = QApplication.clipboard()
    assert cb is not None
    clip_img = cb.image()
    assert not clip_img.isNull() and clip_img.width() == 1080
    assert copy_pil_image_to_clipboard(
        window.luck_report_page.state.paths.assets_dir.exists()
        and __import__("PIL.Image", fromlist=["Image"]).new("RGBA", (32, 32), (10, 20, 30, 255))
    )

    # 2. JSON 导出 -> 清空 -> 导入 JSON + 数据库热备份与安全恢复
    exported_json = export_ssgf_json(
        account=state.current_account,
        records=state.current_records,
        output_path=tmp_path / "roundtrip.json",
    )
    backup_db = state.db.backup_to(tmp_path / "backup.db")

    # 删除全部记录后用 JSON 导入还原
    all_ids = [r.id for r in state.current_records]
    state.db.delete_records(all_ids)
    state.refresh_data()
    assert state.current_stats.total_pulls == 0
    reimported = state.persist_payload(import_ssgf_json(exported_json), use_current_account=False)
    assert reimported.inserted == 40

    # 插入一条未收录错字 OCR 记录测试「来源筛选」「仅未收录」「双击编辑」「一步撤销」
    bad_rec = GachaRecordCreate(
        account_id=state.current_account.id,
        pool_type=PoolType.LIMITED_TREKKER,
        item_name="尘沙错字测试",
        item_type=ItemType.TREKKER,
        rarity=5,
        is_rate_up=True,
        pulled_at="2026-12-04 18:00:00",
        seq_in_batch=0,
        source=RecordSource.OCR,
    )
    state.db.insert_records([bad_rec])
    state.refresh_data()

    hist = window.history_page
    hist.source_filter.setCurrentIndex(1)  # 画面识别
    assert hist.table.rowCount() == 1
    hist.source_filter.setCurrentIndex(0)
    hist.unknown_only_chk.setChecked(True)
    assert any(r.item_name == "尘沙错字测试" for r in hist._displayed)

    typo_rec = next(r for r in hist._displayed if r.item_name == "尘沙错字测试")
    edit_dlg = EditRecordDialog(state, typo_rec, window)
    assert edit_dlg.name_edit.completer() is not None
    edit_dlg.close()

    # 修正名称与时间，并推入撤销栈 -> 点击撤销还原
    state.db.update_record(
        typo_rec.id,
        item_name="尘沙（源初）",
        pulled_at="2026-12-04 18:05:00",
    )
    hist._push_undo("update", "编辑测试", [typo_rec])
    assert hist.undo_btn.isEnabled() is True
    hist._on_undo_last_action()
    restored_typo = state.db.get_record(typo_rec.id)
    assert restored_typo is not None
    assert restored_typo.item_name == "尘沙错字测试"
    assert restored_typo.pulled_at == "2026-12-04 18:00:00"

    # 测试删除撤销
    state.db.delete_records([typo_rec.id])
    hist._push_undo("delete", "删除测试", [typo_rec])
    state.refresh_data()
    assert state.db.get_record(typo_rec.id) is None
    hist._on_undo_last_action()
    assert state.db.get_record(typo_rec.id) is not None

    # 恢复到早先 40 条的数据库备份（应自动留存安全副本并拦截非法文件）
    safety = state.restore_database(str(backup_db))
    assert safety is not None and (paths.exports_dir / safety).is_file()
    assert state.current_stats.total_pulls == 40

    bad_file = tmp_path / "not_a_db.db"
    bad_file.write_text("corrupt data", encoding="utf-8")
    with pytest.raises(ValueError):
        state.db.restore_from(bad_file)
    with pytest.raises(ValueError):
        state.db.restore_from(r"\\attacker.invalid\share\evil.db")

    # 3. 卡池分析五星持有汇总墙 & 离线抽数/保底规划器
    analytics = window.analytics_page
    window.navigate_to("analytics")
    lt_stats = state.current_stats.pools[PoolType.LIMITED_TREKKER]
    lt_rule = state.config.rules.pools[PoolType.LIMITED_TREKKER]
    roster = aggregate_five_star_roster(lt_stats.five_star_history)
    assert sum(e.count for e in roster) == lt_stats.five_star_count

    plan_zero = compute_pull_plan(
        stones=0, tickets=0, per_pull=150, pool_stats=lt_stats, rule=lt_rule
    )
    assert plan_zero.available_pulls == 0
    assert plan_zero.target_hit_probability == 0.0

    plan_guarantee = compute_pull_plan(
        stones=18_000, tickets=20, per_pull=150, pool_stats=lt_stats, rule=lt_rule
    )
    assert plan_guarantee.available_pulls == 140
    assert plan_guarantee.target_hit_probability == 1.0
    assert plan_guarantee.gap_spark == 0

    assert not analytics.planner_card.body.isHidden()
    analytics.planner_card.toggle_btn.click()
    assert analytics.planner_card.body.isHidden()
    analytics.planner_card.toggle_btn.click()
    assert not analytics.planner_card.body.isHidden()

    window.close()
