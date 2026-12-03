"""PySide6 + PySide6-Fluent-Widgets 主窗口：星辉深空/晨星配色、定制星芒图标与六大页面导航。"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve
from PySide6.QtGui import QCloseEvent, QColor
from PySide6.QtWidgets import QAbstractScrollArea, QWidget
from qfluentwidgets import (
    FluentIcon,
    FluentWindow,
    NavigationItemPosition,
    Theme,
    isDarkTheme,
    setTheme,
    setThemeColor,
)

from stella_gacha import __version__
from stella_gacha.ui.pages.analytics import AnalyticsInterface
from stella_gacha.ui.pages.collector import CollectorInterface
from stella_gacha.ui.pages.dashboard import DashboardInterface
from stella_gacha.ui.pages.history import HistoryInterface
from stella_gacha.ui.pages.luck_report import LuckReportInterface
from stella_gacha.ui.pages.settings import SettingsInterface
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.starlight_art import build_starlight_app_icon

THEME_MAP: dict[str, Theme] = {
    "dark": Theme.DARK,
    "light": Theme.LIGHT,
    "auto": Theme.AUTO,
}

# 轻快无粘滞的页面切换过渡参数（对比默认 300ms / 76px / OutQuad）
PAGE_SWITCH_DURATION_MS = 125
PAGE_SWITCH_DELTA_Y = 14


class MainWindow(FluentWindow):
    """星塔旅人本地抽卡分析仪主窗口。"""

    def __init__(self, state: AppState) -> None:
        # 必须在 FluentWindow.__init__ 之前应用主题，避免 Windows 浅色系统下背景与文字反差失效
        setThemeColor("#8B5CF6")
        setTheme(THEME_MAP.get(state.get_theme_mode(), Theme.DARK))
        super().__init__()
        self.state = state
        self.setMicaEffectEnabled(False)
        # 星辉深空蓝紫（深色）与 晴空晨星（浅色）背景色
        self.setCustomBackgroundColor(QColor("#F3F6FE"), QColor("#0E1326"))

        self.setWindowIcon(
            build_starlight_app_icon(self.state.paths.assets_dir / "stella_gacha.ico")
        )
        self.setWindowTitle(f"星塔旅人抽卡分析仪 v{__version__}")
        self.resize(1260, 860)
        self.setMinimumSize(1040, 680)

        # 隐藏不需要的左上角返回键
        self.navigationInterface.setReturnButtonVisible(False)

        # 初始化六大核心页面
        self.dashboard_page = DashboardInterface(state, self)
        self.analytics_page = AnalyticsInterface(state, self)
        self.collector_page = CollectorInterface(state, self)
        self.luck_report_page = LuckReportInterface(state, self)
        self.history_page = HistoryInterface(state, self)
        self.settings_page = SettingsInterface(state, self)

        self._page_routes: dict[str, QWidget] = {
            "dashboard": self.dashboard_page,
            "analytics": self.analytics_page,
            "collector": self.collector_page,
            "luck_report": self.luck_report_page,
            "history": self.history_page,
            "settings": self.settings_page,
        }

        self._init_navigation()
        self._configure_page_transitions()
        self.state.theme_changed.connect(self._apply_theme)
        self.state.page_animation_changed.connect(self.stackedWidget.setAnimationEnabled)
        self.state.navigate_requested.connect(self.navigate_to)

    def _configure_page_transitions(self) -> None:
        """收紧默认 76px 长距离弹入为 14px 微动效，消除页面切换拖沓与粘滞感。"""
        view = self.stackedWidget.view
        for ani_info in view.aniInfos:
            ani_info.deltaX = 0
            ani_info.deltaY = PAGE_SWITCH_DELTA_Y
        self.stackedWidget.setAnimationEnabled(self.state.get_page_animation_enabled())

    def _init_navigation(self) -> None:
        self.addSubInterface(self.dashboard_page, FluentIcon.HOME, "总览仪表盘")
        self.addSubInterface(self.analytics_page, FluentIcon.PIE_SINGLE, "卡池深度分析")
        self.addSubInterface(self.collector_page, FluentIcon.CLOUD_DOWNLOAD, "抽卡采集中心")
        self.addSubInterface(self.luck_report_page, FluentIcon.CERTIFICATE, "欧非鉴定报告")
        self.addSubInterface(self.history_page, FluentIcon.HISTORY, "历史明细校对")

        # 底部一键深浅色主题切换快捷项
        self.navigationInterface.addItem(
            routeKey="toggle_theme",
            icon=FluentIcon.CONSTRACT,
            text="切换明暗主题",
            onClick=self._on_quick_toggle_theme,
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )
        self.addSubInterface(
            self.settings_page,
            FluentIcon.SETTING,
            "规则与设置",
            NavigationItemPosition.BOTTOM,
        )
        self.navigationInterface.setExpandWidth(206)

    def _on_quick_toggle_theme(self) -> None:
        next_mode = "light" if isDarkTheme() else "dark"
        self.state.set_theme_mode(next_mode)

    def _apply_theme(self, _mode: str) -> None:
        # AppState.set_theme_mode 已预先调用 setTheme，此处仅触发主窗口重绘避免双次切换
        self.update()

    def switchTo(self, interface: QWidget) -> None:
        """以轻快 125ms OutCubic 过渡切换页面，并预先同步尺寸防止首帧布局掉帧与位置漂移。"""
        view = self.stackedWidget.view
        if interface is view.currentWidget():
            return

        # 归零目标页坐标，避免上一次快切打断残留的 y 偏移在下次切换时累积漂移
        interface.move(0, 0)

        # 提前同步目标页几何尺寸，让 Matplotlib/卡片在动画首帧前完成首次排版
        if view.size().isValid() and interface.size() != view.size():
            interface.resize(view.size())

        if isinstance(interface, QAbstractScrollArea):
            vbar = interface.verticalScrollBar()
            if vbar is not None:
                vbar.setValue(0)

        view.setCurrentWidget(
            interface,
            needPopOut=False,
            duration=PAGE_SWITCH_DURATION_MS,
            easingCurve=QEasingCurve.Type.OutCubic,
        )

    def navigate_to(self, route_key: str) -> None:
        target = self._page_routes.get(route_key)
        if target is not None:
            self.switchTo(target)

    def closeEvent(self, event: QCloseEvent) -> None:
        self.collector_page.shutdown_workers()
        self.state.close()
        super().closeEvent(event)
