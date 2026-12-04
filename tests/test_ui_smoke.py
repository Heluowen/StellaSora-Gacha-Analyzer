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

    # 3. 导入内置示例档案 -> 全页面联动刷新
    res = state.import_sample_data()
    assert res.inserted == 40
    assert window.dashboard_page.kpi_total.value_label.text() == "40 抽"
    assert window.history_page.table.rowCount() == 40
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

    # 1. 通过设置页下拉框放大至 150% -> 字体、按钮图标、KPI 图标、星辉徽章等比例放大
    idx_150 = UI_SCALE_PRESETS.index(1.5)
    window.settings_page.scale_combo.setCurrentIndex(idx_150)
    assert state.get_ui_scale() == 1.5
    assert read_persisted_ui_scale(paths.db_path) == 1.5
    assert window.dashboard_page.hero_title.font().pixelSize() == round(base_title_px * 1.5)
    assert window.dashboard_page.sync_btn.iconSize().width() == round(base_btn_icon_w * 1.5)
    assert window.dashboard_page.kpi_total.icon_widget.width() == round(base_kpi_icon_w * 1.5)
    assert window.dashboard_page.hero_crest.width() == round(base_crest_w * 1.5)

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
