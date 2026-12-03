"""桌面应用主启动入口：配置 stdio UTF-8、高分屏感知、应用样式与主窗口生命周期。"""

from __future__ import annotations

import contextlib
import io
import os
import sys


def prepare_stdio() -> None:
    """防止 Windows GBK 控制台或 pythonw 无控制台模式下第三方库输出 Unicode 报错。"""
    os.environ.setdefault("PYTHONUTF8", "1")
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    elif hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress(Exception):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = io.StringIO()
    elif hasattr(sys.stderr, "reconfigure"):
        with contextlib.suppress(Exception):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")


prepare_stdio()

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from stella_gacha.ui.main_window import MainWindow  # noqa: E402
from stella_gacha.ui.state import AppState  # noqa: E402
from stella_gacha.ui.widgets.starlight_art import build_starlight_app_icon  # noqa: E402


def _set_windows_app_user_model_id() -> None:
    """在 Windows 上声明独立 AppUserModelID，确保任务栏显示专属星辉图标而非 pythonw 默认图标。"""
    if os.name != "nt":
        return
    with contextlib.suppress(Exception):
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "StellaSora.GachaAnalyzer.Desktop"
        )


def _enable_high_dpi() -> None:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )


def main() -> int:
    """启动《星塔旅人》本地抽卡分析与欧非评估桌面软件。"""
    prepare_stdio()
    _set_windows_app_user_model_id()
    _enable_high_dpi()
    app = QApplication(sys.argv)
    app.setApplicationName("StellaSora Gacha Analyzer")
    app.setOrganizationName("StellaSora-OpenSource")

    state = AppState()
    app.setWindowIcon(build_starlight_app_icon(state.paths.assets_dir / "stella_gacha.ico"))
    window = MainWindow(state)
    window.showNormal()
    window.raise_()
    window.activateWindow()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
