"""PySide6 + PySide6-Fluent-Widgets 主窗口：星辉配色、全局等比缩放与六大页面导航。"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve
from PySide6.QtGui import QCloseEvent, QColor
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QWidget
from qfluentwidgets import (
    FluentIcon,
    FluentWindow,
    NavigationItemPosition,
    Theme,
    isDarkTheme,
    setTheme,
    setThemeColor,
)
from qfluentwidgets.components.navigation.navigation_widget import NavigationWidget

from stella_gacha.ui.pages.analytics import AnalyticsInterface
from stella_gacha.ui.pages.collector import CollectorInterface
from stella_gacha.ui.pages.dashboard import DashboardInterface
from stella_gacha.ui.pages.history import HistoryInterface
from stella_gacha.ui.pages.luck_report import LuckReportInterface
from stella_gacha.ui.pages.settings import SettingsInterface
from stella_gacha.ui.scaling import apply_runtime_ui_scale, get_startup_ui_scale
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
BASE_NAV_EXPAND_WIDTH = 176


class MainWindow(FluentWindow):
    """星塔旅人本地抽卡分析仪主窗口。"""

    def __init__(self, state: AppState) -> None:
        setThemeColor("#8B5CF6")
        setTheme(THEME_MAP.get(state.get_theme_mode(), Theme.DARK))
        super().__init__()
        self.state = state
        self._startup_scale = get_startup_ui_scale()
        self._runtime_ratio = 1.0
        self.setMicaEffectEnabled(False)
        self.setCustomBackgroundColor(QColor("#F3F6FE"), QColor("#0E1326"))

        self.setWindowIcon(
            build_starlight_app_icon(self.state.paths.assets_dir / "stella_gacha.ico")
        )
        self.setWindowTitle("星塔旅人抽卡分析仪")
        self._apply_screen_safe_geometry()

        self.navigationInterface.setReturnButtonVisible(False)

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
        self.state.ui_scale_changed.connect(self._apply_ui_scale)
        self.state.navigate_requested.connect(self.navigate_to)

        saved_scale = self.state.get_ui_scale()
        if abs(saved_scale - self._startup_scale) >= 0.005:
            self._apply_ui_scale(saved_scale)

    def _apply_screen_safe_geometry(self) -> None:
        """按当前屏幕可用逻辑分辨率安全收敛初始与最小窗口尺寸，避免高缩放越界。"""
        app = QApplication.instance()
        screen = app.primaryScreen() if isinstance(app, QApplication) else None
        if screen is not None:
            avail = screen.availableGeometry()
            init_w = min(1240, max(780, int(avail.width() * 0.92)))
            init_h = min(840, max(540, int(avail.height() * 0.90)))
            min_w = min(960, max(640, int(avail.width() * 0.80)))
            min_h = min(640, max(460, int(avail.height() * 0.78)))
        else:
            init_w, init_h, min_w, min_h = 1240, 840, 960, 640
        self.setMinimumSize(min_w, min_h)
        self.resize(init_w, init_h)

    def _configure_page_transitions(self) -> None:
        """收紧默认 76px 长距离弹入为 14px 微动效，消除页面切换拖沓与粘滞感。"""
        view = self.stackedWidget.view
        for ani_info in view.aniInfos:
            ani_info.deltaX = 0
            ani_info.deltaY = PAGE_SWITCH_DELTA_Y
        self.stackedWidget.setAnimationEnabled(self.state.get_page_animation_enabled())

    def _init_navigation(self) -> None:
        self.addSubInterface(self.dashboard_page, FluentIcon.HOME, "总览")
        self.addSubInterface(self.analytics_page, FluentIcon.PIE_SINGLE, "卡池分析")
        self.addSubInterface(self.collector_page, FluentIcon.CAMERA, "视觉采集")
        self.addSubInterface(self.luck_report_page, FluentIcon.CERTIFICATE, "欧非报告")
        self.addSubInterface(self.history_page, FluentIcon.HISTORY, "历史记录")

        self.navigationInterface.addItem(
            routeKey="toggle_theme",
            icon=FluentIcon.CONSTRACT,
            text="切换主题",
            onClick=self._on_quick_toggle_theme,
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )
        self.addSubInterface(
            self.settings_page,
            FluentIcon.SETTING,
            "设置",
            NavigationItemPosition.BOTTOM,
        )
        self.navigationInterface.setExpandWidth(BASE_NAV_EXPAND_WIDTH)

    def _on_quick_toggle_theme(self) -> None:
        next_mode = "light" if isDarkTheme() else "dark"
        self.state.set_theme_mode(next_mode)

    def _apply_theme(self, _mode: str) -> None:
        if abs(self._runtime_ratio - 1.0) >= 0.005:
            apply_runtime_ui_scale(self, self._runtime_ratio)
        self.update()

    def _apply_ui_scale(self, target_scale: float) -> None:
        """实时等比例缩放全应用字体、图标、自定义组件、侧栏宽度与 Matplotlib 图表。"""
        ratio = target_scale / max(0.5, self._startup_scale)
        self._runtime_ratio = ratio

        apply_runtime_ui_scale(self, ratio)
        self.navigationInterface.setExpandWidth(max(136, round(BASE_NAV_EXPAND_WIDTH * ratio)))
        nav_h = max(28, round(36 * ratio))
        for nav_item in self.navigationInterface.findChildren(NavigationWidget):
            nav_item.setFixedHeight(nav_h)

        self.analytics_page.refresh()
        self.luck_report_page.refresh()
        self.update()

    def switchTo(self, interface: QWidget) -> None:
        """以轻快 125ms OutCubic 过渡切换页面，并预先同步尺寸防止首帧布局掉帧与位置漂移。"""
        view = self.stackedWidget.view
        if interface is view.currentWidget():
            return

        interface.move(0, 0)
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
