"""桌面应用主启动入口：配置 stdio UTF-8、原生高分屏缩放、应用样式与主窗口生命周期。"""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path

_DLL_DIR_HANDLES: list[object] = []
_PRELOADED_DLLS: list[object] = []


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


def _prepare_frozen_windows_dlls() -> None:
    """冻结态下锁定内置 VC++ 运行库与 Qt DLL 目录，避免目标机旧运行库或 PATH 污染。"""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return
    meipass_raw = getattr(sys, "_MEIPASS", "")
    base_dir = Path(meipass_raw) if meipass_raw else Path(sys.executable).resolve().parent
    if not base_dir.is_dir():
        return

    dll_dirs = [base_dir, base_dir / "shiboken6", base_dir / "PySide6"]
    existing_dirs = [d for d in dll_dirs if d.is_dir()]
    add_dll_dir = getattr(os, "add_dll_directory", None)
    if callable(add_dll_dir):
        for d in existing_dirs:
            with contextlib.suppress(OSError):
                _DLL_DIR_HANDLES.append(add_dll_dir(str(d)))

    prefix = os.pathsep.join(str(d) for d in existing_dirs)
    if prefix:
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{prefix}{os.pathsep}{old_path}" if old_path else prefix

    plugins_dir = base_dir / "PySide6" / "plugins"
    if plugins_dir.is_dir():
        os.environ["QT_PLUGIN_PATH"] = str(plugins_dir)
        os.environ.pop("QT_QPA_PLATFORM_PLUGIN_PATH", None)

    import ctypes

    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        return
    for dll_name in (
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "msvcp140.dll",
        "msvcp140_1.dll",
        "msvcp140_2.dll",
        "msvcp140_codecvt_ids.dll",
        "concrt140.dll",
    ):
        cand = base_dir / dll_name
        if cand.is_file():
            with contextlib.suppress(OSError):
                _PRELOADED_DLLS.append(win_dll(str(cand)))


def _set_windows_app_user_model_id() -> None:
    """在 Windows 上声明独立 AppUserModelID，确保任务栏显示专属星辉图标而非 pythonw 默认图标。"""
    if os.name != "nt":
        return
    with contextlib.suppress(Exception):
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "StellaSora.GachaAnalyzer.Desktop"
        )


def main() -> int:
    """启动《星塔旅人》本地抽卡分析与欧非评估桌面软件。"""
    prepare_stdio()
    _prepare_frozen_windows_dlls()
    _set_windows_app_user_model_id()

    # 必须在构造 QApplication 之前应用持久化的 QT_SCALE_FACTOR，保证原生向量级高清缩放
    from stella_gacha.ui.scaling import configure_startup_qt_scale

    configure_startup_qt_scale()

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from stella_gacha.ui.main_window import MainWindow
    from stella_gacha.ui.state import AppState
    from stella_gacha.ui.widgets.starlight_art import build_starlight_app_icon

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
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
